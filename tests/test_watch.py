"""Tests for watch.py. Fixtures are real pages captured 2026-12-06. Run: python3 -I -m unittest discover -s tests"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ["FW_DATA"] = tempfile.mkdtemp()
import watch as w  # noqa: E402

FX = HERE / "fixtures"
NOW = dt.datetime(2026, 12, 6, 2, 0, tzinfo=w.IST)


def google_rows(date="2027-02-08"):
    labels = json.loads((FX / f"google_{date}.json").read_text())["labels"]
    return [w.parse_google_label(lab, date, "BLR", "UDR", "https://g") for lab in labels]


def offer(dep, dur, price=10000, stops=1, airline="IndiGo", kind="through", **kw):
    d = dt.datetime.fromisoformat(dep).replace(tzinfo=w.IST)
    return {"source": "google", "kind": kind, "price": price, "airline": airline, "flights": None,
            "dep": d.isoformat(), "arr": (d + dt.timedelta(minutes=dur)).isoformat(), "dur": dur,
            "stops": stops, "via": ["Mumbai"] if stops else [], "lay": [], "origin": "BLR", "dest": "UDR",
            "link": "https://g", "refetch": ["google", dep[:10], "BLR", "UDR"], **kw}


class GoogleLink(unittest.TestCase):
    def test_reproduces_googles_own_link(self):
        self.assertIn("tfs=CBwQAhogEgoyMDI3LTAyLTA4KAFqBwgBEgNCTFJyBwgBEgNVRFJAAUABSAFwAZgBAg&",
                      w.google_url("2027-02-08", "BLR", "UDR", max_stops=1))


class ParseGoogle(unittest.TestCase):
    def test_every_row_parses(self):
        rows = google_rows()
        self.assertEqual(len(rows), 96)
        self.assertTrue(all(rows))

    def test_known_rows(self):
        rows = {(r["dep"][11:16], r["airline"], r["arr"][11:16]): r for r in google_rows()}
        r = rows[("01:00", "IndiGo", "08:45")]  # the in-window fare the first-page API missed
        self.assertEqual((r["price"], r["dur"], r["stops"], r["via"]), (21094, 465, 1, ["Mumbai"]))
        self.assertEqual(rows[("06:40", "IndiGo", "08:55")]["stops"], 0)
        ai = rows[("00:15", "Air India", "07:50")]
        self.assertIsNone(ai["price"])  # "Total price is unavailable"
        self.assertEqual(ai["via"], ["New Delhi"])


class ParseCleartrip(unittest.TestCase):
    def test_layout_a_has_air_india_prices(self):
        rows = w.parse_cleartrip((FX / "cleartrip_A_2027-02-08.txt").read_text(), "2027-02-08")
        self.assertGreaterEqual(len(rows), 20)
        ai = [r for r in rows if r["flights"] == ["AI2758", "AI1771"]][0]
        self.assertEqual((ai["price"], ai["dur"], ai["arr"][:16]), (24508, 455, "2027-02-08T07:50"))
        self.assertEqual(ai["via"], ["DEL"])

    def test_layout_b_overnight_arrival(self):
        rows = w.parse_cleartrip((FX / "cleartrip_B_2027-02-07.txt").read_text(), "2027-02-07")
        r = [x for x in rows if x["flights"] == ["AI2802"]][0]
        self.assertEqual((r["dep"][:16], r["arr"][:16], r["price"]), ("2027-02-07T21:00", "2027-02-08T07:50", 20658))

    def test_fill_prices_bridges_air_india_express_naming(self):
        g = [r for r in google_rows() if r["price"] is None and r["dep"][11:16] == "05:30" and r["arr"][11:16] == "12:00"]
        self.assertTrue(g and g[0]["airline"].startswith("Air India Express"))
        ct = w.parse_cleartrip((FX / "cleartrip_A_2027-02-08.txt").read_text(), "2027-02-08")
        self.assertEqual(w.fill_prices(g, ct), 1)
        self.assertEqual(g[0]["flights"], ["AI9547", "AI1737"])

    def test_fill_prices_matches_google_unpriced_row(self):
        g = [r for r in google_rows() if r["price"] is None and r["dep"][11:16] == "00:15" and r["arr"][11:16] == "07:50"]
        ct = w.parse_cleartrip((FX / "cleartrip_A_2027-02-08.txt").read_text(), "2027-02-08")
        self.assertEqual(w.fill_prices(g, ct), 1)
        self.assertEqual((g[0]["price"], g[0]["source"], g[0]["flights"]), (24508, "cleartrip", ["AI2758", "AI1771"]))


class Rules(unittest.TestCase):
    def test_window_edges(self):
        self.assertTrue(w.time_ok(offer("2027-02-07T14:00", 120), NOW))
        self.assertFalse(w.time_ok(offer("2027-02-07T13:59", 120), NOW))
        self.assertTrue(w.time_ok(offer("2027-02-08T08:00", 120), NOW))
        self.assertFalse(w.time_ok(offer("2027-02-08T08:01", 120), NOW))

    def test_ten_hours_is_whole_trip(self):
        self.assertTrue(w.time_ok(offer("2027-02-08T01:00", 600), NOW))
        self.assertFalse(w.time_ok(offer("2027-02-08T01:00", 601), NOW))
        # "make it total 10h": the 23:30 via Mumbai (9h15 total) is in, AI 21:00 (10h50) is out
        self.assertTrue(w.time_ok(offer("2027-02-07T23:30", 555), NOW))
        self.assertFalse(w.time_ok(offer("2027-02-07T21:00", 650), NOW))

    def test_stops_and_departed(self):
        self.assertFalse(w.time_ok(offer("2027-02-08T03:00", 300, stops=2), NOW))
        later = dt.datetime(2027, 2, 8, 4, 0, tzinfo=w.IST)
        self.assertFalse(w.time_ok(offer("2027-02-08T03:15", 330), later))

    def test_real_feb8_qualifiers(self):
        q = sorted((r["dep"][11:16], r["airline"], r["price"]) for r in google_rows() if w.time_ok(r, NOW))
        self.assertIn(("01:00", "IndiGo", 21094), q)
        self.assertIn(("03:15", "IndiGo", 21094), q)
        self.assertIn(("06:40", "IndiGo", 21928), q)
        self.assertIn(("00:15", "Air India", None), q)
        self.assertNotIn("09:55", [x[0] for x in q])

    def test_dedupe_keeps_lowest_real_price(self):
        a, b, c = offer("2027-02-08T01:00", 465, 21500), offer("2027-02-08T01:00", 465, 21094), offer("2027-02-08T01:00", 465, None)
        self.assertEqual([o["price"] for o in w.dedupe([c, a, b])], [21094])


class SelfTransfer(unittest.TestCase):
    def leg(self, o, d, dep, dur, price):
        x = offer(dep, dur, price, stops=0)
        x.update(origin=o, dest=d)
        return x

    def test_pairs_need_3h_gap_and_8h_total(self):
        a = self.leg("BLR", "BOM", "2027-02-08T03:15", 110, 9000)          # lands 05:05
        ok = self.leg("BOM", "UDR", "2027-02-08T08:05", 90, 7000)          # 3h00 gap, 6h20 total
        tight = self.leg("BOM", "UDR", "2027-02-08T08:04", 90, 6000)       # 2h59 gap
        long_ = self.leg("BOM", "UDR", "2027-02-08T12:00", 90, 5000)       # 10h15 total
        wrong_hub = self.leg("DEL", "UDR", "2027-02-08T09:00", 80, 4000)
        pairs = w.pair_self_transfer([a], [ok, tight, long_, wrong_hub], NOW)
        self.assertEqual([(p["price"], p["lay"]) for p in pairs], [(16000, [180])])


class Alerts(unittest.TestCase):
    def test_state_machine(self):
        st = {"armed": True, "last": None}
        self.assertFalse(w.should_alert(st, 17001))
        self.assertTrue(w.should_alert(st, 17000))
        st.update(armed=False, last=17000)
        self.assertFalse(w.should_alert(st, 17000))   # same price, already told
        self.assertTrue(w.should_alert(st, 16500))    # new low
        st.update(last=16500)
        self.assertFalse(w.should_alert(st, 18000))   # went back above -> re-armed
        self.assertTrue(st["armed"])
        self.assertTrue(w.should_alert(st, 16500))    # reached again


class FakeFetch:
    """google() returns scripted rows; records calls."""
    def __init__(self, rows_by_call):
        self.rows_by_call, self.calls, self.fc = list(rows_by_call), [], None

    def google(self, date, origin, dest, max_stops=None):
        self.calls.append(("google", date, origin, dest))
        rows = self.rows_by_call.pop(0) if self.rows_by_call else []
        return [r for r in rows if r["dep"][:10] == date or (origin, dest) != ("BLR", "UDR")], {"rows": len(rows)}

    def api(self, *a, **k):
        raise RuntimeError("api not scripted")

    def cleartrip(self, *a, **k):
        raise RuntimeError("cleartrip not scripted")


class RunFlow(unittest.TestCase):
    def setUp(self):
        os.environ["FW_DATA"] = tempfile.mkdtemp()
        w.DATA = Path(os.environ["FW_DATA"])
        (w.DATA).mkdir(parents=True, exist_ok=True)
        # skip sweeps in these tests
        (w.DATA / "state.json").write_text(json.dumps({"last_sweep": {"self-transfer": NOW.isoformat(), "hidden-city": NOW.isoformat()}}))

    def test_confirm_falls_through_to_next_candidate(self):
        cheap, second = offer("2027-02-08T01:00", 465, 15000), offer("2027-02-08T03:15", 330, 16000)
        # run: Feb 7 search, Feb 8 search, then confirm #1 (cheap gone), confirm #2 (still there)
        fetch = FakeFetch([[], [cheap, second], [offer("2027-02-08T01:00", 465, 21000), second], [second]])
        sent = []
        rc = w.run(fetch, NOW, send=lambda s, b: sent.append((s, b)))
        self.assertEqual(rc, 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("₹16,000", sent[0][0])
        st = json.loads((w.DATA / "state.json").read_text())["alerts"]["through"]
        self.assertEqual((st["armed"], st["last"]), (False, 16000))

    def test_failed_email_does_not_mark_alerted(self):
        o = offer("2027-02-08T01:00", 465, 15000)
        fetch = FakeFetch([[], [o], [o]])
        def boom(s, b):
            raise OSError("smtp down")
        rc = w.run(fetch, NOW, send=boom)
        self.assertEqual(rc, 1)
        st = json.loads((w.DATA / "state.json").read_text())["alerts"]["through"]
        self.assertTrue(st["armed"])

    def test_no_alert_above_threshold_and_history_written(self):
        fetch = FakeFetch([[], [offer("2027-02-08T01:00", 465, 21094)]])
        sent = []
        w.run(fetch, NOW, send=lambda s, b: sent.append(s))
        self.assertEqual(sent, [])
        rec = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["best"]["through"]["price"], 21094)

    def test_health_alert_on_third_failure_then_recovery(self):
        class Broken(FakeFetch):
            def google(self, *a, **k):
                raise RuntimeError("Google: 'Oops, something went wrong'")
        sent = []
        for _ in range(3):
            w.run(Broken([]), NOW, send=lambda s, b: sent.append(s))
        self.assertTrue(any("google:2027-02-07 failing (3 runs in a row)" in s for s in sent))
        n = len(sent)
        w.run(Broken([]), NOW, send=lambda s, b: sent.append(s))
        self.assertEqual(len([s for s in sent[n:] if "google:2027-02-07 failing" in s]), 0)  # once per streak
        w.run(FakeFetch([[], []]), NOW, send=lambda s, b: sent.append(s))
        self.assertTrue(any("google:2027-02-07 working again" in s for s in sent))

    def test_after_trip_window_does_nothing(self):
        fetch = FakeFetch([])
        self.assertEqual(w.run(fetch, dt.datetime(2027, 2, 8, 9, 0, tzinfo=w.IST)), 0)
        self.assertEqual(fetch.calls, [])


class Api(unittest.TestCase):
    def test_api_rows_and_hidden_city_filter(self):
        d = json.loads((FX / "api_2027-02-08.json").read_text())
        rows = w.offers_from_api(d)
        self.assertTrue(any(r["flights"] == ["6E5205", "6E6794"] and r["price"] == 21094 for r in rows))
        self.assertEqual(w.offers_from_api(d, "hidden-city"), [])  # no ticket here starts BLR->UDR then continues


if __name__ == "__main__":
    unittest.main()
