Round 4 review of this repo (watch.py, tests/test_watch.py, .github/workflows/watch.yml). Your round-3 review is .codex-runs/code-review-3.txt; the fix commit is HEAD (`git diff HEAD~1 -- watch.py tests`). README.md has the owner's rules. Shell network is off.

Rulings already made (do not re-raise unless the reasoning is wrong):
- SMTP acceptance before the state checkpoint stays: no idempotent sender exists; worst case is a duplicate email, never a lost one.
- An owed hidden-city alert re-runs every query that found a target fare: intended scope.
- Dedupe within one source merges same airline + departure + arrival + stops + connection even with different flight numbers: one airline can't depart BLR twice at the same minute.
- Partial reads exit 0 (health emails after 3 in a row); fresh rows validated against run-start time; self-transfer sweep is one unit; Cleartrip prices count even when Google is higher (owner's rule).
Also new since round 3: same_trip() lets a Cleartrip compact card with no connection airport match on airline group + times + stops.

1. Round-3 items: FIXED / NOT FIXED / PARTIAL with proving line.
2. NEW defects only if they can cause a missed alert, a wrong alert, lost state, a crash, or credit runaway. Severity, file:line, concrete scenario, fix. If there are none, say "No blocking defects."
Do not edit files. Under 350 words.
