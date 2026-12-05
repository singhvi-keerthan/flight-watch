# flight-watch

Watches one trip, **Bengaluru (BLR) → Udaipur (UDR), one way, 2 adults**, and emails when the
fare reaches **₹17,000 for both (₹8,500 each)**. It runs on GitHub Actions every 2 hours, so it
keeps going while the Mac sleeps, and it stops checking after the trip window closes.

## Keerthan's rules (his words, 2026-12-06)

| Rule | His words | In code (`watch.py`) |
|---|---|---|
| Route, party | "blr to udr one way 2 people" | `ORIGIN, DEST, ADULTS` |
| Window | "either 7th feb after 2 pm or 8th morning until 8am and in between" | departs 2027-02-07 14:00 to 2027-02-08 08:00 IST |
| Stops / time | "non stop or 1stop upto 8h", then "make it total 10h" | ≤ 1 stop, BLR departure to UDR arrival ≤ 10h |
| Alert | "should ping if the price reaches 8.5k or under", then "Per person (₹17,000 total)" | `THRESHOLD = 17_000` for 2 |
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
   per date + take-off slot (1 credit, stealth proxy).
3. **Self-transfer** (every 11h): nonstop BLR→BOM/DEL plus BOM/DEL→UDR on both dates, as 2 separate tickets
   with a ≥ 3h gap and the same 10h total limit (8 credits).
4. **Hidden-city** (every 6.5 days): tickets BLR→DEL/BOM/JAI whose first leg is BLR→UDR (6 × 5 credits).
5. **Alert** per ticket type (one ticket / 2 separate tickets / hidden-city): when the best qualifying
   fare is ≤ ₹17,000, re-check that exact itinerary at its source (falling through to the next-cheapest
   if it's gone), email, then mark it sent. Email again only on a new low, or after the fare went
   back above ₹17,000 and returns.
6. **Health**: on the 3rd failed run in a row of any source, one email; another when it recovers.
   A failed email isn't marked as sent, so the next run retries it.
7. Appends a line to `data/history.jsonl` and commits `data/` back.

Credits: about 4 per run on average, plus the sweeps. Roughly 70/day, about 4.5k until Feb 8.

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

## My calls (Keerthan delegated setup/data; flip any of these)

- GitHub Actions in a private repo, every 2h at :23 UTC. Not the Mac (it sleeps), not a Claude cloud task (tokens every run, results vary).
- Firecrawl, not a free scraper on GitHub runners (their IPs get Google consent/captcha pages).
- Self-transfer minimum gap 3h; hubs BOM and DEL (the only hubs with onward UDR flights in the window).
- Dashboard group `unsorted` (the registry's convention for jobs Keerthan hasn't placed yet).

## Codex design review (2026-12-06), rulings

All 9 findings accepted: union + dedupe across both date searches with the window applied to dated departures and
departed flights excluded; onward self-transfer legs on both dates; full-list read + parse-rate check + per-source,
per-date failure tracking (finding 3 was confirmed by the 01:00 miss); off-the-hour cron + dashboard dead-man; one run
at a time, push retries, mark sent only after the email goes out; re-check the exact itinerary and fall
through to the next; hidden-city on both dates; dropped "sum of legs as an upper bound"; asymmetry
wording no longer claims personalization. Not built: a pending-alert queue with stable IDs (a failed send
leaves the alert armed, so the next run sends it).

## Operate

- Run now: `gh workflow run watch.yml -R singhvi-keerthan/flight-watch`
- Test the email path: `gh workflow run watch.yml -R singhvi-keerthan/flight-watch -f test_email=true`
- Local dry run (prints emails): `FIRECRAWL_API_KEY=... DRY_RUN=1 FW_DATA=/tmp/fw python3 -I watch.py`
- Tests: `python3 -I -m unittest discover -s tests`
- Change the target: `THRESHOLD` in `watch.py`, push.
- After the trip: disable the workflow (`gh workflow disable watch.yml -R singhvi-keerthan/flight-watch`) and
  remove the `flight-watch` entry from `~/schedule-dashboard/jobs.json`.
- Secrets: `FIRECRAWL_API_KEY`, `SMTP_USER`, `SMTP_APP_PASSWORD`, `MAIL_TO`.
