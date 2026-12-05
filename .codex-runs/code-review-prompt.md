Review the code in this repo before it goes live: watch.py, tests/test_watch.py, .github/workflows/watch.yml. README.md states the owner's rules (quoted) and the intended behaviour; docs/superpowers/specs/ has the earlier design and your own design review is reflected in README "Codex design review". Shell network is off; web_search works.

Context: a one-trip fare watcher (BLR->UDR, 2 adults, departures 2027-02-07 14:00 to 2027-02-08 08:00 IST, <=1 stop, total <=10h, alert at <=₹17,000 total). Runs on GitHub Actions every 2h. Reads Google Flights via Firecrawl's cloud browser (parses aria-labels), Cleartrip via Firecrawl (parses innerText cards), and Firecrawl's structured provider as fallback / hidden-city. Fixtures in tests/fixtures are real pages captured today. The tests pass (python3 -I -m unittest discover -s tests).

Find real defects, especially:
1. Any path where a qualifying fare <= threshold exists in the data but no email goes out (silent miss), or an email goes out for something that does not meet the rules.
2. Parser fragility: label/card formats, timezones, overnight dates, Dec->Feb year handling, "+1 day", airline naming mismatches between Google and Cleartrip, duplicates.
3. State/alert logic: armed/last semantics, per-kind tracks, sweeps that did not run this time, failed sends, health streak counting and recovery mails, state written when the run crashes midway (an uncaught exception before save()).
4. Workflow: secrets, commit-back, concurrency, inputs on scheduled runs, exit codes.
5. Credit waste or runaway loops.

Rules: do not edit files. Do not make product decisions; anything only the owner (Keerthan) can decide goes under QUESTIONS FOR KEERTHAN. Output a numbered list: severity (high/medium/low), file:line, concrete failure scenario, fix. Under 700 words.
