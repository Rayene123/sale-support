"""Render a case result after the graph returns."""

import json
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict

from .verifier import verified_case_view
from .contracts import CaseView, Clarification, Offer, ProductField


class ResponseStyle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    opening: Literal["direct", "conversational"]
    emphasis: Literal["price", "specs", "stock"]
    details: Literal["sentences", "compact"]


@dataclass(frozen=True)
class RenderedResponse:
    text: str
    source: Literal["plain", "model", "fallback"]


StyleWriter = Callable[[dict], ResponseStyle]
_DEFAULT_STYLE = ResponseStyle(
    opening="conversational", emphasis="price", details="sentences"
)
_TERMINAL = {"complete", "inconclusive"}
_INCONCLUSIVE_EXPLANATIONS = {
    "retailer_unavailable": "Tunisianet did not respond reliably. You can try the search again.",
    "retailer_blocked": "Tunisianet blocked the page read. Try opening the site in Chrome and retrying.",
    "catalog_page_unreadable": "I couldn't read the Tunisianet search results. Try the search again.",
    "page_budget_exhausted": "I reached the search limit before confirming a match.",
    "evidence_unresolved": "The listings I checked didn’t establish every requirement.",
    "no_supported_catalog_route": "I couldn’t start a search from the available catalog page.",
}
_STYLE_INSTRUCTION = (
    "Choose a clear, natural presentation for these shopping results. "
    "Return only the requested JSON style fields. Choose the emphasis based on "
    "the available verified facts. The application supplies all product text, figures, "
    "and links from the case. You are choosing phrasing and layout only."
)


