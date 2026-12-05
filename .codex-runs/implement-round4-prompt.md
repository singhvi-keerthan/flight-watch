You are now the implementer on this repo (roles swapped after 4 review rounds). Claude will review your diff. Goal: a one-trip fare watcher (BLR->UDR, 2 adults, departures 2027-02-07 14:00 to 2027-02-08 08:00 IST, <=1 stop, total <=10h, email at <=₹17,000 for 2) that never misses a qualifying fare and never sends a wrong or duplicate alert. Read README.md (owner's rules, quoted) and your own reviews in .codex-runs/code-review-{1,2,3,4}.txt (code-review.txt is round 1).

Implement exactly these accepted round-4 fixes in watch.py, each with a regression test in tests/test_watch.py:
1. Live.google merges rows across retries by ITINERARY (match_key), not by label text; a later attempt's quote supersedes an earlier one for the same itinerary; coverage = unique itineraries vs Google's advertised result count. Confirmation must never email a superseded quote.
2. When fewer than 80% of labels parse, still return the readable rows as partial (do not discard a valid fare). In run(), when a main-route Google read is partial, ALSO add the structured-provider fallback rows for that date (dedupe keeps the lowest real price per source).
3. Cross-layout Cleartrip matching: a compact card (one flight number, no connection airport) and a detailed card (all flight numbers, connection airport) for the same trip must match: same airline group, departure, arrival, stops, and the compact card's flight number equals the detailed card's FIRST flight number; any known field that conflicts rejects the match. Use it in confirm() (same_itinerary) and fill_prices() (same_trip).
4. Re-arming must not happen on a read that did not cover the source of the last alert: store the alerted fare's refetch descriptor (and legs' descriptors for self-transfer) in the alert state; re-arm only if that source was successfully and completely read this run and showed no fare <= threshold. A self-transfer sweep that used the first-page API fallback for any leg counts as incomplete (no re-arm).
5. Hidden-city: an observation older than that query's latest fail_at must not count towards re-arming.

Owner rulings and constraints (do not change these):
- Rules/constants (window, 10h, ₹17,000, 2 adults, schedule, hubs) stay as they are. Stdlib only. Do not touch README.md, the workflow, or data/.
- SMTP-before-checkpoint stays; owed hidden-city alert re-runs queries that found target fares; one airline can't depart BLR twice in the same minute; partial reads exit 0; Cleartrip prices count even when Google is higher.
- Keep every existing test passing (python3 -I -m unittest discover -s tests). Minimal diff: do not refactor unrelated code.
- Do not commit. Leave changes in the working tree.
- Any decision only the owner (Keerthan) can make: do not decide it; list it under QUESTIONS FOR KEERTHAN.
Shell network is off. Final message: what you changed (file:function), the tests you added, the test run result line, and any questions.
