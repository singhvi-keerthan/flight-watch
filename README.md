# flight-watch

Watches one trip, **Bengaluru (BLR) → Udaipur (UDR), one way, 2 adults**, and emails when the
fare reaches **₹18,000 for both (₹9,000 each)**. It runs on GitHub Actions 3 times a day (10:00, 16:00, 22:00 IST), so it
keeps going while the Mac sleeps, and it stops checking after the trip window closes.

## Keerthan's rules (his words, 2026-12-06)

| Rule | His words | In code (`watch.py`) |
|---|---|---|
| Route, party | "blr to udr one way 2 people" | `ORIGIN, DEST, ADULTS` |
| Window | "either 7th feb after 2 pm or 8th morning until 8am and in between" | departs 2027-02-07 14:00 to 2027-02-08 08:00 IST |
| Stops / time | "non stop or 1stop upto 8h", then "make it total 10h" | ≤ 1 stop, BLR departure to UDR arrival ≤ 10h |
| Alert | "should ping if the price reaches 8.5k or under", then "Per person (₹17,000 total)", then "up it to 18k" | `THRESHOLD = 18_000` for 2 |
| Channel | "Email", then "Reuse work sender" | meeting-mailer's Gmail app password, from and to the nexie.ai inbox |
| Setup / data | "u can decide the setup, it should run even if the mac is sleeping", "firecrawl or free - ur call" | GitHub Actions + Firecrawl |
| Grey area | "go full on on grey area" | self-transfer + hidden-city sweeps |
| Asymmetry | "i personally believe n the asymmetry, so if u can build something to counter that, do it" | see below |
| Dead-man | "we have a cron dashboard" | entry `flight-watch` in `scheduled-runs` jobs.json |

## What each run does

1. **Google Flights, full list** for Feb 7 and Feb 8, read by Firecrawl's cloud browser with
   "View more flights" clicked (1 credit per date). If that fails 3 times, it falls back to Firecrawl's
   structured Google Flights provider (5 credits, first page only).
2. **Cleartrip** for any in-window itinerary Google lists with no price (all Air India ones), one load
   per date + take-off slot (1 credit, stealth proxy). Every in-window fare that load returns is a
   candidate too, so a cheaper Cleartrip price for an IndiGo flight would also trigger ("ping if the price reaches").
3. **Self-transfer** (every 11h): nonstop BLR→BOM/DEL plus BOM/DEL→UDR on both dates, as 2 separate tickets
   with a ≥ 3h gap and the same 10h total limit (8 credits).
4. **Hidden-city** (every 6.5 days): tickets BLR→DEL/BOM/JAI whose first leg is BLR→UDR (6 × 5 credits).
5. **Alert** per ticket type (one ticket / 2 separate tickets / hidden-city): when the best qualifying
   fare is ≤ ₹18,000, re-check the exact itinerary (same flights, stops, connection) at its source, each
   source fetched once, every candidate tried in price order, email, then save "sent" immediately.
   One-ticket fares are alerted before the optional sweeps run. Email again only when the *confirmed*
   price is a new low, or after a complete read saw the fare back above ₹18,000 (an outage never re-arms).
6. **Health**: on the 3rd failed run in a row of any source, one email; another when it recovers.
   A failed email isn't marked as sent, so the next run retries it.
7. Appends a line to `data/history.jsonl` and commits `data/` back.

Credits (from the first live runs: 14, 27, 42): about 8–14 per normal run (the 5-credit fallback kicks in when Google errors), plus the sweeps. At 3 runs a day, roughly 40–55/day, about 2.5–3.5k until Feb 8.

## Countering the asymmetry

- No search ever runs from Keerthan's browser, account or IP: every read is a fresh Firecrawl
  cloud browser with no login. He doesn't need to look himself.
- Every alert carries the price the watcher saw, when it saw it, and the link.
- Buying steps in the email: open the link in a fresh private window, signed out. If checkout shows
  more, don't buy there; check from a second clean session (e.g. phone on mobile data). Fares also move
  when seats sell out or fees change, so one higher number isn't proof. Two clean sessions agreeing is the price.

## Verified 2026-12-06 (the evidence behind the design)

- **Google shows "Price unavailable" for every Air India / SpiceJet BLR→UDR itinerary**, in Firecrawl
  and in a clean headless browser alike (Feb 8: 88 of 96 rows; Feb 7: 76 of 86). So Air India prices come from Cleartrip.
- **The structured provider sees only Google's first page** (6 rows vs 96 after "View more flights").
  It missed IndiGo 01:00 → 08:45 at ₹21,094, which is in the window. Hence the full-list read as primary.