class OllamaResponseWriter:
    """Make one local structured-output request for presentation preferences."""

    def __init__(self, model: str, *, timeout: float = 20):
        self.model = model
        self.timeout = timeout

    def __call__(self, context: dict) -> ResponseStyle:
        body = json.dumps(
            {
                "model": self.model,
                "stream": False,
                "think": False,
                "format": ResponseStyle.model_json_schema(),
                "options": {"temperature": 0, "num_predict": 100},
                "messages": [
                    {"role": "system", "content": _STYLE_INSTRUCTION},
                    {"role": "user", "content": json.dumps(context)},
                ],
            }
        ).encode("utf-8")
        connection = HTTPConnection("127.0.0.1", 11434, timeout=self.timeout)
        try:
            connection.request(
                "POST",
                "/api/chat",
                body=body,
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200:
                raise OSError(f"Ollama returned HTTP {response.status}")
            data = json.loads(response.read(64_000))
            return ResponseStyle.model_validate_json(data["message"]["content"])
        finally:
            connection.close()


def _verified_values(
    case: CaseView, offer: Offer
) -> dict[ProductField, int | str | bool]:
    evidence = {
        item.id: item
        for item in offer.evidence
        if item.owner_listing_id == offer.listing_id
        and item.owner_region
        and item.source == "detail"
        and item.observation_id == offer.detail_observation_id
        and item.captured_at == offer.detail_observed_at
    }
    values = {}
    for finding in case.findings:
        if finding.listing_id != offer.listing_id or finding.verdict != "pass":
            continue
        supported = {
            evidence[key].value
            for key in finding.evidence_ids
            if key in evidence and evidence[key].field == finding.field
        }
        if len(supported) == 1:
            values[finding.field] = supported.pop()
    return values


def _offer_details(values: dict) -> dict[str, tuple[str, str]]:
    details = {}
    price = values.get("price_millimes")
    if type(price) is int and price >= 0:
        whole, fraction = divmod(price, 1000)
        amount = f"{whole}.{fraction:03d} TND"
        details["price"] = (f"It was listed at {amount}.", amount)

    specs = []
    capacity = values.get("capacity_gb")
    if type(capacity) is int and capacity > 0:
        size = f"{capacity // 1000} TB" if capacity % 1000 == 0 else f"{capacity} GB"
        specs.append((f"{size} of capacity", size))
    if values.get("interface") in {"NVMe", "SATA"}:
        interface = values["interface"]
        article = "an" if interface == "NVMe" else "a"
        specs.append((f"{article} {interface} interface", interface))
    if values.get("form_factor") in {
        "M.2 2230",
        "M.2 2242",
        "M.2 2260",
        "M.2 2280",
        "M.2 22110",
        "2.5-inch",
    }:
        form_factor = values["form_factor"]
        article = "an" if form_factor.startswith("M.") else "a"
        specs.append((f"{article} {form_factor} form factor", form_factor))
    for field, value in sorted(values.items()):
        if field.startswith("spec_") and isinstance(value, str):
            label = field.removeprefix("spec_").replace("_", " ").capitalize()
            specs.append((f"{label}: {value}", f"{label}: {value}"))
        if len(specs) >= 5:
            break
    if specs:
        phrases, labels = zip(*specs, strict=True)
        summary = (
            phrases[0]
            if len(phrases) == 1
            else ", ".join(phrases[:-1]) + " and " + phrases[-1]
        )
        details["specs"] = (
            f"The listing confirms {summary}.",
            " · ".join(labels),
        )

    stock = values.get("in_stock")
    if type(stock) is bool:
        label = "in stock" if stock else "out of stock"
        details["stock"] = (
            f"It was marked {label} when checked.",
            f"{label.title()} when checked",
        )
    return details


def _opening(case: CaseView, count: int, style: ResponseStyle) -> str:
    if count:
        noun = "match" if count == 1 else "matches"
        if style.opening == "direct":
            return f"{count} verified {noun} for your request."
        if count == 1:
            return "I found one match that meets your requirements."
        return f"I found {count} matches that meet your requirements."
    if case.stop_reason == "requires_fresh_verification":
        return "I need a fresh listing read before I can confirm those results."
    if case.stop_reason == "objective_unresolved":
        return (
            "I couldn't establish the cheapest option from verified comparable prices."
            if case.requirements.ranking == "cheapest"
            else "I couldn't establish which listing is closest to your budget."
        )
    if case.status == "inconclusive":
        return _INCONCLUSIVE_EXPLANATIONS.get(
            case.stop_reason, "I couldn’t confirm a match from the pages I could check."
        )
    return (
        "No verified match among the listings checked."
        if style.opening == "direct"
        else "I didn’t find a verified match among the listings I checked."
    )


def render_response(
    case: CaseView, writer: StyleWriter | None = None
) -> RenderedResponse:
    """Present immutable case facts with optional model-selected wording and layout."""
    case = verified_case_view(case)
    if isinstance(case.pending, Clarification):
        return RenderedResponse(case.pending.question, "plain")
    if case.status == "cancelled":
        return RenderedResponse("The search was cancelled.", "plain")
    if case.status not in _TERMINAL:
        return RenderedResponse("I’m still checking the catalog.", "plain")

    by_id = {offer.listing_id: offer for offer in case.offers}
    matches = [by_id[listing_id] for listing_id in case.match_ids]
    cards = [_offer_details(_verified_values(case, offer)) for offer in matches]
    style = _DEFAULT_STYLE
    source = "plain"
    if writer is not None:
        context = {
            "outcome": case.status,
            "verified_match_count": len(matches),
            "available_details": sorted({field for card in cards for field in card}),
        }
        try:
            style = ResponseStyle.model_validate(writer(context))
            source = "model"
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            source = "fallback"

    paragraphs = [_opening(case, len(matches), style)]
    for offer, details in zip(matches, cards, strict=True):
        fields = sorted(details, key=lambda field: field != style.emphasis)
        if style.details == "compact":
            description = " | ".join(details[field][1] for field in fields)
        else:
            description = " ".join(details[field][0] for field in fields)
        paragraphs.append(
            "\n".join(
                filter(None, (" ".join(offer.title.split()), description, offer.url))
            )
        )
    return RenderedResponse("\n\n".join(paragraphs), source)
