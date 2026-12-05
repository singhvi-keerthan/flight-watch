# flight-watch: BLR → UDR fare alert (design)

Date: 2026-12-06. Status: approved by Keerthan, then superseded the same day. README.md holds what
was built. Changes since this draft: his answers (₹8.5k per person = ₹17,000 for 2; "make it total
10h"; email via the work sender; dead-man = the cron dashboard); the primary source moved from the
structured provider (first page only) to the full Google list read in Firecrawl's browser; Air
India prices come from Cleartrip.

## Intent

Keerthan is flying Bengaluru (BLR) → Udaipur (UDR), one way, 2 adults. He wants a cron that
watches the fare and pings him when it reaches his target, runs while his Mac sleeps, uses
every grey-area angle that actually exists on this route, and counters "the more you look, the
more it costs" (he believes sellers raise prices on people who keep checking).

One trip only. Not a general multi-route tool.

## His requirements (his words)

- "blr to udr one way 2 people"
- "either 7th feb after 2 pm or 8th morning until 8am and in between" → departure window
  2027-02-07 14:00 to 2027-02-08 08:00, local time (IST).
- "non stop or 1stop upto 8h"; OPEN: does 8h mean total trip time or layover time?
- "should ping if the price reaches 8.5k or under"; OPEN: ₹8,500 for both people, or per person?
- "u can decide the setup, it should run even if the mac is sleeping"
- "firecrawl or free - ur call"
- "go full on on grey area"
- "i personally believe in the asymmetry, so if u can build something to counter that, do it"
- Alert channel: OPEN.

## Verified state (2026-12-06)

- Firecrawl Alexandria provider `flights-google-com/flights/search_flights` returns live
  Google Flights rows (segments, local times, stops, duration, `price.amount` as the
  **one-way total for the whole party**, `price_scope: one_way_total`). Callable over REST:
  `POST https://api.firecrawl.dev/v2/scrape` with `{"alexandria": {provider, capability, options}}`.
  Cost: 5 credits per search (seen as `creditsCost: 5`). Team balance 97,361 / 100,000.
- Current in-window fares for 2 adults: cheapest ₹21,094 (6E5205 + 6E6794 via BOM, Feb 8
  03:15 → 08:45, 5h30). Nonstop 6E687 Feb 8 06:40 → 08:55 is ₹21,928. Feb 7 23:30 via BOM
  (6E6189 + 6E6794, arrives 08:45) is ₹21,412 but takes 9h15 total, with a 5h45 layover.
  Some Air India / SpiceJet rows come back with `price.amount: null`.
- Hidden-city through UDR: searched BLR→DEL, BLR→BOM, BLR→JAI with Google's connecting-airport
  filter set to UDR (Feb 7, plus DEL on Feb 8). Zero 1-stop itineraries via UDR; only nonstops
  came back. Not available on this route today.
- Self-transfer (two separate tickets): BLR→BOM 6E6189 ₹10,216 + BOM→UDR 6E6794 ₹14,726 =
  ₹24,942, which is more than the same two flights on one ticket (₹21,412). BLR→DEL + DEL→UDR is
  around ₹29k. Not cheaper today, but leg prices move on their own.
- Air India gap: Google shows `price.amount: null` for **every** Air India / Air India Express /
  SpiceJet BLR→UDR connecting itinerary, even with an airline-only filter (12 rows on Feb 8, all
  null). Several are inside the window: AI2758 + AI1771 (Feb 8 00:15 → 07:50 via DEL, 7h35) and
  AI2402 + AI2579 (Feb 8 07:15 → 12:10 via BOM, 4h55). Air India's single nonstop legs do have
  Google prices (BLR→BOM AI2402 ₹15,136; DEL→UDR AI1771 ₹11,004), so the gap is through-fares
  Google doesn't show, not missing flights.
- Country/currency: searching with market US / USD returned the same fares converted at one
  steady rate (INR/USD ratio 92.6 to 92.9 on every row). Google gives no point-of-sale
  difference, so there's nothing to gain there.

## Approaches considered

1. **GitHub Actions + Firecrawl Alexandria (chosen).** A private repo runs a Python script on a
   cron and commits price history back. It's free to run, doesn't depend on the Mac, the data is
   structured, and it's 5 credits per search.
2. Free Google Flights scraper (e.g. a protobuf `tfs` URL library) on GitHub Actions. $0, but
   GitHub runner IPs often get Google's consent/captcha pages and the page format breaks the
   parser without warning. Kept only as a fallback idea.
3. Claude cloud scheduled task. Runs an LLM agent each time: it can give different results run
   to run, costs tokens on every run, and is overkill for a price comparison.

## Design

**Schedule:** every 2 hours (GitHub cron, UTC). The script exits without searching once the
window has passed (after 2027-02-08 08:00 IST).

**Main check (every run, 2 searches = 10 credits):** BLR→UDR for 2027-02-07 and 2027-02-08,
2 adults, economy, INR, market IN, `max_stops: 1`, limit 50. Keep an itinerary only if:
- the first segment departs within [2027-02-07T14:00, 2027-02-08T08:00] local time
- stops ≤ 1
- it passes the duration rule (OPEN: total ≤ 480 min, or layover ≤ 480 min)
- `price.amount` is not null

The best price is the lowest kept total for both people.

**Grey-area sweeps:**
- Self-transfer (2 times a day, 6 searches = 30 credits): nonstop legs BLR→BOM and BLR→DEL on
  Feb 7 + Feb 8, and BOM→UDR and DEL→UDR on Feb 8. Pair a first leg with a second leg when:
  the first leg departs in the window, there are at least 3h between landing and the next
  departure (separate tickets, so the airline won't protect a missed connection), and it passes
  the same duration rule. Price = sum of both legs. Labelled "2 separate tickets: carry-on
  only, missed connection is your risk".
- Hidden-city re-check (weekly, 3 searches = 15 credits): BLR→{DEL, BOM, JAI} with connecting
  airport filter UDR. If an itinerary via UDR ever appears, it is evaluated on the first leg
  (BLR→UDR timing) and labelled "hidden-city: one-way, carry-on only, get off at UDR, against
  airline terms".
- Point-of-sale / currency: not built (see verified state).

**Air India coverage (Keerthan: "if its not working - u can use agent browser or playwright"):**
- Every alert and run log lists the in-window itineraries that have no price (flight numbers +
  times), so a flight that can never trigger an alert is still visible.
- Air India price check: a headless browser (Playwright, on the same GitHub runner) loads Air
  India's own fare search for BLR→UDR on both dates and reads the fares for the unpriced
  in-window flights. Feasibility spike first: airindia.com may block headless/cloud traffic.
  If it's blocked, fall back to the sum of Air India's single legs as a separately ticketed
  upper bound and say so.

**Alerting (OPEN channel):** alert when the best qualifying price (any source) is at or below
the threshold. Before alerting, run one fresh re-search of that date and confirm the price is
still there, so a stale cached result doesn't fire an alert. Alert again only when a new lower
price appears. If 3 runs in a row fail, send a health alert with the error, so a broken
watcher never goes quiet without a word.

**Counter to the asymmetry (his belief that looking raises the price):**
1. The cron does all the looking. Searches are stateless: no cookies, no login, run from
   Firecrawl's infrastructure, never tied to Keerthan. He stops checking by hand.
2. Every alert includes the clean reference price and the time it was seen, the Google Flights
   link, and the airline booking page.
3. Buying steps in the alert: open the link in a fresh private window, signed out of
   IndiGo/OTAs. If the checkout price is above the clean reference, that's the gap he believes
   in: close it and buy from a different fresh session. The comparison happens at the only
   moment it matters.

**Storage:** `data/history.jsonl` (one line per run: time, best price per source, top
itineraries) and `data/state.json` (last alerted price, consecutive failures, last sweep
times), committed back by the workflow.

**Credits:** about 120/day for the main check, 60/day for self-transfer, 15/week for
hidden-city. That's about 185/day, or about 11.8k from now until Feb 8 (about 6% of a 100k
monthly plan).

**Secrets:** `FIRECRAWL_API_KEY` plus whatever the alert channel needs, stored as GitHub Actions
secrets. Nothing is committed.

## Left to the builder

Code layout, retry/backoff on a failed Firecrawl call (1 retry), log format, and tests for the
filter and pairing logic (window edges, overnight arrivals, null prices, the 3h self-transfer
gap).
