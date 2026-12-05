Round 3 review of this repo (watch.py, tests/test_watch.py, .github/workflows/watch.yml). Your round-2 review is .codex-runs/code-review-2.txt; the fix commit is HEAD (`git diff HEAD~1 -- watch.py tests .github`). README.md has the owner's rules. Shell network is off.

Rulings already made on round 2 (do not re-raise unless the reasoning is wrong): partial reads still exit 0 by design (health emails after 3 in a row); the fresh row is validated against run-start time (it carries the matched itinerary's own dep/arr, and run start vs now differ by < 15 min); the self-transfer sweep stays one unit because pairs need all legs from the same run; Cleartrip prices count even when Google is higher (owner's rule: "ping if the price reaches 8.5k").

1. For each round-2 item, FIXED / NOT FIXED / PARTIAL with the proving line.
2. NEW defects only if they can cause a missed alert, a wrong alert, lost state, a crash, or credit runaway. Severity, file:line, concrete scenario, fix.
Do not edit files. Under 400 words.
