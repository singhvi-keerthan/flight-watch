You are reviewing a design doc before anything is built. Read docs/superpowers/specs/2026-12-06-flight-watch-design.md in this repo.

Context: a personal one-trip fare watcher (BLR -> UDR, one way, 2 adults, departures 2027-02-07 14:00 to 2027-02-08 08:00 IST). It runs on GitHub Actions every 2h and calls Firecrawl's Alexandria Google Flights provider over REST (5 credits/search). The "Verified state" section comes from real searches run today. Shell network is off in your sandbox; your web_search tool works if you need to check something (e.g. GitHub Actions cron behaviour, Air India site bot protection).

Review for:
1. Correctness gaps in the filtering/pairing logic: window edges, overnight arrivals, itineraries that depart Feb 7 but appear only in the Feb 8 search or vice versa, null prices, duplicates across the two date searches, timezone handling (GitHub cron is UTC, flight times are local IST).
2. Silent-failure risks: anything that could make the watcher stop alerting without anyone noticing (GitHub disabling schedules, commit-back conflicts, Firecrawl schema drift, the provider returning only a first results page, alert dedupe suppressing a real drop).
3. Whether the grey-area sweeps (self-transfer pairing, hidden-city re-check) and the Air India browser check are sound and worth their cost, or wasteful.
4. Whether the "asymmetry counter" (stateless searching + clean-checkout protocol) is honest and does what it says.
5. Anything simpler that would do the same job.

Rules: do not make product decisions. If a finding needs a choice that only the owner (Keerthan) can make, list it as a QUESTION FOR KEERTHAN, not as a recommendation. Do not edit files. Output: a numbered list of findings, each with severity (high/medium/low), the exact doc line or section it applies to, the concrete failure scenario, and the fix. Then a separate list of questions for Keerthan, if any. Keep it under 700 words.
