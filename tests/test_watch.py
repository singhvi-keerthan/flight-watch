"""Tests for watch.py. Fixtures are real pages captured 2026-12-06. Run: python3 -I -m unittest discover -s tests"""
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ["FW_DATA"] = tempfile.mkdtemp()
import watch as w  # noqa: E402

w.GOOGLE_SECOND_TRY_WAIT_S = 0  # no real wait in tests

FX = HERE / "fixtures"
NOW = dt.datetime(2026, 12, 6, 2, 0, tzinfo=w.IST)
FEB8 = ["google", "2027-02-08", "BLR", "UDR", 1]


def google_rows(date="2027-02-08"):
    labels = json.loads((FX / f"google_{date}.json").read_text())["labels"]
    return [w.parse_google_label(lab, date, "BLR", "UDR", "https://g") for lab in labels]


def offer(dep, dur, price=10000, stops=1, airline="IndiGo", kind="through", **kw):
    d = dt.datetime.fromisoformat(dep).replace(tzinfo=w.IST)
    o = {"source": "google", "kind": kind, "price": price, "airline": airline, "flights": None,
         "dep": d.isoformat(), "arr": (d + dt.timedelta(minutes=dur)).isoformat(), "dur": dur,
         "stops": stops, "via": ["Mumbai"] * stops, "lay": [], "origin": "BLR", "dest": "UDR",
         "link": "https://g", "refetch": ["google", dep[:10], "BLR", "UDR", 1]}
    o.update(kw)
    return o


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
    def test_cross_layout_confirmation_and_price_fill_reject_conflicting_fields(self):
        date, slot = "2027-02-08", "12 AM - 8 AM"
        compact, = w.parse_cleartrip("IndiGo\n6E-5205\n03:15\n5h 30m\n1 stop\n08:45\n₹8,000\n/Adult",
                                     date, slot=slot)
        detailed, = w.parse_cleartrip("IndiGo\n6E 5205, 6E 6794\n03:15\nBengaluru\n5h 30m\n1 stop at BOM\n"
                                      "08:45\nUdaipur\n₹8,100\n/adult", date, slot=slot)

        def check(a, b, matches):
            fetch = FakeFetch([])
            fetch.cleartrip = lambda date, slot: ([b], {})
            fresh = w.confirm(a, fetch, {}, NOW)
            self.assertEqual(fresh and fresh["price"], b["price"] if matches else None)
            missing = dict(a, price=None)
            self.assertEqual(w.fill_prices([missing], [b]), int(matches))
            self.assertEqual(missing["price"], b["price"] if matches else None)

        check(compact, detailed, True)
        check(detailed, compact, True)
        check(dict(compact, flights=["6E6794"]), detailed, False)  # only matches second leg
        check(dict(detailed, flights=["6E5205", "6E9999"]), detailed, False)
        check(dict(compact, via=["DEL"]), detailed, False)
        for field, value in (("airline", "Air India"), ("stops", 0), ("dest", "DEL"),
                             ("dep", detailed["arr"]), ("arr", detailed["dep"])):
            with self.subTest(field=field):
                check(dict(compact, **{field: value}), detailed, False)

    def test_layout_a_reads_every_card_including_dated_arrivals(self):
        rows = w.parse_cleartrip((FX / "cleartrip_A_2027-02-08.txt").read_text(), "2027-02-08")
        self.assertEqual(len(rows), 22)  # page says "22 of 55 flights"; one card shows "9 Feb"
        ai = [r for r in rows if r["flights"] == ["AI2758", "AI1771"]][0]
        self.assertEqual((ai["price"], ai["dur"], ai["arr"][:16], ai["via"]), (24508, 455, "2027-02-08T07:50", ["DEL"]))
        self.assertTrue(any(r["arr"][:10] == "2027-02-09" for r in rows))

    def test_layout_b_overnight_arrival(self):
        rows = w.parse_cleartrip((FX / "cleartrip_B_2027-02-07.txt").read_text(), "2027-02-07")
        r = [x for x in rows if x["flights"] == ["AI2802"]][0]
        self.assertEqual((r["dep"][:16], r["arr"][:16], r["price"]), ("2027-02-07T21:00", "2027-02-08T07:50", 20658))

    def test_layout_b_reads_all_cards_including_hyphenated_nonstop(self):
        rows = w.parse_cleartrip((FX / "cleartrip_B_2027-02-08_live.txt").read_text(), "2027-02-08")
        self.assertEqual(len(rows), 22)
        self.assertIn((["6E687"], "06:40", "08:55", 0, 22454),
                      [(r["flights"], r["dep"][11:16], r["arr"][11:16], r["stops"], r["price"]) for r in rows])

    def test_fill_prices_matches_google_unpriced_row(self):
        g = [r for r in google_rows() if r["price"] is None and r["dep"][11:16] == "00:15" and r["arr"][11:16] == "07:50"]
        ct = w.parse_cleartrip((FX / "cleartrip_A_2027-02-08.txt").read_text(), "2027-02-08", slot="12 AM - 8 AM")
        self.assertEqual(w.fill_prices(g, ct), 1)
        self.assertEqual((g[0]["price"], g[0]["source"], g[0]["flights"]), (24508, "cleartrip", ["AI2758", "AI1771"]))
        self.assertEqual(g[0]["refetch"], ["cleartrip", "2027-02-08", "12 AM - 8 AM"])

    def test_fill_prices_from_compact_card_without_connection_airport(self):
        g = offer("2027-02-07T21:00", 650, None, airline="Air India", via=["New Delhi"])
        ct = w.parse_cleartrip((FX / "cleartrip_B_2027-02-07.txt").read_text(), "2027-02-07")
        self.assertEqual(w.fill_prices([g], ct), 1)
        self.assertEqual((g["price"], g["flights"]), (20658, ["AI2802"]))
        other = offer("2027-02-07T21:00", 650, None, airline="IndiGo", via=["New Delhi"])
        self.assertEqual(w.fill_prices([other], ct), 0)

    def test_fill_prices_bridges_air_india_express_naming(self):
        g = [r for r in google_rows() if r["price"] is None and r["dep"][11:16] == "05:30" and r["arr"][11:16] == "12:00"]
        self.assertTrue(g and g[0]["airline"].startswith("Air India Express"))
        ct = w.parse_cleartrip((FX / "cleartrip_A_2027-02-08.txt").read_text(), "2027-02-08")
        self.assertEqual(w.fill_prices(g, ct), 1)
        self.assertEqual(g[0]["flights"], ["AI9547", "AI1737"])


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

    def test_dedupe_keeps_lowest_real_price_and_separates_stops(self):
        a, b, c = offer("2027-02-08T01:00", 465, 21500), offer("2027-02-08T01:00", 465, 21094), offer("2027-02-08T01:00", 465, None)
        self.assertEqual([o["price"] for o in w.dedupe([c, a, b])], [21094])
        two = offer("2027-02-08T01:00", 465, 9000, stops=2)
        self.assertEqual(len(w.dedupe([two, b])), 2)


