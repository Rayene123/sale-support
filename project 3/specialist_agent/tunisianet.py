"""Extract public catalog evidence from HTML supplied by a browser or a fixture."""

import re
from decimal import Decimal
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from .attributes import labeled_fact
from .contracts import (
    CATALOG_HOST,
    Evidence,
    Offer,
    PageObservation,
    PageRead,
    check_catalog_url,
)

BASE_URL = f"https://{CATALOG_HOST}"
SSD_CATEGORY = "/379-disques-ssd"
INTERNAL_DRIVES = "/669-disques-internes"
SEARCH = "/recherche"
CATALOG = "/2-accueil"
_LISTING = re.compile(
    r"/(?:[1-9][0-9]*[-_][a-z0-9_%.-]+|recherche|fabricants|fournisseurs|nouveaux-produits|promotions|meilleures-ventes)",
    re.I,
)
_PRODUCT = re.compile(r"/(?:[a-z0-9_%.-]+/)*([1-9][0-9]*)-[a-z0-9_%.-]+\.html", re.I)
_SORT = re.compile(
    r"product\.(?:price|name|position|date_add|quantity|random|sales)\.(?:asc|desc)"
)
_MARKETING_STOCK = {
    "instock": True,
    "outofstock": False,
    "preorder": False,
    "backorder": False,
    "soldout": False,
}
_FORM = re.compile(r"\bM[.\s-]*2[\s-]*(2230|2242|2260|2280|22110)\b", re.I)
_TWO_HALF = re.compile(r'\b2[.,]5\s*(?:"|″|pouces?\b|inch\b)', re.I)
_CAPACITY = re.compile(
    r"(?<![a-z0-9])(\d{1,7}(?:[.,]\d{1,3})?)\s*(to|tb|go|gb)\b(?!\s*/)", re.I
)
_PRICE = re.compile(r"\d{1,9}(?:[.,]\d{1,3})?")
_SPEC_LABELS = {
    "capacity_gb": re.compile(r"^capacit[ée]\b", re.I),
    "interface": re.compile(r"^interfaces?\b", re.I),
    "form_factor": re.compile(
        r"^(?:facteur de forme|format(?: de disque)?|type)\b", re.I
    ),
}


def page_target(value: str, *, base: str = BASE_URL) -> str | None:
    """Canonicalize public Tunisianet catalog URLs."""
    try:
        url = urljoin(base, value)
        parts = urlsplit(url)
        check_catalog_url(parts._replace(fragment="").geturl())
    except ValueError:
        return None
    if any(segment in {".", ".."} for segment in parts.path.split("/")) or re.search(
        r"%2f|%5c|%2e|%25", parts.path, re.I
    ):
        return None
    if _PRODUCT.fullmatch(parts.path):
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    if parts.path == "/":
        parts = parts._replace(path=CATALOG)
    if not _LISTING.fullmatch(parts.path):
        return None
    parameters = (
        dict(parse_qsl(parts.query, max_num_fields=25))
        if parts.query.count("&") < 25
        else {}
    )
    query = {}
    if parts.path == SEARCH:
        search = " ".join(parameters.get("s", "").split())
        if not search or len(search) > 120:
            return None
        query["s"] = search
    order = parameters.get("order", "")
    if _SORT.fullmatch(order):
        query["order"] = order
    facets = parameters.get("q", "")
    if facets and len(facets) <= 500 and all(ord(char) >= 32 for char in facets):
        query["q"] = facets
    page = parameters.get("page", "")
    if re.fullmatch(r"[1-9]\d{0,3}", page) and page != "1":
        query["page"] = page
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def listing_id(url: str) -> str | None:
    match = _PRODUCT.fullmatch(urlsplit(url).path)
    return match[1] if match else None


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _price(text: str) -> int | None:
    amount = re.sub(r"\s*(?:TND|DT)(?:\s+TTC)?$", "", text.strip(), flags=re.I)
    if re.fullmatch(r"\d{1,3}(?:\s\d{3})+(?:[.,]\d{1,3})?", amount):
        amount = re.sub(r"\s", "", amount)
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,3}", amount):
        amount = amount.replace(".", "")
    if not _PRICE.fullmatch(amount):
        return None
    return int(Decimal(amount.replace(",", ".")) * 1000)