- **Site comparison, Feb 8, 2 adults**:

  | Flight | Google | Paytm | Cleartrip |
  |---|---|---|---|
  | 6E5205 + 6E6794, 03:15 → 08:45 | ₹21,094 | ₹21,304 | ₹21,304 |
  | 6E6334 + 6E6794, 01:00 → 08:45 | ₹21,094 | ₹21,304 | ₹21,304 |
  | 6E687 nonstop, 06:40 → 08:55 | ₹21,928 | ₹22,454 | ₹22,454 |
  | AI2758 + AI1771, 00:15 → 07:50 | no price | ₹24,508 | ₹24,508 |

  Skyscanner (captcha), ixigo (rate limit), MakeMyTrip and Goibibo (HTTP/2 error), EaseMyTrip (403),
  IndiGo direct (error page) and Air India direct (HTTP/2 error) all blocked a headless browser.
- **Hidden-city through UDR**: none exist (BLR→DEL/BOM/JAI with a UDR connection, both dates).
- **Self-transfer**: more expensive than the same flights on one ticket today (₹24,942 vs ₹21,412).
- **Country / currency**: Google shows the same fares converted (INR/USD 92.6–92.9 on every row). Not built.
- Cleartrip lists bank-card offers (e.g. HSBC Taj 20%, HSBC TravelOne 15%, Flipkart Axis/SBI 11%);
  caps and eligibility aren't verified, and alerts ignore them (open question to Keerthan).

## Later rulings (Keerthan, 2026-12-06)

- **Repo is public** ("Make repo public"): his 5 private monitors already use about 2,530 Actions min/month
  (estimated from run lengths), and a public repo's minutes are free. Checked before the switch: no
  keys or passwords in any file or commit; the commit email is already public on his `wheredoigo` repo.
- **Google + Cleartrip are enough** ("this should be fine as long as you can get the same flights"):
  Google's full list held every in-window flight seen on MakeMyTrip, EaseMyTrip and Skyscanner
  (Playwright check in a real Chrome window, same night). IndiGo fares were within ₹200–500 for 2 across
  sites. Air India varied more: AI 05:00 → 12:00 was ₹20,658 on MakeMyTrip vs ₹24,508 on Cleartrip.

- **Card offers count** (he listed his cards: HSBC Live+, HSBC Premier, HDFC Regalia Gold, Flipkart Axis,
  SBI BPCL, IDFC; then "Your call"). Verified on Cleartrip's offer pages 2026-12-06: CTFKAXIS (Flipkart
  Axis) flat 7% off, max ₹1,500 per domestic booking, plus 5% cashback later (not counted). HDFCREGALIACT is
  the same 7% / ₹1,500 but doesn't name Regalia Gold, so it's kept out of pricing. The HSBC Friday offer
  expired 26 Jun 2026; Cleartrip's SBI offer is for Flipkart SBI cards only; nothing for IDFC. So Cleartrip
  one-ticket fares are compared at list price minus min(7%, ₹1,500). Both offer pages are re-checked weekly.
  Caveat: Cleartrip's results page prints "Get ₹0 off on total with CTFKAXIS" next to every fare (probably
  because it doesn't know the card until payment; unverified), so the email says to confirm the code at checkout.
  First live run: IndiGo 01:00/03:15 on Cleartrip ₹21,304 → ₹19,813.

## My calls (Keerthan delegated setup/data; flip any of these)

- GitHub Actions, 3 runs a day at 10:00, 16:00, 22:00 IST (Keerthan 2026-12-06: "I won't be able to do anything anyway if it's in the night ... one at 10 am, probably one somewhere in the middle of the day, and one at 10 pm. Three are enough." 16:00 is my pick for the midday run). Was every 2h, then 6h. Not the Mac (it sleeps), not a Claude cloud task (tokens every run, results vary).
- Firecrawl, not a free scraper on GitHub runners (their IPs get Google consent/captcha pages).
- Self-transfer minimum gap 3h; hubs BOM and DEL, where today's in-window one-ticket connections go. HYD and JAI
  aren't swept (4 credits more per sweep each); Google's one-ticket list still includes any HYD connection.
- Dashboard group `unsorted` (the registry's convention for jobs Keerthan hasn't placed yet).

## Codex design review (2026-12-06), rulings

