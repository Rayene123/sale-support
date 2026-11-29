"""Read the shopper's retailer cart and gate navigation to native checkout."""

import re
from datetime import datetime, timezone
from hashlib import sha256
from threading import RLock
from typing import Literal, TypedDict
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import Field

from .contracts import CatalogURL, Contract, PositiveInt, check_catalog_url
from .trace import graph_trace
from .tunisianet import BASE_URL, listing_id, page_target

CART_URL = f"{BASE_URL}/panier?action=show"
CHECKOUT_URL = f"{BASE_URL}/commande"


class CartItem(Contract):
    name: str = Field(min_length=1, max_length=512)
    url: CatalogURL
    quantity: PositiveInt
    unit_price: str | None = None
    line_total: str | None = None
    variant: str | None = None
    reference: str | None = None


class CartSnapshot(Contract):
    items: tuple[CartItem, ...]
    subtotal: str | None = None
    delivery: str | None = None
    total: str | None = None
    checkout_url: Literal[CHECKOUT_URL] | None = None

    def fingerprint(self) -> str:
        item_fields = {
            index: {"reference"}
            for index, item in enumerate(self.items)
            if item.reference is None
        }
        return sha256(
            self.model_dump_json(exclude={"items": item_fields}).encode()
        ).hexdigest()

    @property
    def checkout_ready(self) -> bool:
        return bool(self.items and self.total and self.checkout_url)


class CartReadError(ValueError):
    pass


def parse_cart(html: str) -> CartSnapshot:
    grid = BeautifulSoup(html, "html.parser").select_one(".cart-grid")
    if grid is None or grid.select_one(".cart-overview") is None:
        raise CartReadError("Tunisianet did not return a recognizable cart.")

    def text(region, selector: str) -> str | None:
        node = region.select_one(selector)
        return " ".join(node.get_text(" ", strip=True).split()) if node else None

    items = []
    for row in grid.select(".cart-overview .cart-item"):
        link = row.select_one(".product-line-info a.label[href]")
        quantity = row.select_one(".js-cart-line-product-quantity[value]")
        name = text(row, ".product-line-info a.label")
        raw_quantity = str(quantity["value"]) if quantity else ""
        if not link or not name or not re.fullmatch(r"[1-9][0-9]{0,5}", raw_quantity):
            raise CartReadError("A Tunisianet cart line could not be read safely.")
        product_url = urlsplit(urljoin(CART_URL, str(link["href"])))
        url = product_url._replace(query="", fragment="").geturl()
        try:
            check_catalog_url(url)
        except ValueError as error:
            raise CartReadError(
                "A cart item points outside the Tunisianet store."
            ) from error
        if not page_target(url) or not listing_id(url):
            raise CartReadError("A cart item did not expose a Tunisianet product link.")
        variants = [
            " ".join(node.get_text(" ", strip=True).split())
            for node in row.select(
                ".product-line-info .label + .value, .product-line-info.attributes"
            )
        ]
        references = {
            str(node.get("content") or node.get_text(" ", strip=True)).strip()
            for node in row.select(
                ".product-line-info [itemprop='sku'], .product-line-info [itemprop='mpn']"
            )
        } - {""}
        items.append(
            CartItem(
                name=name,
                reference=next(iter(references)) if len(references) == 1 else None,
                url=url,
                quantity=int(raw_quantity),
                unit_price=text(row, ".current-price .price"),
                line_total=text(
                    row,
                    ".product-line-actions .product-price, .product-line-grid-right .product-price",
                ),
                variant=" · ".join(dict.fromkeys(variants)) or None,
            )
        )
    if not items and grid.select_one(".cart-overview .no-items") is None:
        raise CartReadError("The page did not establish whether the cart is empty.")
    checkout = grid.select_one(
        ".checkout a[href]:not(.disabled):not([aria-disabled=true])"
    )
    checkout_url = urljoin(CART_URL, str(checkout["href"])) if checkout else None
    return CartSnapshot(
        items=tuple(items),
        subtotal=text(grid, "#cart-subtotal-products .value"),
        delivery=text(grid, "#cart-subtotal-shipping .value"),
        total=text(grid, ".cart-summary-totals .cart-total .value"),
        checkout_url=CHECKOUT_URL if items and checkout_url == CHECKOUT_URL else None,
    )