class SelfTransfer(unittest.TestCase):
    def leg(self, o, d, dep, dur, price):
        x = offer(dep, dur, price, stops=0)
        x.update(origin=o, dest=d, refetch=["google", dep[:10], o, d, None])
        return x

    def test_pairs_need_3h_gap_and_10h_total(self):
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
        T = w.THRESHOLD
        self.assertFalse(w.should_alert(st, T + 1))
        self.assertTrue(w.should_alert(st, T))
        st.update(armed=False, last=T)
        self.assertFalse(w.should_alert(st, T))       # same price, already told
        self.assertTrue(w.should_alert(st, 16500))    # new low
        st.update(last=16500)
        self.assertFalse(w.should_alert(st, None, coverage_ok=False))  # outage: no re-arm
        self.assertFalse(st["armed"])
        self.assertFalse(w.should_alert(st, T + 1000))  # went back above on a full read -> re-armed
        self.assertTrue(st["armed"])
        self.assertTrue(w.should_alert(st, 16500))    # reached again


class FakeFetch:
    """google() returns scripted rows per call (main route filtered to the asked date); logs calls."""
    def __init__(self, rows_by_call, log=None):
        self.rows_by_call, self.fc = list(rows_by_call), None
        self.calls = log if log is not None else []

    def google(self, date, origin, dest, max_stops=None):
        self.calls.append(("google", date, origin, dest))
        rows = self.rows_by_call.pop(0) if self.rows_by_call else []
        if (origin, dest) == ("BLR", "UDR"):
            rows = [r for r in rows if r["dep"][:10] == date or r.get("_any_date")]
        return rows, {"rows": len(rows)}

    def api(self, *a, **k):
        self.calls.append(("api",) + a)
        raise RuntimeError("api not scripted")

    def cleartrip(self, *a, **k):
        return [], {}

    def card_offer_active(self, code):
        return True