def _spec_value(field: str, value: str) -> int | str | None:
    if field == "capacity_gb":
        sizes = set()
        for number, unit in _CAPACITY.findall(value):
            size = Decimal(number.replace(",", ".")) * (
                1000 if unit.lower() in {"to", "tb"} else 1
            )
            if size > 0 and size == size.to_integral_value():
                sizes.add(int(size))
        return next(iter(sizes)) if len(sizes) == 1 else None
    if field == "interface":
        interfaces = {
            name for name in ("NVMe", "SATA") if re.search(rf"\b{name}\b", value, re.I)
        }
        return next(iter(interfaces)) if len(interfaces) == 1 else None
    variants = {f"M.2 {size}" for size in _FORM.findall(value)}
    if _TWO_HALF.search(value):
        variants.add("2.5-inch")
    return next(iter(variants)) if len(variants) == 1 else None


def _availability(text: str) -> str | None:
    label = text.casefold().rstrip(" .!").rsplit(":", 1)[-1].strip()
    if label in {"en stock", "disponible", "disponible en ligne", "en stock en ligne"}:
        return "in_stock"
    if label == "sur commande":
        return "on_order"
    if label == "en arrivage":
        return "arriving"
    if label in {
        "hors stock",
        "rupture de stock",
        "en rupture de stock",
        "épuisé",
        "indisponible",
        "non disponible",
    }:
        return "unavailable"
    return None


def _spec_texts(region: Tag, owned) -> list[str]:
    snippets = []
    for row in region.select(
        "#description table tr, #product-details table tr, .product-features table tr"
    ):
        cells = row.find_all(("th", "td"), recursive=False)
        if len(cells) == 2 and owned(
            row, "#description, #product-details, .product-features, .tabs"
        ):
            snippets.append(f"{_text(cells[0])} : {_text(cells[1])}")
    for term in region.select(".product-features dt"):
        value = term.find_next_sibling("dd")
        if value is not None and owned(
            term, ".product-features, #product-details, .tabs"
        ):
            snippets.append(f"{_text(term)} : {_text(value)}")
    for description in region.select(
        "[id^='product-description-short'], [itemprop='description']"
    ):
        if not owned(
            description, "[id^='product-description-short'], .product-information"
        ):
            continue
        snippets.extend(re.split(r"\s+[-–—]\s+|\s*[\r\n]+\s*", _text(description)))
    return snippets


_IMAGE = re.compile(r"^https://www\.tunisianet\.com\.tn/[A-Za-z0-9_\-/%.]+\.(?:jpe?g|png|webp)$", re.I)


def _image(node: Tag | None) -> str | None:
    """The photo address the capture kept for a product, if it is a store image."""
    value = str(node.get("data-specialist-image") or "") if node is not None else ""
    return value if _IMAGE.fullmatch(value) and ".." not in value else None