class CartState(TypedDict):
    case_id: str
    snapshot: dict
    status: str
    review_id: str
    checked_at: str
    events: list[dict]


def _event(state: CartState, name: str, reason: str) -> list[dict]:
    events = state.get("events", [])
    return [*events, {"sequence": len(events) + 1, "name": name, "reason": reason}]


def _record_review(state: CartState) -> dict:
    cart = CartSnapshot.model_validate(state["snapshot"])
    status = (
        "review" if cart.checkout_ready else "unavailable" if cart.items else "empty"
    )
    return {
        "status": status,
        "review_id": cart.fingerprint(),
        "events": _event(state, "cart_reviewed", status),
    }


class CartInput(TypedDict):
    snapshot: dict
    checked_at: str


class CartGraphState(CartState, total=False):
    fresh: CartInput


def _wait_for_checkout(state: CartGraphState) -> dict:
    fresh = interrupt({"kind": "checkout_review", "review_id": state["review_id"]})
    return {"fresh": fresh}


def _compare_review(state: CartGraphState) -> dict:
    fresh = state["fresh"]
    cart = CartSnapshot.model_validate(fresh["snapshot"])
    review_id = cart.fingerprint()
    if review_id == state["review_id"] and cart.checkout_ready:
        status, reason = "handoff", "cart_unchanged"
    elif cart.checkout_ready:
        status, reason = "changed", "cart_changed"
    else:
        status, reason = (
            "unavailable" if cart.items else "empty",
            "checkout_no_longer_available",
        )
    return {
        **fresh,
        "review_id": review_id,
        "status": status,
        "events": _event(state, "checkout_checked", reason),
    }


class CartCoordinator:
    def __init__(self, saver: BaseCheckpointSaver):
        graph = StateGraph(CartGraphState)
        graph.add_node("review", _record_review)
        graph.add_node("wait_for_checkout", _wait_for_checkout)
        graph.add_node("recheck", _compare_review)
        graph.add_edge(START, "review")
        graph.add_conditional_edges(
            "review",
            lambda s: "wait_for_checkout" if s["status"] == "review" else END,
            ["wait_for_checkout", END],
        )
        graph.add_edge("wait_for_checkout", "recheck")
        graph.add_conditional_edges(
            "recheck",
            lambda s: "wait_for_checkout" if s["status"] == "changed" else END,
            ["wait_for_checkout", END],
        )
        self._graph = graph.compile(checkpointer=saver)
        self._lock = RLock()

    @staticmethod
    def _config(case_id: str) -> dict:
        return {"configurable": {"thread_id": "cart-" + case_id}}

    def get(self, case_id: str) -> CartState:
        with self._lock:
            state = self._graph.get_state(self._config(case_id)).values
            if not state:
                raise KeyError("Unknown cart run")
            return self._view(state)

    @staticmethod
    def _view(state: dict) -> CartState:
        return {field: state[field] for field in CartState.__annotations__}

    def review(self, cart: CartSnapshot, prior_id: str | None = None) -> CartState:
        with self._lock:
            if prior_id:
                try:
                    previous = self.get(prior_id)
                except KeyError:
                    previous = None
                if (
                    previous
                    and previous["status"] != "handoff"
                    and previous["review_id"] == cart.fingerprint()
                ):
                    return previous | {
                        "checked_at": datetime.now(timezone.utc).isoformat()
                    }
            case_id = uuid4().hex
            result = self._graph.invoke(
                {
                    "case_id": case_id,
                    "snapshot": cart.model_dump(mode="json"),
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "events": [],
                },
                config=self._config(case_id),
            )
            return self._view(result)

    def confirm(self, case_id: str, review_id: str, cart: CartSnapshot) -> CartState:
        with self._lock:
            previous = self.get(case_id)
            if (
                previous["status"] not in {"review", "changed"}
                or previous["review_id"] != review_id
            ):
                raise CartReadError(
                    "Review the current cart before continuing to checkout."
                )
            return self._view(
                self._graph.invoke(
                    Command(
                        resume={
                            "snapshot": cart.model_dump(mode="json"),
                            "checked_at": datetime.now(timezone.utc).isoformat(),
                        }
                    ),
                    config=self._config(case_id),
                )
            )

    def trace(self, case_id: str) -> dict:
        with self._lock:
            return graph_trace(self._graph, self._config(case_id))