class RunFlow(unittest.TestCase):
    def setUp(self):
        w.DATA = Path(tempfile.mkdtemp())
        self.skip_sweeps()

    def skip_sweeps(self, extra=None):
        sweeps = {"self-transfer": {"ok_at": NOW.isoformat()}}
        for code in w.CARD_OFFERS:
            sweeps[f"card-offer:{code}"] = {"ok_at": NOW.isoformat()}
        for d in w.DATES:
            for f in w.HIDDEN_CITY_DESTS:
                sweeps[f"hidden-city:{f}:{d}"] = {"ok_at": NOW.isoformat()}
        (w.DATA / "state.json").write_text(json.dumps({"sweeps": sweeps, **(extra or {})}))

    def state(self):
        return json.loads((w.DATA / "state.json").read_text())

    def test_confirm_checks_every_candidate_with_one_fetch(self):
        c = [offer(f"2027-02-08T0{i}:00", 300, 14000 + i * 500) for i in range(1, 5)]
        gone = [dict(x, price=21000) for x in c[:3]]
        fetch = FakeFetch([[], c, gone + [c[3]]])
        sent = []
        self.assertEqual(w.run(fetch, NOW, send=lambda s, b: sent.append(s)), 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("₹16,000", sent[0])                               # the 4th candidate
        self.assertEqual(len([x for x in fetch.calls if x[1] == "2027-02-08"]), 2)  # search + ONE re-check

    def test_new_low_judged_on_confirmed_price(self):
        self.skip_sweeps({"alerts": {"through": {"armed": False, "last": 16000}}})
        o = offer("2027-02-08T01:00", 465, 15000)
        fetch = FakeFetch([[], [o], [dict(o, price=16500)]])
        sent = []
        w.run(fetch, NOW, send=lambda s, b: sent.append(s))
        self.assertEqual(sent, [])
        self.assertEqual(self.state()["alerts"]["through"]["last"], 16000)

    def test_outage_does_not_rearm(self):
        self.skip_sweeps({"alerts": {"through": {"armed": False, "last": 16000}}})

        class Broken(FakeFetch):
            def google(self, *a, **k):
                raise w.GoogleOops("Google: 'Oops, something went wrong'")
        self.assertEqual(w.run(Broken([]), NOW, send=lambda s, b: None), 1)
        self.assertFalse(self.state()["alerts"]["through"]["armed"])

    def test_two_stop_replacement_does_not_confirm(self):
        o = offer("2027-02-08T01:00", 465, 15000)
        fetch = FakeFetch([[], [o], [dict(o, stops=2, via=["Mumbai", "Pune"])]])
        sent = []
        w.run(fetch, NOW, send=lambda s, b: sent.append(s))
        self.assertEqual(sent, [])

    def test_failed_email_does_not_mark_alerted(self):
        o = offer("2027-02-08T01:00", 465, 15000)

        def boom(s, b):
            raise OSError("smtp down")
        self.assertEqual(w.run(FakeFetch([[], [o], [o]]), NOW, send=boom), 1)
        self.assertTrue(self.state()["alerts"]["through"]["armed"])

    def test_through_alert_goes_out_before_sweeps(self):
        (w.DATA / "state.json").write_text("{}")  # every sweep due
        o = offer("2027-02-08T01:00", 465, 15000)
        log = []
        fetch = FakeFetch([[], [o], [o]], log)
        w.run(fetch, NOW, send=lambda s, b: log.append(("SEND", s)))
        sends = [i for i, x in enumerate(log) if x[0] == "SEND"]
        legs = [i for i, x in enumerate(log) if x[0] == "google" and (x[2], x[3]) != ("BLR", "UDR")]
        self.assertTrue(sends and legs and sends[0] < legs[0])
        self.assertFalse(self.state()["alerts"]["through"]["armed"])

    def test_no_alert_above_threshold_and_history_written(self):
        sent = []
        w.run(FakeFetch([[], [offer("2027-02-08T01:00", 465, 21094)]]), NOW, send=lambda s, b: sent.append(s))
        self.assertEqual(sent, [])
        rec = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["best"]["through"]["price"], 21094)

    def test_health_alert_on_third_failure_then_recovery(self):
        class Broken(FakeFetch):
            def google(self, *a, **k):
                raise w.GoogleOops("Google: 'Oops, something went wrong'")
        sent = []
        for _ in range(3):
            w.run(Broken([]), NOW, send=lambda s, b: sent.append(s))
        self.assertTrue(any("google:2027-02-07 failing (3 runs in a row)" in s for s in sent))
        n = len(sent)
        w.run(Broken([]), NOW, send=lambda s, b: sent.append(s))
        self.assertEqual(len([s for s in sent[n:] if "google:2027-02-07 failing" in s]), 0)  # once per streak
        w.run(FakeFetch([[], []]), NOW, send=lambda s, b: sent.append(s))
        self.assertTrue(any("google:2027-02-07 working again" in s for s in sent))

    class OopsOnce(FakeFetch):
        """Main BLR-UDR read for Feb 8 shows Google's "Oops" on the first call only; logs every call."""
        def google(self, date, origin, dest, max_stops=None):
            if (date, origin, dest) == ("2027-02-08", "BLR", "UDR") and not any(
                    c[:2] == ("google", date) for c in self.calls):
                self.calls.append(("google", date, origin, dest))
                raise w.GoogleOops("Google: 'Oops, something went wrong'")
            return super().google(date, origin, dest, max_stops)

    def main_reads(self, fetch):
        return [c[1] if c[0] == "google" else ("api", c[1]) for c in fetch.calls
                if (c[0] == "google" and c[2:] == ("BLR", "UDR")) or c[0] == "api"]

    def test_google_oops_gets_a_second_pass_after_the_fallback(self):
        # 2026-12-06: Google's "Oops" came in windows; 3 quick attempts all failed while a try ~45 s later worked
        fetch = self.OopsOnce([[], [offer("2027-02-08T01:00", 465, 21094)]])
        self.assertEqual(w.run(fetch, NOW, send=lambda s, b: None), 0)  # fallback's failure no longer an error
        self.assertEqual(self.main_reads(fetch)[:4], ["2027-02-07", "2027-02-08", ("api", "2027-02-08"), "2027-02-08"])
        st = self.state()
        self.assertEqual(st["health"]["google:2027-02-08"]["fails"], 0)
        self.assertEqual(st["health"]["coverage"]["fails"], 0)
        rec = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["best"]["through"]["price"], 21094)

    def test_google_oops_twice_counts_as_one_failure(self):
        class Broken(FakeFetch):
            def google(self, date, origin, dest, max_stops=None):
                self.calls.append(("google", date, origin, dest))
                raise w.GoogleOops("Google: 'Oops, something went wrong'")
        fetch = Broken([])
        w.run(fetch, NOW, send=lambda s, b: None)
        self.assertEqual(self.main_reads(fetch)[:6], ["2027-02-07", ("api", "2027-02-07"), "2027-02-08",
                                                      ("api", "2027-02-08"), "2027-02-07", "2027-02-08"])
        h = self.state()["health"]
        self.assertEqual(h["google:2027-02-08"]["fails"], 1)
        self.assertIn("again", h["google:2027-02-08"]["last_error"])
        self.assertEqual(h["coverage"]["fails"], 1)  # still "no fares at all" for both dates

    def test_no_second_pass_in_a_sweep_run(self):
        st = self.state()
        del st["sweeps"]["self-transfer"]  # self-transfer sweep due this run
        (w.DATA / "state.json").write_text(json.dumps(st))
        fetch = self.OopsOnce([])
        w.run(fetch, NOW, send=lambda s, b: None)
        self.assertEqual([c for c in self.main_reads(fetch) if c == "2027-02-08"], ["2027-02-08"])
        self.assertTrue(self.state()["health"]["google:2027-02-08"]["fails"])

    def test_no_second_pass_late_in_the_run(self):
        old = w.GOOGLE_SECOND_TRY_BY_S
        w.GOOGLE_SECOND_TRY_BY_S = 0
        try:
            fetch = self.OopsOnce([])
            w.run(fetch, NOW, send=lambda s, b: None)
        finally:
            w.GOOGLE_SECOND_TRY_BY_S = old
        self.assertEqual([c for c in self.main_reads(fetch) if c == "2027-02-08"], ["2027-02-08"])

    def test_no_second_pass_for_other_failures(self):
        class Timeout(FakeFetch):
            def google(self, date, origin, dest, max_stops=None):
                self.calls.append(("google", date, origin, dest))
                raise RuntimeError("Firecrawl: timeout")
        fetch = Timeout([])
        w.run(fetch, NOW, send=lambda s, b: None)
        self.assertEqual([c for c in self.main_reads(fetch) if not isinstance(c, tuple)][:2],
                         ["2027-02-07", "2027-02-08"])
        self.assertEqual(len([c for c in self.main_reads(fetch) if c == "2027-02-08"]), 1)

    def test_plain_runtime_error_with_oops_gets_no_second_pass(self):
        fetch = FakeFetch([])
        with patch.object(fetch, "google", side_effect=RuntimeError("Google: 'Oops, something went wrong'")) as google:
            w.run(fetch, NOW, send=lambda s, b: None)
        self.assertEqual([call.args[0] for call in google.call_args_list], list(w.DATES))
        self.assertEqual(self.main_reads(fetch), [("api", date) for date in w.DATES])

    def test_partial_second_pass_still_counts_against_health(self):
        class OopsThenPartial(self.OopsOnce):
            def google(self, date, origin, dest, max_stops=None):
                rows, meta = super().google(date, origin, dest, max_stops)
                if (date, origin, dest) == ("2027-02-08", "BLR", "UDR"):
                    return [offer("2027-02-08T01:00", 465, 21094)], {"rows": 1, "partial": "1 of 96 rows read"}
                return rows, meta
        fetch = OopsThenPartial([])
        w.run(fetch, NOW, send=lambda s, b: None)
        h = self.state()["health"]["google:2027-02-08"]
        self.assertEqual(h["fails"], 1)
        self.assertIn("second try", h["last_error"])
        rec = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["best"]["through"]["price"], 21094)  # the rows it did read are kept

    def test_partial_google_read_counts_against_health(self):
        class Partial(FakeFetch):
            def google(self, date, origin, dest, max_stops=None):
                return [], {"rows": 6, "partial": "6 of 96 rows read"}
        w.run(Partial([]), NOW, send=lambda s, b: None)
        st = self.state()
        self.assertEqual(st["health"]["google:2027-02-08"]["fails"], 1)

    def test_failed_hidden_city_query_retries_alone_after_backoff(self):
        st = json.loads((w.DATA / "state.json").read_text())
        st["sweeps"]["hidden-city:DEL:2027-02-07"] = {"ok_at": "2026-11-01T00:00+05:30"}  # only this one due
        (w.DATA / "state.json").write_text(json.dumps(st))
        log = []
        w.run(FakeFetch([[], []], log), NOW, send=lambda s, b: None)
        self.assertEqual([x for x in log if x[0] == "api"], [("api", "2027-02-07", "BLR", "DEL")])
        log.clear()
        w.run(FakeFetch([[], []], log), NOW + dt.timedelta(hours=2), send=lambda s, b: None)
        self.assertEqual([x for x in log if x[0] == "api"], [])  # backing off, not re-run every 2h
        w.run(FakeFetch([[], []], log), NOW + dt.timedelta(hours=5), send=lambda s, b: None)
        self.assertEqual(len([x for x in log if x[0] == "api"]), 1)

    def test_after_trip_window_does_nothing(self):
        fetch = FakeFetch([])
        self.assertEqual(w.run(fetch, dt.datetime(2027, 2, 8, 9, 0, tzinfo=w.IST)), 0)
        self.assertEqual(fetch.calls, [])