All 9 findings accepted: union + dedupe across both date searches with the window applied to dated departures and
departed flights excluded; onward self-transfer legs on both dates; full-list read + parse-rate check + per-source,
per-date failure tracking (finding 3 was confirmed by the 01:00 miss); off-the-hour cron + dashboard dead-man; one run
at a time, push retries, mark sent only after the email goes out; re-check the exact itinerary and fall
through to the next; hidden-city on both dates; dropped "sum of legs as an upper bound"; asymmetry
wording no longer claims personalization. Not built: a pending-alert queue with stable IDs (a failed send
leaves the alert armed, so the next run sends it).

## Codex code review, round 1 (2026-12-06), rulings

All 10 accepted and fixed, each with a regression test: (1) an alert still owed resets the sweep
timer; (2) every candidate checked, each source fetched once; (3) re-check matches flights, stops and
connection, filter runs before dedupe, fresh row re-validated; (4) new-low judged on the confirmed price,
outage doesn't re-arm; (5) partial Google reads retried, then reported as partial and counted in health;
(6) one-ticket alert before sweeps, state saved right after a send, 15-minute run budget; (7) Cleartrip
cards with dated arrivals ("9 Feb") parsed; (8) fallback legs re-checked with their original query;
(9) hidden-city tracked per query with a 4h retry backoff; (10) workflow fails loudly if staging fails.
Codex's one question (use Cleartrip's price when Google's is higher) was answered from Keerthan's rule:
any readable price counts.

## Codex code review, round 2, rulings

Fixed, each with a regression test: the self-transfer re-check applied the 08:00 departure cut-off to the
second leg, so a valid ₹16,000 pair could never alert (the window now applies to the trip); one row per
source, so a vanished Cleartrip quote can't hide Google's; a failed re-check fetch is remembered for the run;
Google retries keep readable rows; a flight missing from a partial re-check is "unknown" (retry next run),
not "gone"; hidden-city keeps each query's latest result and re-arms on all six; successful re-checks clear
failure streaks; an owed self-transfer alert re-sweeps next run, an owed hidden-city alert re-runs only its
query; a partial Cleartrip read blocks re-arming; contradictory "+1 day" cards are dropped; a crash still saves
state and the run record. Kept by design: partial reads exit 0 (health emails after 3 in a row instead
of a red run on every Google blip); the fresh row is validated against the run's start time (under 15 min apart).

## Codex code review, round 3, rulings

Fixed, with tests: every candidate is re-checked and the cheapest confirmed fare is the one emailed
(it had sent ₹16,900 while ₹15,500 confirmed in the same read); the email lists only re-confirmed
alternatives; any unparsed Google row makes the read partial; rows are merged across Google retries;
a flight missing from the structured provider's first page is "unknown"; a failed hidden-city query
drops its old result and has its own health streak. Kept: SMTP accepts before the "sent" checkpoint (no
idempotent sender; worst case is a duplicate email, never a lost one); an owed hidden-city alert re-runs
every query that found a target fare; one airline can't leave BLR twice at the same minute, so dedupe
ignores flight numbers. Also fixed after the second dry run: Cleartrip's compact cards (no connection
airport) now price Google's unpriced rows, e.g. AI 22:00 Feb 7.

## Dry runs (real data, no email)

- 01:55 IST: Google priced IndiGo only; Cleartrip priced 5 Air India itineraries; hidden-city 0; 44 credits.
- 02:08 IST: Google priced Air India too: AI 00:15 → 07:50 via DEL at ₹18,922 for 2, below IndiGo's ₹21,094.
  Google's Air India prices come and go, which is why Cleartrip stays in the loop. Self-transfer 31 pairs,
  best ₹23,646; hidden-city 0; 44 credits; 373 s.

## Operate

- Run now: `gh workflow run watch.yml -R singhvi-keerthan/flight-watch`
- Test the email path: `gh workflow run watch.yml -R singhvi-keerthan/flight-watch -f test_email=true`
  (Run 2026-12-06 02:32 IST: Keerthan confirmed the test email reached his nexie.ai inbox.)
- Local dry run (prints emails): `FIRECRAWL_API_KEY=... DRY_RUN=1 FW_DATA=/tmp/fw python3 -I watch.py`
- Tests: `python3 -I -m unittest discover -s tests`
- Change the target: `THRESHOLD` in `watch.py`, push.
- After the trip: disable the workflow (`gh workflow disable watch.yml -R singhvi-keerthan/flight-watch`) and
  remove the `flight-watch` entry from `~/schedule-dashboard/jobs.json`.
- Secrets: `FIRECRAWL_API_KEY`, `SMTP_USER`, `SMTP_APP_PASSWORD`, `MAIL_TO`.