def _offer(
    region: Tag,
    title: str,
    url: str,
    product_id: str,
    observation: PageObservation,
    *,
    detail: bool,
    scoped: bool = False,
    purchase_scope: Tag | None = None,
) -> Offer:
    evidence: dict[str, Evidence] = {}
    source = "detail" if detail else "listing"

    def owned(node: Tag, blocks: str) -> bool:
        if not detail:
            return True
        if purchase_scope is not None:
            primary_field = next(
                (
                    parent
                    for parent in (node, *node.parents)
                    if parent.parent is purchase_scope
                ),
                None,
            )
            if (
                primary_field is not None
                and primary_field.css.match(
                    ".product-prices, #stock_availability, #product-availability, .product-actions"
                )
                and primary_field.css.match(blocks + ", .product-prices")
            ):
                return True
        # Both flat and structured layouts require an explicit primary field
        # block, a direct property, or the same identity on the owning region.
        if scoped and any(
            ancestor is not region
            and ancestor.get("data-id-product") == product_id
            and ancestor.get("data-id-product-attribute")
            == region.get("data-id-product-attribute")
            for ancestor in node.parents
            if isinstance(ancestor, Tag)
        ):
            return True
        return node.parent is region or any(
            ancestor.parent is region and ancestor.css.match(blocks)
            for ancestor in node.parents
            if isinstance(ancestor, Tag)
        )

    variant = region.get("data-id-product-attribute")
    variant = str(variant) if variant and str(variant) != "0" else None

    def add(
        field: str,
        value: int | str | bool | None,
        excerpt: str,
        block: str = "specifications",
        *,
        basis=None,
    ) -> None:
        if value is None or (
            observation.historical
            and field in {"price_millimes", "in_stock", "availability"}
        ):
            return
        identity = f"{product_id}|{variant}|{source}|{block}|{observation.action_id}|{observation.captured_at.isoformat()}|{field}|{value}|{excerpt}"
        evidence_id = sha256(identity.encode("utf-8")).hexdigest()[:24]
        evidence[evidence_id] = Evidence(
            id=evidence_id,
            field=field,
            value=value,
            excerpt=excerpt[:400],
            url=observation.url,
            captured_at=observation.captured_at,
            source=source,
            observation_id=observation.action_id,
            owner_listing_id=product_id,
            owner_region=block,
            variant_id=variant,
            price_basis=basis,
        )

    price_rules = (
        ".current-price [itemprop='price'], .product-prices [itemprop='price'], .current-price .current-price-value"
        if detail
        else ".product-price-and-shipping [itemprop='price'], .product-price-and-shipping .price, .current-price .price"
    )
    for price in region.select(price_rules):
        if not owned(
            price,
            ".current-price, .product-prices, .product-information, .product-price-and-shipping",
        ):
            continue
        text = _text(price)
        price_context = " ".join(
            [
                text,
                *(
                    str(node.get("class", "")) + " " + str(node.get("id", ""))
                    for node in (price, *price.parents)
                    if node is not region
                ),
            ]
        )
        if re.search(
            r"mensualit|monthly|installment|par mois|échéance|/mois|credit-price|unit-price",
            price_context,
            re.I,
        ):
            continue
        basis = (
            "variant"
            if variant
            else "pack"
            if re.search(
                r"\b(?:lot|pack)\s+(?:de\s+)?\d+\b|(?:per pack|par lot)",
                title + " " + price_context,
                re.I,
            )
            else "listing"
        )
        amount = (
            _price(text) if re.search(r"(?:TND|DT)(?:\s+TTC)?$", text, re.I) else None
        )
        if amount is None and price.get("content") and not text:
            label = f"{price['content']} TND"
            add("price_millimes", _price(label), label, "purchase", basis=basis)
        elif amount is not None:
            add("price_millimes", amount, text, "purchase", basis=basis)
    for stock in region.select(
        "#stock_availability, #product-availability, [itemprop='availability']"
    ):
        if not owned(
            stock,
            "#stock_availability, #product-availability, .product-add-to-cart, .product-actions, .product-information, .product-prices",
        ):
            continue
        text = _text(stock)
        status = _availability(text)
        if status is None:
            marker = str(stock.get("href") or stock.get("content") or "")
            schema_status = marker.rsplit("/", 1)[-1].casefold()
            if schema_status in {"preorder", "backorder"}:
                status = "on_order"
            elif schema_status in _MARKETING_STOCK:
                status = (
                    "in_stock" if _MARKETING_STOCK[schema_status] else "unavailable"
                )
            text = text or marker
        if status is not None:
            add("availability", status, text, "availability")
            add("in_stock", status == "in_stock", text, "availability")

    specs = list(dict.fromkeys(_spec_texts(region, owned)))[:160]
    if not detail:
        # The card's short description carries the specs shoppers compare.
        for node in region.select(
            ".listds, .product-description-short, [itemprop='description']", limit=1
        ):
            if summary := _text(node)[:380]:
                add("spec_summary", summary, summary, "card")
    references = set()
    for snippet in specs:
        if fact := labeled_fact(snippet):
            key, value = fact
            add(f"spec_{key}", value, snippet)
            if key == "reference":
                references.add(value)
    for label, selector in (
        ("reference", "[itemprop='sku'], [itemprop='mpn'], .product-reference span"),
        ("brand", "[itemprop='brand'] [itemprop='name'], [itemprop='brand'][content]"),
    ):
        for node in region.select(selector):
            if not owned(
                node,
                ".product-reference, .product-information, #product-details, .product-manufacturer",
            ):
                continue
            value = _text(node) or str(node.get("content", ""))
            if value:
                add(f"spec_{label}", value, value)
                if label == "reference":
                    references.add(value)
    if detail and (kind := region.get("data-product-type")):
        add("spec_product_type", str(kind), str(kind), "primary_entity")
    if detail:
        identity = "\n".join([title, *sorted(references)])
        add("product_title", identity, title, "primary_heading")

    for field, label in (
        _SPEC_LABELS.items() if "/disques-ssd/" in urlsplit(url).path else ()
    ):
        labeled = [snippet for snippet in specs if label.match(snippet)]
        facts = {
            (value, snippet)
            for snippet in labeled
            if (value := _spec_value(field, snippet)) is not None
        }
        if facts:
            for value, snippet in sorted(facts):
                add(field, value, snippet)
        elif not labeled:
            add(field, _spec_value(field, title), title)
    return Offer(
        listing_id=product_id,
        title=title,
        url=url,
        evidence=tuple(evidence.values()),
        detail_observed_at=observation.captured_at if detail else None,
        detail_observation_id=observation.action_id if detail else None,
    )