class RouteFetch(FakeFetch):
    """google() answers by (date, origin, dest); api() returns an empty provider page."""
    def __init__(self, routes, log=None, partial=()):
        super().__init__([], log)
        self.routes, self.partial = routes, set(partial)

    def google(self, date, origin, dest, max_stops=None):
        self.calls.append(("google", date, origin, dest))
        meta = {"partial": "6 of 96 rows read"} if (date, origin, dest) in self.partial else {}
        return list(self.routes.get((date, origin, dest), [])), meta

    def api(self, date, origin, dest, **opts):
        self.calls.append(("api", date, origin, dest))
        return {"flights": [], "price_scope": "one_way_total", "query": {"currency": "INR"}}


class RoundTwo(RunFlow):
    def leg(self, o, d, dep, dur, price):
        x = offer(dep, dur, price, stops=0)
        x.update(origin=o, dest=d, via=[], refetch=["google", dep[:10], o, d, None])
        return x

    def test_self_transfer_whose_second_leg_leaves_after_8am_still_alerts(self):
        st = self.state()
        del st["sweeps"]["self-transfer"]
        (w.DATA / "state.json").write_text(json.dumps(st))
        a = self.leg("BLR", "BOM", "2027-02-08T03:15", 110, 9000)
        b = self.leg("BOM", "UDR", "2027-02-08T08:05", 90, 7000)
        fetch = RouteFetch({("2027-02-08", "BLR", "BOM"): [a], ("2027-02-08", "BOM", "UDR"): [b]})
        sent = []
        w.run(fetch, NOW, send=lambda s, b_: sent.append(s))
        self.assertEqual(len(sent), 1)
        self.assertIn("₹16,000", sent[0])
        self.assertIn("2 separate tickets", sent[0])

    def test_vanished_cleartrip_quote_does_not_hide_google_quote(self):
        g = offer("2027-02-08T01:00", 465, 16000)
        ct = offer("2027-02-08T01:00", 465, 15000, source="cleartrip", refetch=["cleartrip", "2027-02-08", "12 AM - 8 AM"])
        through = w.dedupe([g, ct], by_source=True)
        self.assertEqual(sorted(o["price"] for o in through), [15000, 16000])

    def test_rearm_requires_the_last_cleartrip_date_and_slot(self):
        google = offer("2027-02-08T01:00", 300, None)
        ct = dict(google, source="cleartrip", price=16000, flights=["6E1", "6E2"],
                  refetch=["cleartrip", "2027-02-08", w.slot_of(google)])
        other_slot = offer("2027-02-08T08:00", 120, None)
        sent = []

        def read(rows, price):
            fetch = FakeFetch([[], rows])
            fetch.cleartrip = lambda date, slot: ([dict(ct, price=price)] if slot == ct["refetch"][2] else [], {})
            self.assertEqual(w.run(fetch, NOW, send=lambda s, b: sent.append(s)), 0)
            return self.state()["alerts"]["through"]

        first_alert = read([google.copy()], 16000)
        self.assertFalse(read([other_slot], 16000)["armed"])
        self.assertEqual(first_alert["sources"], [ct["refetch"]])
        self.assertFalse(read([google.copy()], 16000)["armed"])
        self.assertEqual(len(sent), 1)
        self.assertFalse(read([google.copy()], 18000)["armed"])  # ₹16,740 after the instant discount
        self.assertTrue(read([google.copy()], 20000)["armed"])  # ₹18,600 after the discount: above ₹18,000
        read([google.copy()], 16000)
        self.assertEqual(len(sent), 2)

    def test_first_page_for_any_self_transfer_leg_blocks_rearming(self):
        a = self.leg("BLR", "BOM", "2027-02-08T03:15", 110, 9000)
        b = self.leg("BOM", "UDR", "2027-02-08T08:05", 90, 7000)
        routes = {tuple(x["refetch"][1:4]): [x] for x in (a, b)}
        w.save_state({"sweeps": {k: v for k, v in self.state()["sweeps"].items() if k != "self-transfer"}})
        sent = []
        send = lambda s, body: sent.append(s)
        w.run(RouteFetch(routes), NOW, send)
        first_alert = self.state()["alerts"]["self-transfer"]

        class Fallback(RouteFetch):
            def google(self, date, origin, dest, max_stops=None):
                if (date, origin, dest) == ("2027-02-07", "DEL", "UDR"):
                    raise RuntimeError("leg unavailable")
                return super().google(date, origin, dest, max_stops)

        fetch = Fallback({})
        self.assertEqual(w.run(fetch, NOW + dt.timedelta(hours=12), send), 0)
        self.assertIn(("api", "2027-02-07", "DEL", "UDR"), fetch.calls)
        self.assertFalse(self.state()["alerts"]["self-transfer"]["armed"])
        self.assertEqual(first_alert["sources"], [a["refetch"], b["refetch"]])
        w.run(RouteFetch(routes), NOW + dt.timedelta(hours=24), send)
        self.assertEqual(len(sent), 1)
        w.run(RouteFetch({}), NOW + dt.timedelta(hours=36), send)
        self.assertTrue(self.state()["alerts"]["self-transfer"]["armed"])

    def test_failed_recheck_fetch_is_not_repeated_per_candidate(self):
        class Flaky(FakeFetch):
            n = 0

            def google(self, date, origin, dest, max_stops=None):
                Flaky.n += 1
                if Flaky.n <= 2:
                    rows = [offer(f"2027-02-08T0{i}:00", 300, 14000 + i) for i in range(1, 7)]
                    return [r for r in rows if r["dep"][:10] == date], {}
                raise RuntimeError("Google: 'Oops, something went wrong'")
        sent = []
        w.run(Flaky([]), NOW, send=lambda s, b: sent.append(s))
        self.assertEqual(Flaky.n, 3)  # 2 searches + ONE failed re-check, not six
        self.assertTrue(self.state()["alerts"]["through"]["armed"])  # still owed

    def test_missing_from_partial_recheck_is_unknown_not_gone(self):
        o = offer("2027-02-08T01:00", 465, 15000)
        cache = {}
        fetch = RouteFetch({}, partial=[("2027-02-08", "BLR", "UDR")])
        with self.assertRaises(RuntimeError):
            w.confirm(o, fetch, cache, NOW)

    def test_recheck_success_clears_failure_streak(self):
        self.skip_sweeps({"health": {"confirm:through": {"fails": 2, "alerted": False}}})
        o = offer("2027-02-08T01:00", 465, 15000)
        w.run(FakeFetch([[], [o], [o]]), NOW, send=lambda s, b: None)
        self.assertEqual(self.state()["health"]["confirm:through"]["fails"], 0)

    def test_hidden_city_rearms_from_all_six_latest_results(self):
        st = self.state()
        st["alerts"] = {"hidden-city": {"armed": False, "last": 15000}}
        st["hc_obs"] = {f"hidden-city:{f}:{d}": {"best": None, "at": NOW.isoformat()}
                        for d in w.DATES for f in w.HIDDEN_CITY_DESTS if (f, d) != ("DEL", "2027-02-07")}
        st["sweeps"]["hidden-city:DEL:2027-02-07"] = {"ok_at": "2026-11-01T00:00+05:30"}
        (w.DATA / "state.json").write_text(json.dumps(st))
        w.run(RouteFetch({}), NOW, send=lambda s, b: None)
        self.assertTrue(self.state()["alerts"]["hidden-city"]["armed"])

    def test_crash_still_saves_state_and_fails_the_run(self):
        class Bad(FakeFetch):
            def google(self, *a, **k):
                return [{"dep": "2027-02-08T01:00:00+05:30"}], {}  # missing fields -> KeyError in rules
        self.assertEqual(w.run(Bad([]), NOW, send=lambda s, b: None), 1)
        rec = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])
        self.assertIn("coverage", self.state()["health"])
        self.assertIn("status", rec)

    def test_contradictory_plus_day_card_rejected(self):
        text = "IndiGo\n6E 687\n06:40\nBengaluru\n2h 15m\nNon stop\n08:55\n+1 day\nUdaipur\n₹11,227\n/adult"
        self.assertEqual(w.parse_cleartrip(text, "2027-02-08"), [])
        self.assertEqual(len(w.parse_cleartrip(text.replace("+1 day\n", ""), "2027-02-08")), 1)


