You are the implementer on this repo (Claude reviews your diff). New owner-approved feature: count Keerthan's credit-card instant discount on Cleartrip fares.

Owner input (his words): he listed his cards: "HSBC Lib Plus, HSBC Premier, HDFC Regalia Gold, Flipkart Axis, SPI BPCL, IDFC Millennium". Claude verified Cleartrip's offer pages on 2026-12-06:
- CTFKAXIS (Flipkart Axis Bank credit card): "Flat 7% instant off" on flights, "Customer can avail up to ₹1,500 on domestic flights", "once per card per product", plus 5% cashback from Axis later on the statement (NOT instant). Source: https://www.cleartrip.com/all-offers/flipkart-axis-cc-ct-special-offer/
- HDFCREGALIACT (HDFC Regalia & Millenia cards): Flat 7% off domestic, max ₹1,500, valid till 12 Nov 2027. Source: https://www.cleartrip.com/all-offers/flights-hdfc-regalia-millenia/ (Regalia Gold not named; same value as CTFKAXIS, so it changes nothing).
- HSBC Friday offer: expired 26 Jun 2026 -> excluded. No offers for SBI BPCL or IDFC.

Implement in watch.py, with regression tests in tests/test_watch.py:
1. A small CARD_OFFERS config: code, card, pct=7, cap_domestic=1500, source URL, verified date "2026-12-06", and a check phrase per offer page ("7%" and the code).
2. Effective price for Cleartrip-sourced one-ticket fares = price - min(round(price*0.07), 1500) using the best applicable offer (one coupon per booking). Google and API fares get no card discount. Self-transfer and hidden-city: no card discount. Keep the original list price on the offer too.
3. Alerting uses the effective price for the threshold, ranking, new-low rule and email subject. The email shows: list price on Cleartrip, the code and card, the discount, the effective price, the 5% cashback note (not counted), and "confirm the code applies at checkout".
4. Cleartrip must now be read for every take-off slot that contains a time-qualified main-route itinerary (priced or not), not only unpriced ones, so IndiGo fares get the discounted comparison. Keep one load per (date, slot).
5. Weekly offer check (reuse the per-query sweep pattern, e.g. every 156h): scrape each offer page via Firecrawl (formats markdown, onlyMainContent, 1 credit) and keep the offer active only if the page still shows its code and "7%". If an offer page no longer shows them, drop that offer from effective pricing and record a status entry. If the page can't be read, keep the last known state but record FAIL in status (health counts it). Store the last result in state.
6. Confirmation re-checks the Cleartrip list price and recomputes the effective price.

Constraints: rules/constants unchanged (window, 10h, ₹17,000 for 2, schedule). Stdlib only. Minimal diff. Keep all 73 existing tests passing. Do not touch README.md, the workflow or data/. Do not commit. Owner-only decisions: list under QUESTIONS FOR KEERTHAN, do not decide. Shell network is off. Final message: changes (file:function), tests added, test-run line.
