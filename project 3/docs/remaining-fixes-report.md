# The Specialist remaining fixes

November 29, 2026. This report covers the changes on branch **project3-R** after the reviewed baseline **8a0b23a**.

**Release status.** The automated acceptance suite passed. Live release sign-off is pending Windows Chrome registration, installed-model checks, and a live retailer checkout handoff.

## Implementation and evidence

| Astra section | Change | Acceptance evidence |
| --- | --- | --- |
| A · Prices | Parse the full numeric expression once, with decimal arithmetic, supported grouping and multipliers, item scope and explicit inclusivity. Intersect bounds. Trace the shopper's price wording and disagreements with a model proposal. | Tested grouped French amounts one millime below, at, and above a strict limit. A fractional shorthand amount normalizes exactly. Malformed grouping, negative amounts and basket totals trigger clarification. |
| B · Request merge | A shared validated reducer handles field updates, clears and inheritance. Model proposals, offline requests, per-item jobs and cart-derived searches use the same update rules. Use case and unresolved qualifiers reach the answer. | Stock and nursery purpose persisted across offline, valid structured and malformed model paths. Clearing colour preserved a different attribute, stock and price. A multi-item relative edit applied once to the chosen item. |
| C · Fact ownership | Bind extraction to the primary heading and the matching product entity or a recognized primary field block. Carry listing owner, source region, capture, variant and excerpt. Current detail reads bypass the active tab snapshot. | Injecting a secondary offer left the primary price, stock and warranty unchanged. Missing primary stock yielded unknown. The capture replay demonstrated that old and fresh responses produced different evidence. |
| D · Product identity | Use the primary designation, independently identified brand, structured type or exact reference. Distinguish contradiction from unresolved identity. Keep an inspection opportunity for plausible unresolved cards within the existing read cap. | Laptop hinge, kettle base and mower blade did not qualify as their target products. The genuine products, a requested blade, a supported brand-prefixed title, and an exact reference passed. Unclear bundles stayed unresolved. |
| E · Compatibility | Persist the cart listing, variant, reference and reference source. Bind an exact fit sentence to a passing finding on the selected accessory's current primary listing. | A generic USB-C claim, a longer model number and an excluded variant produced no exact-fit claim. Positive model wording did. Cart reordering preserved the frozen selection by listing and variant. |
| F · Clarification | Save the original action, requested field, source case and revision, frozen options and language. A resolved answer gets one continuation ID. | Reopening SQLite preserved the warranty question and selected the same third URL. Out-of-range replies left the question open. A topic switch started a new search, and duplicate answers reused the same case. |
| G · Ranking | Require a current, owned, comparable cash price for a price-based objective. Keep missing price separate from product identity and preserve explicit tie preferences. | An unpriced-only search had no cheapest winner. An installment was excluded from a cash comparison. Equal prices stayed deterministic under reordered cards, and existing later-candidate, stale-price and near-budget tests passed. |
| H · Language | Render verified decisions with bounded English, French and Arabic wording. Carry locale through continuations. Keep the local model limited to interpretation and permitted presentation choices. | Four equivalent English, French, Arabic and Tunisian Arabic requests returned the same listing, integer price and on-order status. The suite preserved model outage and unsupported prose controls. |
| I · Route parity | Adapt legacy chat at the turn boundary. Revalidate saved matches under current ownership and decision rules. Use the same verified card projection for terminal answers and suppress duplicate final replies in the panel. | Public routes agreed on written price bounds. A simulated older checkpoint without ownership could not endorse its former result. Existing checkout fingerprint, stale child and worker resume controls passed. |

The LangGraph workflows, SQLite checkpoints, observation receipt and revision checks, bounded catalog reads, native messaging and retailer checkout recheck remain the operating infrastructure.

## Test record

- The original source export from **8a0b23a** passed **127 Python tests and 9 extension worker tests**. The first **16 new public-turn acceptance cases failed** on the same baseline for the intended reasons.
- The implementation passed **163 Python tests**, including **36 new acceptance cases**, and **9 extension worker tests**. Ruff and JavaScript syntax checks passed. Paired controls checked both erroneous confirmations and valid products that needed to remain eligible.
- The simulated browser journey used the real capture function with DOM and fetch doubles, native message framing, catalog extraction and verification, and the final turn's reply and card. It verified the source ID, excerpt and exact price for a fresh read.
- The clean Windows installer compiled the native host and its framed startup probe passed. Windows denied the subsequent Chrome host registry write with **Access is denied**.
- Live conditions were checked on November 29. Chrome's automation connection was unavailable and an isolated headless probe did not start. The local Ollama connection to port 11434 was denied.

## Remaining limits

The audit's historical replacement-display example is covered by a negative fixture. Its original multi-page recording and the previously uncaptured eighth URL remain a replay coverage gap. A fresh authenticated Chrome session is still needed to verify unpacked extension loading, a live search and inspection, a live follow-up, and retailer checkout navigation. The automated checkout checks cover changed-cart rejection and the approved handoff.

The parser takes a conservative approach to unfamiliar or ambiguous markup, accented or dialect-specific phrasing outside the tested set, unlabelled fit relationships, and prices with an unproven basis. Basket-wide affordability is explicitly clarified. Local-model accuracy and latency and independent human review of the localized wording remain unverified. Installer startup reused the available Python runtime, so downloading dependencies on an empty Windows machine remains unverified.