class FakeFC:
    """Stands in for Firecrawl: each call returns the next scripted Google page {results, labels}."""
    def __init__(self, pages):
        self.pages, self.credits, self.deadline = list(pages), 0, None

    def call(self, body, timeout=0):
        if "cleartrip.com" in body.get("url", ""):
            raise RuntimeError("Cleartrip not scripted")  # leave the Google response queue intact
        p = self.pages.pop(0)
        if isinstance(p, Exception):
            raise p
        g = {"results": str(p["results"]), "none": False, "oops": p.get("oops", False), "labels": p["labels"]}
        return {"actions": {"javascriptReturns": [{"value": "clicked"}, {"value": json.dumps(g)}]}}


class RoundThree(RunFlow):
    def setUp(self):
        super().setUp()
        self.labels = json.loads((FX / "google_2027-02-08.json").read_text())["labels"]
        self.enterContext(patch.object(w.time, "sleep", lambda s: None))  # no real waits between scripted attempts

    def test_only_three_oops_pages_raise_google_oops(self):
        oops = {"oops": True, "results": 0, "labels": []}
        timeout = RuntimeError("Firecrawl: timeout")
        for pages, error in (([oops, oops, oops], w.GoogleOops), ([timeout, timeout, oops], RuntimeError),
                             ([oops, timeout, oops], RuntimeError)):
            with self.subTest(pages=pages):
                with self.assertRaises(RuntimeError) as caught:
                    w.Live(FakeFC(pages)).google(*FEB8[1:])
                self.assertIs(type(caught.exception), error)
                self.assertEqual(str(caught.exception), "Google: 'Oops, something went wrong'")

    def test_slow_oops_retry_preserves_through_alert(self):
        feb7, feb8 = w.DATES
        fare = self.labels[1].replace("21094", "16000")
        ct_page = (FX / "cleartrip_A_2027-02-08.txt").read_text()
        for due in [list(w.CARD_OFFERS), ["HDFCREGALIACT"], []]:
            with self.subTest(due=due):
                self.skip_sweeps()
                state = self.state()
                for code in due:
                    del state["sweeps"][f"card-offer:{code}"]
                w.save_state(state)
                elapsed = bad_date_calls = 0

                def advance(seconds):
                    nonlocal elapsed
                    elapsed += seconds

                def wire(req, timeout):
                    nonlocal bad_date_calls
                    body = json.loads(req.data)
                    url = body.get("url")
                    if "alexandria" in body:
                        advance(8)
                        data = {"alexandria": [{"data": {"price_scope": "one_way_total", "query": {"currency": "INR"},
                                                         "flights": []}}]}
                    elif url in (w.google_url(feb7, "BLR", "UDR", 1), w.google_url(feb8, "BLR", "UDR", 1)):
                        oops = url == w.google_url(feb7, "BLR", "UDR", 1)
                        if oops:
                            bad_date_calls += 1
                            if bad_date_calls > 3:
                                advance(timeout)
                                raise TimeoutError("read timed out")
                        advance(23 if oops else 22)
                        page = {"oops": oops, "none": oops, "results": None if oops else "1", "labels": [] if oops else [fare]}
                        data = {"actions": {"javascriptReturns": [{"value": "clicked"}, {"value": json.dumps(page)}]}}
                    elif "all-offers" in url:
                        advance(2)
                        data = {"markdown": "7% CTFKAXIS HDFCREGALIACT"}
                    elif url == w.cleartrip_url(feb8):
                        advance(18)
                        data = {"actions": {"javascriptReturns": [{"value": "ok"}, {"value": ct_page}]}}
                    else:
                        raise AssertionError(f"Unexpected URL {url}")
                    return io.BytesIO(json.dumps({"success": True, "data": data}).encode())

                send = Mock()
                with patch.object(w.time, "monotonic", lambda: elapsed), patch.object(w.time, "sleep", advance), \
                     patch.object(w, "GOOGLE_SECOND_TRY_WAIT_S", 60), patch.object(w.urllib.request, "urlopen", wire):
                    self.assertEqual(w.run(w.Live(w.Firecrawl("test")), NOW, send), 0)
                send.assert_called_once()
                self.assertIn("₹16,000", send.call_args.args[0])
                status = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])["status"]
                self.assertEqual(status["confirm:through"], "ok")
                self.assertEqual(status[f"cleartrip:{feb8}:12 AM - 8 AM"], "ok, priced 0")
                for code in due:
                    self.assertEqual(status[f"card-offer:{code}"], "ok, active")
                if due:
                    self.assertEqual(bad_date_calls, 3)
                else:
                    self.assertGreater(bad_date_calls, 3)
                self.assertLess(elapsed, w.RUN_BUDGET_S)

    def test_unparsed_row_makes_the_read_partial(self):
        bad = "From 999 Indian rupees. A label format nobody has seen. Select flight"
        rows, meta = w.Live(FakeFC([{"results": 5, "labels": self.labels[:4] + [bad]}] * 3)).google("2027-02-08", "BLR", "UDR", 1)
        self.assertEqual(len(rows), 4)
        self.assertIn("partial", meta)

    def test_rows_merge_across_retries(self):
        L = self.labels[:6]
        pages = [{"results": 6, "labels": L[0:2]}, {"results": 6, "labels": L[2:4]}, {"results": 6, "labels": L[4:6]}]
        rows, meta = w.Live(FakeFC(pages)).google("2027-02-08", "BLR", "UDR", 1)
        self.assertEqual((len(rows), meta.get("partial")), (6, None))

    def test_repriced_itinerary_counts_once_and_replaces_earlier_quote(self):
        label = self.labels[1]
        pages = [{"results": 2, "labels": [label.replace("21094", p)]} for p in ("15000", "19000", "18000")]
        rows, meta = w.Live(FakeFC(pages)).google(*FEB8[1:])
        self.assertEqual([r["price"] for r in rows], [18000])
        self.assertIn("partial", meta)

    def test_confirmation_uses_latest_complete_google_page(self):
        cheap = self.labels[1].replace("21094", "15000")
        expensive = self.labels[1].replace("21094", "19000")
        other = self.labels[0]
        for latest in ([expensive, other], [other]):
            with self.subTest(latest_count=len(latest)):
                self.skip_sweeps()
                pages = [{"results": 1, "labels": [other]}, {"results": 1, "labels": [cheap]},
                         {"results": 2, "labels": [cheap]}, {"results": len(latest), "labels": latest}]
                sent = []
                self.assertEqual(w.run(w.Live(FakeFC(pages)), NOW, send=lambda s, b: sent.append(s)), 0)
                self.assertEqual(sent, [])

    def test_low_parse_rate_fare_alerts_even_when_supplement_fails(self):
        cheap = self.labels[1].replace("21094", "15000")
        partial = {"results": 2, "labels": [cheap, "unreadable label"]}
        pages = [{"results": 1, "labels": [self.labels[0]]}] + [partial] * 3
        pages += [RuntimeError("provider down"), {"results": 1, "labels": [cheap]}]
        sent = []
        self.assertEqual(w.run(w.Live(FakeFC(pages)), NOW, send=lambda s, b: sent.append(s)), 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("₹15,000", sent[0])
        self.assertEqual(self.state()["health"]["google:2027-02-08"]["fails"], 1)

    def test_partial_google_supplement_retains_both_sources_for_confirmation(self):
        page = json.loads((FX / "api_2027-02-08.json").read_text())
        flight = next(f for f in page["flights"] if f["segments"][0]["flight_number"] == "5205")
        page["flights"] = [dict(flight, price={"amount": 16000})]
        row = w.parse_google_label(self.labels[1].replace("21094", "15000"), *FEB8[1:4], "https://g")

        class Supplement(FakeFetch):
            def google(self, *args):
                rows, meta = super().google(*args)
                return rows, {"partial": "missing labels"} if rows else meta

            def api(self, date, origin, dest, **opts):
                self.calls.append(("api", date, origin, dest))
                return page

        fetch = Supplement([[], [row], [dict(row, price=19000)]])
        sent = []
        self.assertEqual(w.run(fetch, NOW, send=lambda s, b: sent.append(s)), 0)
        self.assertEqual(len(sent), 1)
        self.assertIn("₹16,000", sent[0])
        self.assertEqual([c[1] for c in fetch.calls if c[0] == "api"], [FEB8[1], FEB8[1]])
        self.assertEqual(self.state()["alerts"]["through"]["sources"][0][0], "api")
        w.run(RouteFetch({}, partial=[tuple(FEB8[1:4])]), NOW, send=lambda s, b: sent.append(s))
        self.assertFalse(self.state()["alerts"]["through"]["armed"])

    def test_complete_google_read_rearms_fallback_fare(self):
        route = tuple(FEB8[1:4])
        page = json.loads((FX / "api_2027-02-08.json").read_text())
        flight = next(f for f in page["flights"] if f["segments"][0]["flight_number"] == "5205")
        page["flights"] = [dict(flight, price={"amount": 16000})]
        fallback = RouteFetch({}, partial=[route])
        fallback.api = lambda *args, **opts: page
        sent = []
        send = lambda subject, body: sent.append(subject)
        self.assertEqual(w.run(fallback, NOW, send), 0)
        self.assertEqual(self.state()["alerts"]["through"]["sources"], [["api", *route, {"max_stops": 1}, "through"]])
        row = w.parse_google_label(self.labels[1], *route, "https://g")
        self.assertEqual(w.run(RouteFetch({route: [dict(row, price=20000)]}), NOW, send), 0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(w.run(RouteFetch({route: [dict(row, price=16000)]}), NOW, send), 0)
        self.assertEqual(len(sent), 2)
        self.assertTrue(all("₹16,000" in subject for subject in sent))

    def test_timeout_keeps_rows_from_earlier_attempt(self):
        pages = [{"results": 6, "labels": self.labels[:2]}, RuntimeError("Firecrawl: timeout"), RuntimeError("Firecrawl: timeout")]
        rows, meta = w.Live(FakeFC(pages)).google("2027-02-08", "BLR", "UDR", 1)
        self.assertEqual(len(rows), 2)
        self.assertIn("partial", meta)

    def test_cheapest_confirmed_fare_is_sent_and_vanished_ones_not_listed(self):
        a, b, c = (offer("2027-02-08T01:00", 465, 15000), offer("2027-02-08T03:15", 330, 15200),
                   offer("2027-02-08T06:40", 135, 15400, stops=0))
        recheck = [dict(a, price=16900), dict(b, price=15500)]  # c vanished
        sent = []
        w.run(FakeFetch([[], [a, b, c], recheck]), NOW, send=lambda s, body: sent.append((s, body)))
        self.assertEqual(len(sent), 1)
        self.assertIn("₹15,500", sent[0][0])
        self.assertIn("₹16,900", sent[0][1])        # still-real alternative listed
        self.assertNotIn("₹15,400", sent[0][1])     # vanished one is not

    def test_api_first_page_omission_is_unknown(self):
        o = offer("2027-02-08T01:00", 465, 15000, source="api",
                  refetch=["api", "2027-02-08", "BLR", "UDR", {"max_stops": 1}, "through"])
        with self.assertRaises(RuntimeError):
            w.confirm(o, RouteFetch({}), {}, NOW)

    def test_hidden_city_failure_drops_stale_result_and_health_is_per_query(self):
        st = self.state()
        st["hc_obs"] = {"hidden-city:DEL:2027-02-07": {"best": None, "at": NOW.isoformat()}}
        st["sweeps"]["hidden-city:DEL:2027-02-07"] = {"ok_at": "2026-11-01T00:00+05:30"}
        (w.DATA / "state.json").write_text(json.dumps(st))

        class ApiDown(RouteFetch):
            def api(self, *a, **k):
                raise RuntimeError("provider error")
        w.run(ApiDown({}), NOW, send=lambda s, b: None)
        st = self.state()
        self.assertNotIn("hidden-city:DEL:2027-02-07", st["hc_obs"])
        self.assertEqual(st["health"]["hidden-city:DEL:2027-02-07"]["fails"], 1)
        self.assertNotIn("hidden-city", st["health"])

    def test_hidden_city_pre_failure_observation_in_backoff_cannot_rearm(self):
        st = self.state()
        prev = (NOW - dt.timedelta(hours=1)).isoformat()
        st["alerts"] = {"hidden-city": {"armed": False, "last": 16000}}
        st["hc_obs"] = {q: {"at": prev, "best": None} for q in st["sweeps"] if q.startswith("hidden-city:")}
        q = "hidden-city:DEL:2027-02-07"
        st["sweeps"][q] = {"ok_at": prev, "fail_at": NOW.isoformat()}
        del st["sweeps"]["hidden-city:BOM:2027-02-07"]
        w.save_state(st)
        fetch = RouteFetch({})
        w.run(fetch, NOW, send=lambda s, b: None)
        self.assertIn(("api", "2027-02-07", "BLR", "BOM"), fetch.calls)
        self.assertNotIn(("api", "2027-02-07", "BLR", "DEL"), fetch.calls)
        self.assertFalse(self.state()["alerts"]["hidden-city"]["armed"])
        w.run(fetch, NOW + dt.timedelta(hours=4), send=lambda s, b: None)
        self.assertTrue(self.state()["alerts"]["hidden-city"]["armed"])


class CardOffers(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(w, "DATA", Path(directory.name)))

    def test_discount_applies_once_to_booking_and_only_to_cleartrip_through_fares(self):
        raw = offer("2027-02-08T01:00", 300, 18008, source="cleartrip")
        codes = list(w.CARD_OFFERS)
        for price, discount in [(18008, 1261), (24000, 1500)]:
            priced = w.card_price(dict(raw, price=price), codes)
            self.assertEqual((priced["list_price"], priced["discount"], priced["price"], priced["card_code"]),
                             (price, discount, price - discount, "CTFKAXIS"))
        for source, kind in [("google", "through"), ("api", "through"), ("cleartrip", "self-transfer"),
                             ("cleartrip", "hidden-city")]:
            row = dict(raw, source=source, kind=kind)
            self.assertEqual(w.card_price(row, codes), row)
        self.assertIsNone(w.card_price(dict(raw, price=None), codes)["price"])
        self.assertEqual(w.card_price(raw, ["HDFCREGALIACT"]), dict(raw, list_price=18008))
        with patch.dict(w.CARD_OFFERS["HDFCREGALIACT"], eligible=True, pct=8):
            priced = w.card_price(raw, codes)
            self.assertEqual((priced["card_code"], priced["discount"]), ("HDFCREGALIACT", 1441))

    def test_priced_indigo_slot_loads_once_then_rechecks_and_ranks_effective_prices(self):
        date = w.DATES[1]
        g = offer(date + "T03:15", 330, 16980)
        ct = dict(g, source="cleartrip", refetch=["cleartrip", date, w.slot_of(g)])
        fetch = RouteFetch({(date, "BLR", "UDR"): [g, offer(date + "T05:00", 200, 19500),
                                                   offer(date + "T09:00", 120, 9000)]})
        sent = []

        def check(search, confirmed):
            fetch.cleartrip = Mock(side_effect=[([dict(ct, price=p)], {}) for p in (search, confirmed)])
            self.assertEqual(w.run(fetch, NOW, send=lambda s, b: sent.append((s, b))), 0)
            self.assertEqual([c.args for c in fetch.cleartrip.call_args_list], [(date, w.slot_of(g))] * 2)
            return w.load_state()["alerts"]["through"]["last"]

        self.assertEqual(check(18000, 18200), 16926)
        subject, body = sent[0]
        self.assertIn("₹16,926 for 2", subject)
        for detail in ("Cleartrip list price ₹18,200", "CTFKAXIS", "Flipkart Axis Bank credit card",
                       "₹1,274 instant off", "Effective price ₹16,926", "5% Axis statement cashback",
                       "confirm the code applies at checkout", "₹16,980"):
            self.assertIn(detail, body)
        history = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])
        best = history["best"]["through"]
        self.assertEqual((best["price"], best["list_price"], best["card_code"]), (16740, 18000, "CTFKAXIS"))
        self.assertEqual(check(17900, 18300), 16926)  # fresh effective price is above target
        self.assertEqual(len(sent), 1)
        self.assertEqual(check(18000, 18100), 16833)
        self.assertIn("₹16,833", sent[1][0])

    def test_offer_page_checks_code_and_rate_and_distinguishes_unreadable_pages(self):
        fc = Mock()
        live = w.Live(fc)
        for code, terms in w.CARD_OFFERS.items():
            for markdown, active in [(f"Use **{code}** for 7% off", True), (f"{code} for 17%", False),
                                     ("7% off with OTHER", False), (code + "2 for 7%", False),
                                     (f"[See 7% offer](https://example.org/{code})", False)]:
                fc.call.return_value = {"markdown": markdown}
                self.assertIs(live.card_offer_active(code), active)
                fc.call.assert_called_with({"url": terms["url"], "formats": ["markdown"],
                                            "onlyMainContent": True, "maxAge": 0})
        for page in [{}, {"markdown": "  "}, {"markdown": "# Access denied"},
                     {"markdown": "Unavailable", "metadata": {"statusCode": 503}}]:
            fc.call.return_value = page
            with self.assertRaises(RuntimeError):
                live.card_offer_active("CTFKAXIS")

    def test_weekly_checks_preserve_last_result_on_failure_and_retry_per_page(self):
        axis, hdfc = "CTFKAXIS", "HDFCREGALIACT"
        key = "card-offer:" + axis
        fetch = RouteFetch({})
        q = offer(w.DATES[1] + "T03:15", 300, 19000)
        fetch.routes[(w.DATES[1], "BLR", "UDR")] = [q]
        fetch.cleartrip = lambda date, slot: ([dict(q, source="cleartrip")], {})

        def check(hour, results, codes, active, fails):
            fetch.card_offer_active = Mock(side_effect=results)
            self.assertEqual(w.run(fetch, NOW + dt.timedelta(hours=hour), send=lambda s, b: None), 0)
            self.assertEqual([c.args[0] for c in fetch.card_offer_active.call_args_list], codes)
            state = w.load_state()
            self.assertIs(state["card_offers"][axis], active)
            self.assertEqual(state["health"][key]["fails"], fails)
            rec = json.loads((w.DATA / "history.jsonl").read_text().splitlines()[-1])
            self.assertEqual(rec["best"]["through"]["price"], 17670 if active else 19000)
            return rec["status"].get(key)

        down = RuntimeError("page unavailable")
        self.assertTrue(check(0, [down, True], [axis, hdfc], True, 1).startswith("FAIL"))
        self.assertIsNone(check(2, [], [], True, 1))
        self.assertIn("inactive", check(4, [False], [axis], False, 0))
        self.assertIsNone(check(156, [True], [hdfc], False, 0))
        self.assertTrue(check(160, [down], [axis], False, 1).startswith("FAIL"))
        self.assertIn("active", check(164, [True], [axis], True, 0))


class Api(unittest.TestCase):
    def test_api_rows_and_hidden_city_filter(self):
        d = json.loads((FX / "api_2027-02-08.json").read_text())
        rows = w.offers_from_api(d)
        self.assertTrue(any(r["flights"] == ["6E5205", "6E6794"] and r["price"] == 21094 for r in rows))
        self.assertEqual(w.offers_from_api(d, "hidden-city"), [])  # no ticket here starts BLR->UDR then continues


if __name__ == "__main__":
    unittest.main()
