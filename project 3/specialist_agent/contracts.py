"""Validated boundary values shared by graph, tools, verifier and clients."""

from datetime import datetime
from typing import Annotated, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

CATALOG_HOST = "www.tunisianet.com.tn"


def check_catalog_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != CATALOG_HOST
        or parsed.fragment
        or "\\" in url
        or any(ord(character) <= 32 for character in url)
    ):
        raise ValueError(
            "Expected an HTTPS address on www.tunisianet.com.tn without a fragment"
        )
    return url


CatalogURL = Annotated[
    str, Field(min_length=1, max_length=2048), AfterValidator(check_catalog_url)
]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
NonnegativeInt = Annotated[int, Field(strict=True, ge=0)]
Interface = Literal["NVMe", "SATA"]
FormFactor = Literal[
    "M.2 2230", "M.2 2242", "M.2 2260", "M.2 2280", "M.2 22110", "2.5-inch"
]
ProductField = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,100}$")]
EssentialField = Literal["capacity_gb", "max_price_millimes"]
PageError = Literal[
    "blocked", "unavailable", "timeout", "disconnected", "unsupported_page"
]
ReadOutcome = PageError | Literal["parsed", "empty", "superseded"]
CaseStatus = Literal[
    "running",
    "waiting_for_page",
    "waiting_for_user",
    "complete",
    "inconclusive",
    "cancelled",
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AttributeConstraint(Contract):
    key: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,80}$")]
    operator: Literal["eq", "contains", "ge", "le", "gt", "lt", "number_eq"]
    value: str = Field(min_length=1, max_length=160)

    @property
    def field(self) -> str:
        return f"spec_{self.key}"


class CompatibilityTarget(Contract):
    listing_id: str
    listing_url: CatalogURL
    variant: str | None = None
    reference: str = Field(min_length=1, max_length=120)
    source: Literal["cart_reference", "shopper_reference"]
    relationship: Literal["model", "variant"] = "model"


class Requirements(Contract):
    # The SSD shape remains readable for saved checkpoints and the original benchmark.
    category: Literal["ssd", "catalog"] = "catalog"
    query: str | None = Field(default=None, min_length=1, max_length=120)
    attributes: tuple[AttributeConstraint, ...] = Field(default=(), max_length=12)

    compatibility_target: CompatibilityTarget | None = None
    subject: str | None = Field(default=None, min_length=1, max_length=120)
    preferences: tuple[AttributeConstraint, ...] = Field(default=(), max_length=12)
    use_case: str | None = Field(default=None, max_length=160)
    requested_field: ProductField | None = None
    unresolved: tuple[str, ...] = Field(default=(), max_length=8)

    ranking: Literal["value", "cheapest", "near_budget"] = "value"
    capacity_gb: PositiveInt | None = None
    min_price_millimes: NonnegativeInt | None = None
    min_price_exclusive: bool = False
    max_price_millimes: NonnegativeInt | None = None
    max_price_exclusive: bool = False
    interface: Interface | None = None
    form_factor: FormFactor | None = None
    require_in_stock: bool = True
    # A directed read fetches exactly the page the assistant asked for.
    directed: bool = False
    # Pages the assistant will read next, so the browser can load them now.
    prefetch: tuple[CatalogURL, ...] = Field(default=(), max_length=6)

    @model_validator(mode="after")
    def consistent_price_range(self) -> "Requirements":
        low, high = self.min_price_millimes, self.max_price_millimes
        if (
            low is not None
            and high is not None
            and (
                low > high
                or (
                    low == high
                    and (self.min_price_exclusive or self.max_price_exclusive)
                )
            )
        ):
            raise ValueError("The price range is empty")
        if self.ranking == "near_budget" and high is None:
            raise ValueError("A nearest-budget search requires a price target")
        return self

    def decision_fields(self) -> set[ProductField]:
        return (
            {"price_millimes"} if self.ranking in {"cheapest", "near_budget"} else set()
        )

    def required_fields(self) -> set[ProductField]:
        fields: set[ProductField] = set()
        if self.category == "ssd":
            fields.update(("capacity_gb", "price_millimes"))
        else:
            fields.add("product_title")
            if self.capacity_gb is not None:
                fields.add("capacity_gb")
            if (
                self.max_price_millimes is not None
                or self.min_price_millimes is not None
            ):
                fields.add("price_millimes")
        fields.update(item.field for item in self.attributes)
        if self.compatibility_target:
            fields.add("spec_compatibility")
        if self.interface is not None:
            fields.add("interface")
        if self.form_factor is not None:
            fields.add("form_factor")
        if self.require_in_stock:
            fields.add("in_stock")
        return fields