def _parse_detail(
    soup: BeautifulSoup, target: str, observation: PageObservation
) -> PageRead:
    product_id = listing_id(target)
    canonical = soup.select_one("link[rel='canonical'][href]")
    if canonical is not None:
        actual = page_target(str(canonical["href"]), base=target)
        if actual is None or listing_id(actual) != product_id:
            return PageRead(outcome="unsupported_page")
        target = actual
    page = soup.select_one("#main") or soup.select_one("main")
    if page is None:
        return PageRead(outcome="unsupported_page")
    secondary = (
        "aside, article, .product-miniature, .product-accessories, .related-products, "
        ".crossselling, .featured-products, .product-variants, [itemprop='isRelatedTo'], [itemprop='isAccessoryOrSparePartFor']"
    )
    headings = [
        node
        for node in page.select("h1[itemprop='name'], h1.product-head1")
        if not any(
            parent.css.match(secondary)
            and not parent.css.match("[data-id-product], [itemtype$='/Product']")
            for parent in node.parents
        )
    ]
    if len(headings) != 1 or not (title := _text(headings[0])):
        return PageRead(outcome="unsupported_page")
    heading = headings[0]
    lineage = [node for node in heading.parents if isinstance(node, Tag)]
    entities = [
        node
        for node in lineage
        if node.css.match("[itemtype$='/Product'], [data-id-product]")
    ]
    if any(
        node.has_attr("data-id-product") and str(node["data-id-product"]) != product_id
        for node in entities
    ):
        return PageRead(outcome="unsupported_page")
    entity = next(
        (node for node in entities if node.has_attr("data-id-product") or canonical),
        None,
    )
    root = entity or heading.parent
    if root is None:
        return PageRead(outcome="unsupported_page")
    purchase_scope = None
    title_block = heading.parent
    if title_block.css.match(".pro-det"):
        panels = title_block.select(":scope > .act")
        if len(panels) == 1:
            purchase_scope = panels[0]

    # A structured Offer can be nested inside the heading's own purchase
    # panel. Keep it only if the primary price block identifies one Offer.
    primary_prices = (purchase_scope or root).select(":scope > .product-prices")
    primary_offers = []
    if len(primary_prices) == 1:
        price_block = primary_prices[0]
        if price_block.css.match("[itemtype$='/Offer']"):
            primary_offers.append(price_block)
        primary_offers.extend(
            price_block.select(":scope > [itemprop='offers'][itemtype$='/Offer']")
        )
    primary_offer = primary_offers[0] if len(primary_offers) == 1 else None

    # Preserve living references to the heading and review siblings only in the
    # selected product. Generic wrappers may contain their own product headings.
    protected = {id(node) for node in (heading, *lineage)}
    for node in root.select(
        secondary
        + ", [itemtype$='/Product'], [data-id-product], [data-id-product-attribute], [itemtype$='/Offer']"
    ):
        if node is root or node.parent is None or id(node) in protected:
            continue
        explicit = node.get("data-id-product")
        if explicit == product_id and not node.css.match(secondary):
            if not node.has_attr("data-id-product-attribute") or node.get(
                "data-id-product-attribute"
            ) == root.get("data-id-product-attribute"):
                continue
        if node is primary_offer and not node.has_attr("data-id-product"):
            continue
        node.decompose()
    for node in root.select("h1, h2, h3"):
        container = node.parent
        if (
            id(node) in protected
            or container is root
            or container is None
            or id(container) in protected
        ):
            continue
        if any(
            ancestor.css.match("#description, #product-details, .product-features")
            for ancestor in node.parents
        ):
            continue
        container.decompose()
    return PageRead(
        outcome="parsed",
        offers=(
            _offer(
                root,
                title,
                target,
                product_id,
                observation,
                detail=True,
                scoped=entity is not None,
                purchase_scope=purchase_scope,
            ).model_copy(update={"image_url": _image(soup.select_one("[data-specialist-image]"))}),
        ),
    )