class PageIntent(Contract):
    operation: Literal["browse", "inspect", "recheck"]
    url: CatalogURL
    reason: str = Field(min_length=1, max_length=300)
    listing_id: str | None = None

    @model_validator(mode="after")
    def require_recheck_identity(self) -> "PageIntent":
        if self.operation == "recheck" and not self.listing_id:
            raise ValueError("A recheck must identify the expected listing")
        return self


class PageRequest(PageIntent):
    kind: Literal["page"] = "page"
    case_id: str
    revision: PositiveInt
    action_id: str


class Clarification(Contract):
    kind: Literal["clarification"] = "clarification"
    action_id: str
    revision: PositiveInt
    field: EssentialField
    question: str


class PageObservation(Contract):
    case_id: str
    revision: PositiveInt
    action_id: str
    url: CatalogURL
    captured_at: AwareDatetime
    duration_ms: NonnegativeInt | None = None
    historical: bool = False
    html: str | None = Field(default=None, min_length=1, max_length=500_000)
    error: PageError | None = None

    @model_validator(mode="after")
    def require_page_or_error(self) -> "PageObservation":
        if (self.html is None) == (self.error is None):
            raise ValueError("Provide either a captured page or an error")
        return self


class Evidence(Contract):
    id: str
    field: ProductField
    value: int | str | bool
    excerpt: str = Field(min_length=1, max_length=400)
    url: CatalogURL
    captured_at: AwareDatetime
    source: Literal["listing", "detail"]
    observation_id: str | None = None
    owner_listing_id: str | None = None
    owner_region: str | None = None
    variant_id: str | None = None
    price_basis: Literal["listing", "pack", "variant"] | None = None


class Offer(Contract):
    listing_id: str
    title: str
    url: CatalogURL
    # The product's own photo on the store, when the page showed one.
    image_url: str | None = Field(
        default=None,
        max_length=512,
        pattern=r"^https://www\.tunisianet\.com\.tn/[A-Za-z0-9_\-/%.]+\.(?:jpe?g|png|webp)$",
    )
    evidence: tuple[Evidence, ...] = ()
    detail_observed_at: AwareDatetime | None = None
    detail_observation_id: str | None = None


class PageRead(Contract):
    outcome: PageError | Literal["parsed", "empty"]
    offers: tuple[Offer, ...] = ()
    next_pages: tuple[CatalogURL, ...] = ()
    category_links: dict[CatalogURL, str] = Field(default_factory=dict)
    price_filter: dict[str, str] | None = None


class Finding(Contract):
    listing_id: str
    field: ProductField
    verdict: Literal["pass", "fail", "unknown"]
    reason: str
    evidence_ids: tuple[str, ...] = ()
    next_check: Literal["detail", "recheck"] | None = None
    compatibility_target: CompatibilityTarget | None = None


class Attempt(Contract):
    request: PageRequest
    outcome: ReadOutcome | None = None


class ResearchContext(Contract):
    requirements: Requirements
    start_url: CatalogURL | None = None
    offers: tuple[Offer, ...] = ()
    findings: tuple[Finding, ...] = ()
    attempts: tuple[Attempt, ...] = ()
    next_pages: tuple[CatalogURL, ...] = ()
    category_pages: tuple[CatalogURL, ...] = ()
    remaining_reads: NonnegativeInt | None = None


class Researcher(Protocol):
    def choose(self, context: ResearchContext) -> PageIntent | None: ...

    def read(self, request: PageRequest, observation: PageObservation) -> PageRead: ...


class Verifier(Protocol):
    def __call__(
        self, requirements: Requirements, offers: tuple[Offer, ...]
    ) -> tuple[Finding, ...]: ...


class Event(Contract):
    sequence: PositiveInt
    revision: PositiveInt
    name: str
    reason: str
    time: datetime
    action_id: str | None = None
    duration_ms: NonnegativeInt | None = None


class CaseView(Contract):
    case_id: str
    start_url: CatalogURL | None = None
    prefetch_urls: tuple[CatalogURL, ...] = ()
    revision: PositiveInt
    status: CaseStatus
    requirements: Requirements
    pending: PageRequest | Clarification | None
    offers: tuple[Offer, ...]
    findings: tuple[Finding, ...]
    match_ids: tuple[str, ...]
    page_limit: PositiveInt
    pages_scheduled: NonnegativeInt
    stop_reason: str | None
    events: tuple[Event, ...]