def _category_links(soup: BeautifulSoup, target: str) -> dict[str, str]:
    if urlsplit(target).path != SEARCH:
        return {}
    links = {}
    for link in soup.select("nav[data-specialist-categories] a[href]", limit=300):
        label = _text(link)
        url = page_target(str(link["href"]), base=target)
        if (
            label
            and len(label) <= 120
            and url
            and re.fullmatch(r"/[1-9]\d*-[\w%.-]+", urlsplit(url).path)
        ):
            links[url.split("?", 1)[0]] = label
    return links


def _parse_listing(
    soup: BeautifulSoup, target: str, observation: PageObservation
) -> PageRead:
    category_links = _category_links(soup, target)
    region = soup.select_one("#js-product-list, .products.product-list, .products.row")
    cards = (
        region.select("article[data-id-product], .product-miniature[data-id-product]")
        if region
        else []
    )
    if not cards:
        if urlsplit(target).path == SEARCH and soup.select_one(
            "#products .page-not-found .search-widget"
        ):
            return PageRead(outcome="empty", category_links=category_links)
        content = soup.select_one("#products") or region
        if soup.select_one(
            "#product-search-no-matches, #js-product-list .no-products"
        ) or (
            content
            and re.search(
                r"\b(?:aucun produit|aucun résultat|il y a 0 produits?)\b",
                _text(content),
                re.I,
            )
        ):
            return PageRead(outcome="empty", category_links=category_links)
        return PageRead(outcome="unsupported_page", category_links=category_links)
    offers = {}
    usable_markup = False
    for card in cards:
        link = card.select_one(".product-title a[href], [itemprop='name'] a[href]")
        if link is None or not (title := _text(link)):
            continue
        usable_markup = True
        url = page_target(str(link["href"]), base=target)
        product_id = listing_id(url) if url else None
        if (
            product_id is None
            or url is None
            or str(card["data-id-product"]) != product_id
        ):
            continue
        candidate = _offer(card, title, url, product_id, observation, detail=False)
        candidate = candidate.model_copy(update={"image_url": _image(card)})
        previous = offers.get(product_id)
        if previous:
            evidence = {
                item.id: item for item in (*previous.evidence, *candidate.evidence)
            }
            candidate = candidate.model_copy(
                update={"evidence": tuple(evidence.values())}
            )
        offers[product_id] = candidate
    if not usable_markup:
        return PageRead(outcome="unsupported_page", category_links=category_links)
    price_filter = None
    slider = soup.select_one("nav[data-specialist-price]")
    if slider is not None:
        values = {
            key: " ".join(str(slider.get(f"data-{key}", "")).split())[:40]
            for key in ("label", "unit", "min", "max")
        }
        if values["label"] and values["unit"] and "/" not in values["label"] + values["unit"]:
            price_filter = values
    parts = urlsplit(target)
    scope = dict(parse_qsl(parts.query))
    scope.pop("page", None)
    next_pages = []
    for link in soup.select(
        ".pagination a[rel='next'][href], a.next[href], link[rel='next'][href]"
    ):
        url = page_target(str(link["href"]), base=target)
        if url is None or url == target:
            continue
        next_parts = urlsplit(url)
        parameters = dict(parse_qsl(next_parts.query))
        next_page = parameters.pop("page", None)
        if (
            next_parts.path == parts.path
            and parameters == scope
            and next_page is not None
        ):
            next_pages.append(url)
    return PageRead(
        outcome="parsed" if offers else "unsupported_page",
        offers=tuple(offers.values()),
        next_pages=tuple(dict.fromkeys(next_pages)),
        category_links=category_links,
        price_filter=price_filter,
    )


def parse_page(observation: PageObservation) -> PageRead:
    if observation.error:
        return PageRead(outcome=observation.error)
    target = page_target(observation.url)
    if target is None:
        return PageRead(outcome="unsupported_page")
    soup = BeautifulSoup(observation.html, "html.parser")
    if soup.select_one("#challenge-form, #cf-challenge-running"):
        return PageRead(outcome="blocked")
    if listing_id(target):
        return _parse_detail(soup, target, observation)
    return _parse_listing(soup, target, observation)
