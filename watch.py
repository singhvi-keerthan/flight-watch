#!/usr/bin/env python3
"""flight-watch: one-trip fare watcher, BLR -> UDR, 2 adults. README.md has the rules and the why.

Sources (all through Firecrawl, so no search ever runs from Keerthan's browser or account):
  google      Google Flights full list ("View more flights" clicked), 1 credit per load
  api         Firecrawl's structured Google Flights provider (first page only), 5 credits;
              fallback when `google` fails, and the hidden-city search
  cleartrip   Cleartrip results for qualifying take-off slots, plus weekly card offer pages.
Stdlib only. DRY_RUN=1 prints emails instead of sending them.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from pathlib import Path

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("FW_DATA") or ROOT / "data")

# Keerthan's rules (2026-12-06; his words are quoted in README.md)
ORIGIN, DEST, ADULTS = "BLR", "UDR", 2
DATES = ["2027-02-07", "2027-02-08"]
WIN_START = dt.datetime(2027, 2, 7, 14, 0, tzinfo=IST)
WIN_END = dt.datetime(2027, 2, 8, 8, 0, tzinfo=IST)
MAX_STOPS = 1
MAX_TOTAL_MIN = 10 * 60     # "make it total 10h": whole trip, BLR departure to UDR arrival
THRESHOLD = 18_000          # "up it to 18k" (2026-12-06; was "8.5k" per person = ₹17,000 for 2)

# My calls (logged in README.md)
HUBS = ["BOM", "DEL"]
MIN_SELF_TRANSFER_MIN = 180
HIDDEN_CITY_DESTS = ["DEL", "BOM", "JAI"]
SELF_TRANSFER_EVERY_H = 11
HIDDEN_CITY_EVERY_H = 156   # 6.5 days
RETRY_FAILED_SWEEP_H = 4
FAIL_ALERT_AFTER = 3
RUN_BUDGET_S = 15 * 60      # workflow timeout is 20 min; leave room to save and commit
GOOGLE_SECOND_TRY_WAIT_S = 60  # pause before re-reading a main Google page that showed "Oops" on all three attempts
GOOGLE_SECOND_TRY_BY_S = 5 * 60  # ...and only if the run is younger than this (see run() step 1b)
SWEEP_START_BY_S = 7 * 60   # don't start optional sweeps after this

CITY = {"BLR": "Bengaluru", "UDR": "Udaipur"}
CITY_CODE = {"Mumbai": "BOM", "New Delhi": "DEL", "Delhi": "DEL", "Hyderabad": "HYD", "Jaipur": "JAI",
             "Ahmedabad": "AMD", "Chennai": "MAA", "Kolkata": "CCU", "Pune": "PNQ", "Goa": "GOI",
             "Indore": "IDR", "Lucknow": "LKO", "Bengaluru": "BLR", "Udaipur": "UDR"}
FIRECRAWL = "https://api.firecrawl.dev/v2/scrape"
CARD_OFFER_EVERY_H = 156
CARD_OFFERS = {
    "CTFKAXIS": {"card": "Flipkart Axis Bank credit card", "pct": 7, "cap_domestic": 1500,
                 "url": "https://www.cleartrip.com/all-offers/flipkart-axis-cc-ct-special-offer/",
                 "verified": "2026-12-06", "check_phrase": "7%", "eligible": True},
    "HDFCREGALIACT": {"card": "HDFC Regalia & Millenia", "pct": 7, "cap_domestic": 1500,
                      "url": "https://www.cleartrip.com/all-offers/flights-hdfc-regalia-millenia/",
                      "verified": "2026-12-06", "check_phrase": "7%", "eligible": False},  # Gold unconfirmed
}
KIND_LABEL = {"through": "one ticket", "self-transfer": "2 separate tickets", "hidden-city": "hidden-city ticket"}


# ---------------------------------------------------------------- helpers
def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def dur_min(text: str) -> int:
    """'7 hr 45 min' / '8 hr' / '7h 35m' / '45 min' -> minutes."""
    h = re.search(r"(\d+)\s*h", text)
    m = re.search(r"(\d+)\s*m", text)
    if not h and not m:
        raise ValueError(f"no duration in {text!r}")
    return (int(h.group(1)) if h else 0) * 60 + (int(m.group(1)) if m else 0)


def fmt_dur(m: int) -> str:
    return f"{m // 60}h{m % 60:02d}" if m % 60 else f"{m // 60}h"


def primary_airline(airline: str) -> str:
    return re.split(r",| and | \+ ", airline)[0].strip()


def parse_iso(s: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=IST)


def via_codes(o: dict) -> tuple:
    return tuple(CITY_CODE.get(v, v) for v in o.get("via") or [])


def match_key(o: dict) -> str:
    """Same itinerary across sources: airline group, times, stops, connection airport.
    Google says 'Air India Express and Air India' and 'New Delhi' where Cleartrip says 'Air India' and 'DEL'."""
    return f"{primary_airline(o['airline']).replace(' Express', '')}|{o['dep']}|{o['arr']}|{o['stops']}|{','.join(via_codes(o))}"


def same_itinerary(a: dict, b: dict) -> bool:
    if a["source"] == b["source"] == "cleartrip":
        return same_trip(a, b)
    if match_key(a) != match_key(b):
        return False
    return not (a.get("flights") and b.get("flights")) or a["flights"] == b["flights"]


# ---------------------------------------------------------------- Google Flights link
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _vi(field: int, n: int) -> bytes:
    return _varint(field << 3) + _varint(n)


def _ld(field: int, b: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(b)) + b


def google_url(date: str, origin: str, dest: str, max_stops: int | None = None) -> str:
    """Google Flights one-way search link. Field layout read off Google's own `tfs` links
    (tests/test_watch.py checks it reproduces one byte for byte)."""
    leg = _ld(2, date.encode())
    if max_stops is not None:
        leg += _vi(5, max_stops)
    leg += _ld(13, _vi(1, 1) + _ld(2, origin.encode())) + _ld(14, _vi(1, 1) + _ld(2, dest.encode()))
    msg = _vi(1, 28) + _vi(2, 2) + _ld(3, leg) + _vi(8, 1) * ADULTS + _vi(9, 1) + _vi(14, 1) + _vi(19, 2)
    tfs = base64.urlsafe_b64encode(msg).decode().rstrip("=")
    return f"https://www.google.com/travel/flights?tfs={tfs}&hl=en&gl=IN&curr=INR"


def cleartrip_url(date: str, origin: str = ORIGIN, dest: str = DEST) -> str:
    y, m, d = date.split("-")
    return (f"https://www.cleartrip.com/flights/results?adults={ADULTS}&childs=0&infants=0"
            f"&class=Economy&depart_date={d}/{m}/{y}&from={origin}&to={dest}&intl=n")


# ---------------------------------------------------------------- parsers
G_RE = re.compile(
    r"^(?:From ([\d,]+) Indian rupees|Total price is unavailable)\. "
    r"(Nonstop|(\d+) stops?) flight with (.+?)\. "
    r"Leaves (.+?) at (\d{1,2}:\d\d [AP]M) on \w+, (\w+ \d{1,2}) "
    r"and arrives at (.+?) at (\d{1,2}:\d\d [AP]M) on \w+, (\w+ \d{1,2})\. "
    r"Total duration ([^.]+)\.(.*)$", re.S)
LAY_RE = re.compile(r"is an? (.+?) (?:overnight )?layover at (.+?) in ([^.]+)\.")


def _g_dt(day: str, clock: str, search_date: str) -> dt.datetime:
    base = dt.date.fromisoformat(search_date)
    d = dt.datetime.strptime(f"{day} {base.year} {clock}", "%B %d %Y %I:%M %p").replace(tzinfo=IST)
    if d.date() < base - dt.timedelta(days=2):  # Dec->Jan rollover
        d = d.replace(year=base.year + 1)
    return d


def parse_google_label(label: str, search_date: str, origin: str, dest: str, link: str,
                       max_stops: int | None = MAX_STOPS) -> dict | None:
    s = re.sub(r"[\u202f\u00a0]", " ", label).strip()
    m = G_RE.match(s)
    if not m:
        return None
    price, stops_txt, nstops, airline, _, dep_t, dep_d, _, arr_t, arr_d, dur, rest = m.groups()
    lays = LAY_RE.findall(rest)
    stops = 0 if stops_txt == "Nonstop" else int(nstops)
    return {
        "source": "google", "kind": "through",
        "price": int(price.replace(",", "")) if price else None,
        "airline": airline.strip(), "flights": None,
        "dep": _g_dt(dep_d, dep_t, search_date).isoformat(),
        "arr": _g_dt(arr_d, arr_t, search_date).isoformat(),
        "dur": dur_min(dur), "stops": stops,
        "via": [c.strip() for _, _, c in lays], "lay": [dur_min(d) for d, _, _ in lays],
        "origin": origin, "dest": dest, "link": link,
        "refetch": ["google", search_date, origin, dest, max_stops],
    }


_AIRLINES = r"(IndiGo|Air India Express|Air India|SpiceJet|Akasa Air|Alliance Air|Star Air|Fly91)"
_DUR = r"(\d+h(?: \d+m)?|\d+m)"
_ARRDATE = r"(?:(\+\d days?|\d{1,2} [A-Z][a-z]{2})\n)?"
# Layout A: "IndiGo / 6E 5205, 6E 6794 / 03:15 / Bengaluru / 5h 30m / 1 stop at BOM / 08:45 / [9 Feb] / Udaipur / ₹10,652 / /adult"
CT_A = (_AIRLINES + r"\n((?:[0-9A-Z]{2} \d+)(?:, [0-9A-Z]{2} \d+)*)\n(\d\d:\d\d)\n{o}\n" + _DUR +
        r"\n(Non[ -]stop|\d stops?(?: at [A-Z]{3}(?:, [A-Z]{3})*)?)\n(\d\d:\d\d)\n" + _ARRDATE + r"{d}\n₹([\d,]+)\n/adult")
# Layout B: "Air India / AI-2802 / 21:00 / 10h 50m / 1 stop / 07:50 / [+1 day] / ₹10,329 / /Adult"
CT_B = re.compile(_AIRLINES + r"\n([0-9A-Z]{2}-\d+)\n(\d\d:\d\d)\n" + _DUR +
                  r"\n(Non[ -]stop|\d stops?)\n(\d\d:\d\d)\n" + _ARRDATE + r"₹([\d,]+)\n/adult", re.I)


def parse_cleartrip(text: str, date: str, origin: str = ORIGIN, dest: str = DEST, link: str = "",
                    slot: str | None = None) -> list[dict]:
    t = "\n".join(line.strip() for line in text.split("\n") if line.strip())
    pat_a = re.compile(CT_A.replace("{o}", re.escape(CITY[origin])).replace("{d}", re.escape(CITY[dest])), re.I)
    cards = []
    for m in pat_a.finditer(t):
        airline, fl, dep, dur, stops, arr, arrdate, price = m.groups()
        cards.append((airline, [f.replace(" ", "") for f in fl.split(", ")], dep, dur, stops, arr, arrdate, price))
    for m in CT_B.finditer(t):
        airline, fl, dep, dur, stops, arr, arrdate, price = m.groups()
        cards.append((airline, [fl.replace("-", "")], dep, dur, stops, arr, arrdate, price))
    offers, seen = [], set()
    for airline, fl, dep, dur, stops, arr, arrdate, price in cards:
        d0 = dt.datetime.fromisoformat(f"{date}T{dep}").replace(tzinfo=IST)
        minutes = dur_min(dur)
        a = d0 + dt.timedelta(minutes=minutes)
        if a.strftime("%H:%M") != arr:  # card arrival must match departure + duration
            continue
        if arrdate and arrdate[0].isdigit() and a.strftime("%-d %b") != arrdate:
            continue
        if arrdate and arrdate.startswith("+") and (a.date() - d0.date()).days != int(re.search(r"\d+", arrdate).group()):
            continue
        k = (airline, tuple(fl), dep, arr, price)
        if k in seen:
            continue
        seen.add(k)
        via = re.findall(r"[A-Z]{3}", stops.split(" at ", 1)[1]) if " at " in stops else []
        offers.append({
            "source": "cleartrip", "kind": "through",
            "price": int(price.replace(",", "")) * ADULTS,
            "airline": airline, "flights": fl,
            "dep": d0.isoformat(), "arr": a.isoformat(), "dur": minutes,
            "stops": int(stops[0]) if stops[0].isdigit() else 0,
            "via": via, "lay": [], "origin": origin, "dest": dest, "link": link or cleartrip_url(date, origin, dest),
            "refetch": ["cleartrip", date, slot],
        })
    return offers


def offers_from_api(data: dict, kind: str = "through", refetch: list | None = None) -> list[dict]:
    """Structured provider rows -> offers. kind='hidden-city' keeps only tickets whose FIRST
    segment is ORIGIN->DEST and that continue beyond it, and treats that segment as the trip."""
    out = []
    for f in data.get("flights") or []:
        segs = f.get("segments") or []
        if not segs:
            continue
        price = (f.get("price") or {}).get("amount")
        if kind == "hidden-city":
            s0 = segs[0]
            if s0.get("origin") != ORIGIN or s0.get("destination") != DEST or len(segs) < 2:
                continue
            dep, arr, dur, stops, via = s0["departure_local"], s0["arrival_local"], s0["duration_minutes"], 0, []
            final = segs[-1]["destination"]
        else:
            dep, arr, dur = segs[0]["departure_local"], segs[-1]["arrival_local"], f["duration_minutes"]
            stops, via, final = f.get("stops", len(segs) - 1), [s["destination"] for s in segs[:-1]], None
        out.append({
            "source": "api", "kind": kind, "price": int(price) if price is not None else None,
            "airline": ", ".join(dict.fromkeys(s.get("airline_name") or s.get("airline") for s in segs)),
            "flights": [f"{s['airline']}{s['flight_number']}" for s in segs],
            "dep": parse_iso(dep).isoformat(), "arr": parse_iso(arr).isoformat(), "dur": dur,
            "stops": stops, "via": via, "lay": [], "origin": segs[0]["origin"], "dest": segs[-1]["destination"],
            "link": data.get("search_url", ""), "final_dest": final, "refetch": refetch,
        })
    return out


# ---------------------------------------------------------------- rules
def time_ok(o: dict, now: dt.datetime) -> bool:
    """Keerthan's window, stop and duration rules, ignoring price."""
    dep = parse_iso(o["dep"])
    return (WIN_START <= dep <= WIN_END and dep > now
            and o["stops"] <= MAX_STOPS and o["dur"] <= MAX_TOTAL_MIN)


def dedupe(offers: list[dict], by_source: bool = False) -> list[dict]:
    """Same itinerary seen twice -> keep the lowest real price. by_source keeps one row per source, so a
    cheaper quote that vanishes on re-check can't hide another site's quote for the same flights.
    Call it only on offers that already passed time_ok, so an ineligible row can't shadow an eligible one."""
    best: dict[str, dict] = {}
    for o in offers:
        k = (o["source"] + "|" if by_source else "") + match_key(o)
        cur = best.get(k)
        if cur is None or (o["price"] is not None and (cur["price"] is None or o["price"] < cur["price"])):
            best[k] = o
    return list(best.values())


def slot_of(o: dict) -> str:
    h = parse_iso(o["dep"]).hour
    return ["12 AM - 8 AM", "8 AM - 12 PM", "12 PM - 4 PM", "4 PM - 8 PM", "8 PM - 12 AM"][
        0 if h < 8 else 1 if h < 12 else 2 if h < 16 else 3 if h < 20 else 4]


def same_trip(a: dict, b: dict) -> bool:
    """Cleartrip's compact card omits the connection and all but the first flight number."""
    trip_a, via_a = match_key(a).rsplit("|", 1)
    trip_b, via_b = match_key(b).rsplit("|", 1)
    if trip_a != trip_b or (via_a and via_b and via_a != via_b):
        return False
    if a["origin"] != b["origin"] or a["dest"] != b["dest"]:
        return False
    return all(x == y for x, y in zip(a.get("flights") or [], b.get("flights") or []))


def fill_prices(unpriced: list[dict], ct_offers: list[dict]) -> int:
    """Give Google's price-less itineraries the Cleartrip price for the same itinerary."""
    n = 0
    for o in unpriced:
        same = [c for c in ct_offers if same_trip(c, o)]
        if same:
            c = min(same, key=lambda x: x["price"])
            flights = max((c["flights"], o.get("flights") or []), key=len)
            o.update(price=c["price"], source="cleartrip", flights=flights, via=o["via"] or c["via"],
                     link=c["link"], refetch=c["refetch"])
            n += 1
    return n


def card_price(o: dict, active_codes: list[str]) -> dict:
    """Price a raw Cleartrip quote for the whole booking, using at most one eligible coupon."""
    if o["source"] != "cleartrip" or o["kind"] != "through" or o["price"] is None:
        return o
    total = o["price"]
    priced = dict(o, list_price=total)
    for code in active_codes:
        terms = CARD_OFFERS[code]
        if terms["eligible"]:
            discount = min(round(total * (terms["pct"] / 100)), terms["cap_domestic"])
            if discount > priced.get("discount", 0):
                priced.update(price=total - discount, discount=discount, card_code=code)
    return priced


def pair_self_transfer(first_legs: list[dict], second_legs: list[dict], now: dt.datetime) -> list[dict]:
    pairs = []
    for a in first_legs:
        if a["stops"] or a["price"] is None:
            continue
        for b in second_legs:
            if b["stops"] or b["price"] is None or b["origin"] != a["dest"]:
                continue
            a_dep, a_arr, b_dep, b_arr = (parse_iso(x) for x in (a["dep"], a["arr"], b["dep"], b["arr"]))
            gap = (b_dep - a_arr).total_seconds() / 60
            if gap < MIN_SELF_TRANSFER_MIN:
                continue
            o = {"source": a["source"], "kind": "self-transfer", "price": a["price"] + b["price"],
                 "airline": f"{a['airline']} + {b['airline']}", "flights": None,
                 "dep": a["dep"], "arr": b["arr"], "dur": int((b_arr - a_dep).total_seconds() / 60),
                 "stops": 1, "via": [a["dest"]], "lay": [int(gap)], "origin": a["origin"], "dest": b["dest"],
                 "link": a["link"], "legs": [a, b]}
            if time_ok(o, now):
                pairs.append(o)
    return pairs


def should_alert(st: dict, best_price: int | None, coverage_ok: bool = True) -> bool:
    """Ping when the price reaches the target; again only on a new low, or after it went back above.
    Re-arm only on a complete read: an outage that sees no prices must not re-arm."""
    if best_price is None or best_price > THRESHOLD:
        if coverage_ok:
            st["armed"] = True
        return False
    return st.get("armed", True) or (st.get("last") is not None and best_price < st["last"])


# ---------------------------------------------------------------- live fetching
class Firecrawl:
    def __init__(self, key: str):
        self.key, self.credits, self.deadline = key, 0, None

    def call(self, body: dict, timeout: int = 120) -> dict:
        last = "unknown"
        for attempt in range(2):
            if self.deadline and time.monotonic() > self.deadline:
                raise RuntimeError("run time budget used up")
            req = urllib.request.Request(FIRECRAWL, data=json.dumps(body).encode(), headers={
                "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    d = json.loads(r.read())
                data = d.get("data") or {}
                self.credits += (data.get("metadata") or {}).get("creditsUsed") or data.get("creditsCost") or 0
                if d.get("success"):
                    return data
                last = str(d.get("error"))[:300]
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}: {e.read()[:300]!r}"
                if e.code in (401, 402, 403):
                    break  # bad key / out of credits: retrying won't help
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                last = repr(e)[:300]
            time.sleep(8)
        raise RuntimeError(f"Firecrawl: {last}")


G_CLICK = r"""(()=>{const els=[...document.querySelectorAll('*')].filter(e=>/^\s*View more flights\s*$/i.test(e.textContent||'')&&e.offsetParent!==null);if(!els.length)return 'none';const t=els[els.length-1];(t.closest('button,[role=button],[jsaction]')||t).click();return 'clicked'})()"""
G_GRAB = r"""(()=>{const s=[],seen=new Set();document.querySelectorAll('[aria-label]').forEach(e=>{const a=e.getAttribute('aria-label');if(/Leaves .* and arrives .*Select flight\s*$/.test(a)&&!seen.has(a)){seen.add(a);s.push(a)}});const b=document.body.innerText;return JSON.stringify({results:(b.match(/(\d+) results? returned/)||[])[1]||null,none:/No results returned/.test(b),oops:/something went wrong/i.test(b),labels:s})})()"""
CT_CLICK = r"""(()=>{const w=%s;const el=[...document.querySelectorAll('*')].find(e=>e.children.length===0&&(e.textContent||'').trim()===w);if(!el)return 'missing';(el.closest('label,[role=checkbox],button,li,div')||el).click();return 'ok'})()"""


class GoogleOops(RuntimeError):
    """Google showed its Oops page on every attempt."""


class Live:
    def __init__(self, fc: Firecrawl):
        self.fc = fc

    def card_offer_active(self, code: str) -> bool:
        terms = CARD_OFFERS[code]
        page = self.fc.call({"url": terms["url"], "formats": ["markdown"], "onlyMainContent": True, "maxAge": 0})
        markdown = (page.get("markdown") or "").strip()
        status = (page.get("metadata") or {}).get("statusCode", 200)
        if not markdown or not 200 <= status < 300 or re.search(
                r"(?im)^\s*#*\s*(?:access denied|just a moment|verify you are human)\b", markdown):
            raise RuntimeError(f"Cleartrip offer page unreadable (HTTP {status})")
        visible = re.sub(r"\]\([^)]*\)", "]", markdown)  # link destinations aren't displayed offer terms
        return bool(re.search(rf"\b{re.escape(code)}\b", visible, re.I)
                    and re.search(rf"(?<![\d.]){re.escape(terms['check_phrase'])}", visible))

    def google(self, date: str, origin: str, dest: str, max_stops: int | None = None):
        """Full Google list. Returns (rows, meta); meta['partial'] is set when fewer rows than Google
        advertises could be read after all attempts (the readable rows are still returned)."""
        url = google_url(date, origin, dest, max_stops)
        body = {"url": url, "formats": ["links"], "onlyMainContent": True, "maxAge": 0,
                "location": {"country": "IN", "languages": ["en-IN"]},
                "actions": [{"type": "wait", "milliseconds": 9000},
                            {"type": "executeJavascript", "script": G_CLICK},
                            {"type": "wait", "milliseconds": 7000},
                            {"type": "executeJavascript", "script": G_GRAB}]}
        last, results = "", None
        seen: dict[str, dict] = {}
        unparsed = set()
        attempts = range(3)
        oops_count = 0
        for attempt in attempts:  # Google intermittently serves "Oops, something went wrong"
            if attempt:
                time.sleep(10)
            try:
                js = (self.fc.call(body).get("actions") or {}).get("javascriptReturns") or []
            except RuntimeError as e:  # keep the rows earlier attempts read
                last = str(e)
                continue
            if len(js) < 2:
                last = "page scripts returned nothing"
                continue
            g = json.loads(js[-1]["value"])
            if g["oops"]:
                oops_count += 1
                last = "Google: 'Oops, something went wrong'"
                continue
            if not g["labels"]:
                last = "Google listed no flights" if g["none"] else "no flight rows found (page changed?)"
                continue
            advertised = int(g["results"]) if g["results"] else None
            batch = []
            bad = set()
            for lab in g["labels"]:
                try:
                    row = parse_google_label(lab, date, origin, dest, url, max_stops)
                except ValueError:
                    row = None
                if row is None:
                    bad.add(lab)
                else:
                    batch.append(row)
            current = {match_key(r): r for r in dedupe(batch)}
            if not bad and advertised is not None and len(current) >= advertised:
                return list(current.values()), {"rows": len(current), "results": advertised}
            seen.update(current)  # even an unavailable price supersedes the previous quote
            unparsed.update(bad)
            if advertised is not None:
                results = max(results or 0, advertised)
            if not unparsed and (results is None or len(seen) >= results):
                return list(seen.values()), {"rows": len(seen), "results": results}
            last = f"{len(seen)} of {results or len(seen) + len(unparsed)} rows read"
        if seen:
            return list(seen.values()), {"rows": len(seen), "results": results, "partial": last}
        if oops_count == len(attempts):
            raise GoogleOops(last)
        raise RuntimeError(last)

    def api(self, date: str, origin: str, dest: str, **opts) -> dict:
        options = {"origin": origin, "destination": dest, "departure_date": date, "adults": ADULTS,
                   "currency": "INR", "market": "IN", "limit": 50, **opts}
        data = self.fc.call({"alexandria": {"provider": "flights-google-com",
                                            "capability": "flights/search_flights", "options": options}})
        a = (data.get("alexandria") or [{}])[0]
        if a.get("error") or "data" not in a:
            raise RuntimeError(f"provider error: {str(a.get('error'))[:300]}")
        d = a["data"]
        if d.get("price_scope") != "one_way_total" or (d.get("query") or {}).get("currency") != "INR":
            raise RuntimeError(f"unexpected provider shape: price_scope={d.get('price_scope')}")
        return d

    def cleartrip(self, date: str, slot: str):
        url = cleartrip_url(date)
        body = {"url": url, "formats": ["links"], "onlyMainContent": True, "proxy": "stealth", "maxAge": 0,
                "location": {"country": "IN", "languages": ["en-IN"]},
                "actions": [{"type": "wait", "milliseconds": 15000},
                            {"type": "executeJavascript", "script": CT_CLICK % json.dumps(slot)},
                            {"type": "wait", "milliseconds": 5000},
                            {"type": "executeJavascript", "script": "(()=>document.body.innerText)()"}]}
        js = (self.fc.call(body).get("actions") or {}).get("javascriptReturns") or []
        if len(js) < 2 or js[0]["value"] != "ok":
            raise RuntimeError(f"Cleartrip time filter not applied ({js[0]['value'] if js else 'no script result'})")
        text = js[-1]["value"]
        m = re.search(r"(\d+)\s*of (\d+) flights", text)
        offers = parse_cleartrip(text, date, link=url, slot=slot)
        if not m or not offers:
            raise RuntimeError("Cleartrip results not readable (blocked or page changed)")
        meta = {"shown": int(m.group(1)), "rows": len(offers)}
        if len(offers) < int(m.group(1)):
            meta["partial"] = f"{len(offers)} of {m.group(1)} cards read"
        return offers, meta


def refetch_rows(desc: list, fetch, with_partial: bool = False):
    """Re-read one source. with_partial=True returns (rows, partial): a flight missing from a partial
    read is 'unknown', not 'gone'."""
    src, partial = desc[0], False
    if src == "google":
        rows, meta = fetch.google(*desc[1:5])
        partial = bool(meta.get("partial"))
    elif src == "cleartrip":
        rows, meta = fetch.cleartrip(desc[1], desc[2])
        partial = bool(meta.get("partial"))
    elif src == "api":
        _, date, origin, dest, opts, kind = desc
        rows = offers_from_api(fetch.api(date, origin, dest, **opts), kind, desc)
        partial = True  # the structured provider only ever returns Google's first page
    else:
        raise ValueError(f"unknown source {src}")
    return (rows, partial) if with_partial else rows


# ---------------------------------------------------------------- confirm, email
def confirm(o: dict, fetch, cache: dict, now: dt.datetime, leg: bool = False,
            active_codes: list[str] | None = None) -> dict | None:
    """Re-read the exact itinerary at its source (each source fetched once per run via `cache`, failures
    included); return it with the fresh price if it still exists and still meets the rules, None if it's
    gone. Raises when the answer is unknown (fetch failed, or a partial read didn't show it)."""
    if o["kind"] == "self-transfer":
        fresh = [confirm(x, fetch, cache, now, leg=True) for x in o["legs"]]
        if not all(fresh):
            return None
        out = {**o, "price": fresh[0]["price"] + fresh[1]["price"], "legs": fresh, "seen": fresh[0]["seen"]}
        return out if time_ok(out, now) else None  # the window applies to the trip, not to each leg
    desc = o.get("refetch")
    if not desc:
        return None
    ck = json.dumps(desc)
    if ck not in cache:
        try:
            cache[ck] = refetch_rows(desc, fetch, with_partial=True)
        except Exception as e:  # noqa: BLE001 - remembered so other candidates don't refetch it
            cache[ck] = e
    if isinstance(cache[ck], Exception):
        raise cache[ck]
    rows, partial = cache[ck]
    match = [r for r in rows if same_itinerary(r, o) and r["price"] is not None]
    if not match:
        if partial:
            raise RuntimeError(f"re-check read was partial and didn't show {describe(o)}")
        return None
    r = min(match, key=lambda x: x["price"])
    fresh = {**o, "price": r["price"], "seen": now_ist().strftime("%d %b %H:%M")}
    if not leg and o["source"] == "cleartrip" and o["kind"] == "through":
        fresh.pop("discount", None)
        fresh.pop("card_code", None)
        fresh = card_price(fresh, active_codes or [])
    if not leg and o["kind"] == "through" and not time_ok(fresh, now):
        return None
    return fresh


def describe(o: dict) -> str:
    dep, arr = parse_iso(o["dep"]), parse_iso(o["arr"])
    via = f"1 stop, {fmt_dur(o['lay'][0]) + ' at ' if o['lay'] else 'via '}{', '.join(o['via'])}" if o["stops"] else "nonstop"
    fl = f" ({' + '.join(o['flights'])})" if o.get("flights") else ""
    return f"{o['airline']}{fl}: {dep:%a %d %b %H:%M} -> {arr:%a %d %b %H:%M} ({fmt_dur(o['dur'])}, {via})"


def coupon_details(o: dict) -> list[str]:
    code = o.get("card_code")
    if not code:
        return []
    lines = [f"  Cleartrip list price ₹{o['list_price']:,} for {ADULTS} adults, seen at {o['seen']} IST.",
             f"  Apply {code} with {CARD_OFFERS[code]['card']} for ₹{o['discount']:,} instant off.",
             f"  Effective price ₹{o['price']:,} for {ADULTS}. Please confirm the code applies at checkout."]
    if code == "CTFKAXIS":
        lines.append("  Once per card per product. The 5% Axis statement cashback comes later and is excluded above.")
    return lines


CAVEATS = {
    "self-transfer": ("2 SEPARATE TICKETS. If the first flight is late and you miss the second, the airline "
                      "won't rebook you. Carry-on only (you'd re-check bags), keep the 3h+ gap."),
    "hidden-city": ("HIDDEN-CITY. You book to {final} and get off at Udaipur. One-way only, carry-on only "
                    "(checked bags go to {final}), against the airline's terms; don't add a frequent-flyer number."),
}


def alert_email(o: dict, others: list[dict], unpriced: list[dict]) -> tuple[str, str]:
    subj = f"✈️ BLR→UDR ₹{o['price']:,} for 2 ({KIND_LABEL[o['kind']]}): at or below your ₹{THRESHOLD:,}"
    lines = [
        f"Fare at or below your target (₹{THRESHOLD:,} for 2, ₹{THRESHOLD // ADULTS:,} each). "
        "Seen twice: in the regular check, and again just now.", "",
        "  " + describe(o),
    ]
    lines += coupon_details(o) or [
        f"  ₹{o['price']:,} for {ADULTS} adults, seen on {o['source']} at {o.get('seen', '')} IST"]
    if o["kind"] in CAVEATS:
        lines += ["", "  " + CAVEATS[o["kind"]].format(final=o.get("final_dest") or "")]
    if o["kind"] == "self-transfer":
        lines += ["", "  Legs: " + "; ".join(f"{describe(leg)} ₹{leg['price']:,} ({leg['link']})" for leg in o["legs"])]
    lines += [
        "", f"Link: {o['link']}", "",
        "Buying it (so nobody gets to watch you look):",
        "  1. Open the link in a fresh private window or a browser you never use for flights,",
        "     signed out of IndiGo, Air India and the travel sites.",
        f"  2. Check the checkout total for these exact flights and fare type against ₹{o['price']:,}.",
        "  3. If it's higher, don't buy there. Check from a second fresh session (e.g. phone on",
        "     mobile data). Fares also move when seats sell out or fees change, so one higher number",
        "     isn't proof; two clean sessions agreeing is the real price.",
    ]
    if others:
        lines += ["", "Other options in your window right now:"]
        for x in others[:5]:
            lines.append(f"  ₹{x['price']:,}  {describe(x)}  [{KIND_LABEL[x['kind']]}, {x['source']}]")
            lines.extend(coupon_details(x))
    if unpriced:
        lines += ["", "In your window but no price anywhere we can read (Google shows none, Cleartrip didn't have it):"] + [
            f"  {describe(x)}" for x in unpriced]
    lines += ["", "— flight-watch (GitHub Actions, singhvi-keerthan/flight-watch)"]
    return subj, "\n".join(lines)


def send_email(subject: str, body: str) -> None:
    if os.environ.get("DRY_RUN"):
        print(f"\n[DRY_RUN email]\nSubject: {subject}\n{body}\n")
        return
    msg = EmailMessage()
    msg["From"] = f"flight-watch <{os.environ['SMTP_USER']}>"
    msg["To"] = os.environ.get("MAIL_TO") or os.environ["SMTP_USER"]
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=60) as s:
        s.login(os.environ["SMTP_USER"], os.environ["SMTP_APP_PASSWORD"])
        s.send_message(msg)


# ---------------------------------------------------------------- state
def load_state() -> dict:
    p = DATA / "state.json"
    return json.loads(p.read_text()) if p.exists() else {}


def save_state(state: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = DATA / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    tmp.replace(DATA / "state.json")


def append_history(record: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / "history.jsonl", "a") as f:
        f.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")


def sweep_due(state: dict, name: str, every_h: float, now: dt.datetime) -> bool:
    s = state.get("sweeps", {}).get(name, {})
    ok_at, fail_at = s.get("ok_at"), s.get("fail_at")
    if fail_at and (not ok_at or fail_at > ok_at):
        return (now - parse_iso(fail_at)).total_seconds() >= RETRY_FAILED_SWEEP_H * 3600
    return not ok_at or (now - parse_iso(ok_at)).total_seconds() >= every_h * 3600


def any_sweep_due(state: dict, now: dt.datetime) -> bool:
    """True when a sweep or card-offer check is due this run."""
    return sweep_due(state, "self-transfer", SELF_TRANSFER_EVERY_H, now) or any(
        sweep_due(state, f"hidden-city:{final}:{date}", HIDDEN_CITY_EVERY_H, now)
        for date in DATES for final in HIDDEN_CITY_DESTS) or any(
        sweep_due(state, f"card-offer:{code}", CARD_OFFER_EVERY_H, now) for code in CARD_OFFERS)


def mark_sweep(state: dict, name: str, ok: bool, now: dt.datetime) -> None:
    state.setdefault("sweeps", {}).setdefault(name, {})["ok_at" if ok else "fail_at"] = now.isoformat(timespec="minutes")


def check_card_offers(fetch, state: dict, status: dict, now: dt.datetime) -> list[str]:
    observed = state.setdefault("card_offers", {})
    for code in CARD_OFFERS:
        q = f"card-offer:{code}"
        observed.setdefault(code, True)  # both pages were manually verified on the config date
        if not sweep_due(state, q, CARD_OFFER_EVERY_H, now):
            continue
        try:
            observed[code] = fetch.card_offer_active(code)
            status[q] = "ok, active" if observed[code] else "inactive (code or discount missing)"
            mark_sweep(state, q, True, now)
        except Exception as e:
            status[q] = f"FAIL {e}"
            mark_sweep(state, q, False, now)
    return [code for code in CARD_OFFERS if observed[code]]


def slim(o: dict) -> dict:
    row = {k: o.get(k) for k in ("kind", "source", "price", "airline", "flights", "dep", "arr", "dur", "via")}
    row.update({k: o[k] for k in ("list_price", "discount", "card_code") if k in o})
    return row


# ---------------------------------------------------------------- run
def run(fetch, now: dt.datetime | None = None, send=send_email) -> int:
    t0 = time.monotonic()
    now = now or now_ist()
    if now > WIN_END:
        print(f"Trip window ended {WIN_END:%d %b %H:%M} IST; nothing to check. Disable the workflow.")
        return 0
    fc = getattr(fetch, "fc", None)
    if fc is not None:
        fc.deadline = t0 + RUN_BUDGET_S
    state = load_state()
    status: dict[str, str] = {}
    errors: list[str] = []
    offers: list[dict] = []
    unpriced: list[dict] = []
    cache: dict = {}
    complete_reads: list[list] = []

    def alert(kind: str, cands: list[dict], coverage_ok: bool, ref_best: int | None = None) -> bool:
        """Returns True when an alert is still owed (re-check unknown, or the email failed), so the
        source is re-read on the next run instead of waiting for its normal schedule."""
        st = state.setdefault("alerts", {}).setdefault(kind, {"armed": True, "last": None})
        if not st.get("armed", True):
            sources = st.get("sources")
            if sources:
                coverage_ok = coverage_ok and all(desc in complete_reads for desc in sources)
            elif kind != "hidden-city":
                # Older checkpoints did not identify the source. Hidden-city tracks all six queries.
                coverage_ok = False
        prices = [o["price"] for o in cands] + ([ref_best] if ref_best is not None else [])
        if not should_alert(st, min(prices) if prices else None, coverage_ok):
            return False
        owed, checked, confirmed = False, False, []
        for cand in sorted((o for o in cands if o["price"] <= THRESHOLD), key=lambda o: o["price"]):
            try:  # re-check every candidate (each source is fetched once), then send the cheapest that held
                fresh = confirm(cand, fetch, cache, now, active_codes=active_codes)
                checked = True
            except Exception as e:  # noqa: BLE001
                status[f"confirm:{kind}"] = f"FAIL {e}"
                owed = True
                continue
            if fresh and fresh["price"] <= THRESHOLD:
                confirmed.append(fresh)
        if checked and not owed:
            status[f"confirm:{kind}"] = "ok"
        if not confirmed:
            status.setdefault(f"alert:{kind}", "no candidate held up on re-check")
            return owed
        confirmed.sort(key=lambda o: o["price"])
        best = confirmed[0]
        if not st.get("armed", True) and st.get("last") is not None and best["price"] >= st["last"]:
            status[f"alert:{kind}"] = f"confirmed ₹{best['price']:,}, not below the ₹{st['last']:,} already sent"
            return owed
        subj, body = alert_email(best, confirmed[1:], unpriced)
        try:
            send(subj, body)
        except Exception as e:  # noqa: BLE001
            errors.append(f"alert email failed: {e!r}")
            return True
        sources = [o["refetch"] for o in best.get("legs", [best])]
        st.update(armed=False, last=best["price"], sources=sources, at=now.isoformat(timespec="minutes"))
        save_state(state)  # checkpoint right after the send
        status[f"alert:{kind}"] = f"sent ₹{best['price']:,}"
        return owed

    try:
        # 1. Main check: Google full list for both dates (fallback: structured first page)
        rows: list[dict] = []
        complete = True
        oops: list[str] = []
        no_fares: dict[str, str] = {}
        for date in DATES:
            google_status = f"google:{date}"
            try:
                got, meta = fetch.google(date, ORIGIN, DEST, MAX_STOPS)
                rows += got
                if not meta.get("partial"):
                    status[google_status] = "ok"
                    complete_reads.append(["google", date, ORIGIN, DEST, MAX_STOPS])
                    complete_reads.append(["api", date, ORIGIN, DEST, {"max_stops": MAX_STOPS}, "through"])
                    continue
                status[google_status] = f"partial ({meta['partial']})"
            except Exception as e:  # noqa: BLE001 - every failure is reported, none is fatal
                status[google_status] = f"FAIL {e}"
                if isinstance(e, GoogleOops):
                    oops.append(date)
            complete = False
            try:
                rows += refetch_rows(["api", date, ORIGIN, DEST, {"max_stops": MAX_STOPS}, "through"], fetch)
                status[f"api:{date}"] = "ok (fallback: first page only)"
            except Exception as e:  # noqa: BLE001
                status[f"api:{date}"] = f"FAIL {e}"
                if status[google_status].startswith("FAIL"):
                    no_fares[date] = f"No fares at all for {date}: {status[google_status]}; fallback: {e}"

        # 1b. Google's "Oops" comes in windows: 2026-12-05/06 Feb 8 failed all 3 attempts (~30 s apart) in 3 runs in
        #     a row while Feb 7 read fine; a fresh sequence failed twice, then read all 96 rows ~45 s later. Re-read a
        #     date only if all three attempts showed Oops. Sweep runs used 748-842 s, so skip those and due card checks.
        if oops and not any_sweep_due(state, now) and time.monotonic() - t0 < GOOGLE_SECOND_TRY_BY_S:
            # Reserve the longest observed non-sweep run (202 s), a final in-flight call (120 s),
            # and its remaining retry sleeps (8 s in Firecrawl.call and 2 x 10 s in Live.google).
            cutoff = t0 + RUN_BUDGET_S - 202 - 120 - 28
            if fc is not None:
                original_deadline = fc.deadline
                fc.deadline = cutoff
            try:
                time.sleep(GOOGLE_SECOND_TRY_WAIT_S)
                for date in oops:
                    if time.monotonic() > cutoff:
                        break
                    google_status = f"google:{date}"
                    try:
                        got, meta = fetch.google(date, ORIGIN, DEST, MAX_STOPS)
                    except Exception as e:  # noqa: BLE001
                        status[google_status] += f"; again {GOOGLE_SECOND_TRY_WAIT_S} s later: {e}"
                        continue
                    rows += got
                    no_fares.pop(date, None)
                    if meta.get("partial"):
                        status[google_status] = f"partial ({meta['partial']}; read on the second try)"
                    else:
                        status[google_status] = "ok (second try)"
                        complete_reads.append(["google", date, ORIGIN, DEST, MAX_STOPS])
                        complete_reads.append(["api", date, ORIGIN, DEST, {"max_stops": MAX_STOPS}, "through"])
            finally:
                if fc is not None:
                    fc.deadline = original_deadline
            complete = all(status[f"google:{d}"].startswith("ok") for d in DATES)
        errors += no_fares.values()
        in_window = dedupe([o for o in rows if time_ok(o, now)], by_source=True)

        # 2. Compare Cleartrip for every qualifying slot, including already-priced itineraries.
        active_codes = check_card_offers(fetch, state, status, now)
        ct_rows: list[dict] = []
        for date, slot in sorted({(o["dep"][:10], slot_of(o)) for o in in_window}):
            try:
                ct, meta = fetch.cleartrip(date, slot)
                ct_rows += ct
                n = fill_prices([o for o in in_window if o["price"] is None and o["dep"][:10] == date
                                 and slot_of(o) == slot], ct)
                if meta.get("partial"):
                    complete = False
                    status[f"cleartrip:{date}:{slot}"] = f"partial ({meta['partial']}), priced {n}"
                else:
                    status[f"cleartrip:{date}:{slot}"] = f"ok, priced {n}"
                    complete_reads.append(["cleartrip", date, slot])
            except Exception as e:  # noqa: BLE001
                complete = False
                status[f"cleartrip:{date}:{slot}"] = f"FAIL {e}"
        through = dedupe([o for o in in_window if o["price"] is not None] + [c for c in ct_rows if time_ok(c, now)],
                         by_source=True)
        through = [card_price(o, active_codes) for o in through]
        unpriced = [o for o in dedupe(in_window) if o["price"] is None]
        offers += through

        # 3. Alert on one-ticket fares before any optional sweep can eat the time budget
        alert("through", through, coverage_ok=complete)

        # 4. Grey area: self-transfer (2 separate tickets). Pairs need all legs from the same run,
        #    so the sweep is one unit; a failed leg retries after RETRY_FAILED_SWEEP_H.
        if sweep_due(state, "self-transfer", SELF_TRANSFER_EVERY_H, now):
            if time.monotonic() - t0 > SWEEP_START_BY_S:
                status["self-transfer"] = "skipped (time budget)"
            else:
                firsts, seconds, ok = [], [], True
                for date in DATES:
                    for hub in HUBS:
                        for o, d, bucket in ((ORIGIN, hub, firsts), (hub, DEST, seconds)):
                            try:
                                got, meta = fetch.google(date, o, d)
                                bucket += got
                                if meta.get("partial"):
                                    ok = False
                                else:
                                    complete_reads.append(["google", date, o, d, None])
                                    complete_reads.append(["api", date, o, d, {"max_stops": 0}, "through"])
                            except Exception as e:  # noqa: BLE001
                                ok = False  # first-page fallback can find a pair but cannot prove coverage
                                try:
                                    bucket += refetch_rows(["api", date, o, d, {"max_stops": 0}, "through"], fetch)
                                    status[f"self-transfer:{o}-{d}:{date}"] = f"google failed ({e}); api fallback ok"
                                except Exception as e2:  # noqa: BLE001
                                    status[f"self-transfer:{o}-{d}:{date}"] = f"FAIL {e}; fallback: {e2}"
                pairs = pair_self_transfer(firsts, seconds, now)
                offers += pairs
                status["self-transfer"] = f"{'ok' if ok else 'partial'}, {len(pairs)} pairs"
                if alert("self-transfer", pairs, coverage_ok=ok):
                    state.get("sweeps", {}).pop("self-transfer", None)  # alert owed: sweep again next run
                else:
                    mark_sweep(state, "self-transfer", ok, now)

        # 5. Grey area: hidden-city (BLR -> X with a stop at UDR). Each query keeps its own schedule and
        #    its latest result, so re-arming looks at all six even when they ran on different runs.
        queries = [(date, final) for date in DATES for final in HIDDEN_CITY_DESTS]
        obs = state.setdefault("hc_obs", {})
        hc_ran, hc_ok, hc, found_by_q = 0, True, [], {}
        for date, final in queries:
            q = f"hidden-city:{final}:{date}"
            if not sweep_due(state, q, HIDDEN_CITY_EVERY_H, now):
                continue
            if time.monotonic() - t0 > SWEEP_START_BY_S:
                status["hidden-city"] = "skipped (time budget)"
                break
            hc_ran += 1
            desc = ["api", date, ORIGIN, final, {"max_stops": 1, "connecting_airports": {"include": [DEST]}}, "hidden-city"]
            try:
                found = [o for o in refetch_rows(desc, fetch) if o["price"] is not None and time_ok(o, now)]
                hc += found
                found_by_q[q] = found
                obs[q] = {"best": min((o["price"] for o in found), default=None), "at": now.isoformat(timespec="minutes")}
                complete_reads.append(desc)
                status[q] = "ok"
                mark_sweep(state, q, True, now)
            except Exception as e:  # noqa: BLE001
                hc_ok = False
                status[q] = f"FAIL {e}"
                obs.pop(q, None)  # no stale result may count towards re-arming
                mark_sweep(state, q, False, now)
        if hc_ran:
            offers += hc
            status["hidden-city"] = f"{'ok' if hc_ok else 'partial'}, {hc_ran} queries, {len(hc)} found"
            for date, final in queries:
                q = f"hidden-city:{final}:{date}"
                fail_at = state.get("sweeps", {}).get(q, {}).get("fail_at")
                if q in obs and fail_at and parse_iso(obs[q]["at"]) < parse_iso(fail_at):
                    obs.pop(q)
            all_seen = all(f"hidden-city:{f}:{d}" in obs for d, f in queries)
            ref = min((v["best"] for v in obs.values() if v.get("best") is not None), default=None)
            if alert("hidden-city", hc, coverage_ok=hc_ok and all_seen, ref_best=ref):
                for q, found in found_by_q.items():  # owed: re-run only the queries that found a target fare
                    if any(o["price"] <= THRESHOLD for o in found):
                        state.get("sweeps", {}).pop(q, None)
    except Exception as e:  # noqa: BLE001 - never lose state or the run record to a bug
        import traceback
        traceback.print_exc()
        errors.append(f"crashed: {e!r}")

    offers.sort(key=lambda o: o["price"])

    # 6. Health: email once on the 3rd failure in a row of anything we depend on, and on recovery
    health = state.setdefault("health", {})
    watched = {k: v for k, v in status.items()  # hidden-city per query, so one success can't mask another
               if k == "self-transfer" or k.startswith(("google:", "cleartrip:", "confirm:", "hidden-city:", "card-offer:"))}
    watched["coverage"] = "FAIL " + "; ".join(errors) if errors else "ok"
    for k, v in watched.items():
        if v.startswith("skipped"):
            continue
        h = health.setdefault(k, {"fails": 0, "alerted": False})
        if v.startswith(("FAIL", "partial")):
            h["fails"] += 1
            h["last_error"] = v[:300]
            if h["fails"] >= FAIL_ALERT_AFTER and not h["alerted"]:
                try:
                    send(f"⚠️ flight-watch: {k} failing ({h['fails']} runs in a row)",
                         f"{k}: {v}\n\nThe watcher keeps running; this part is not being read fully.\n"
                         "Runs: https://github.com/singhvi-keerthan/flight-watch/actions")
                    h["alerted"] = True
                except Exception as e:  # noqa: BLE001
                    errors.append(f"health email failed: {e!r}")
        else:
            if h["alerted"]:
                try:
                    send(f"✅ flight-watch: {k} working again", f"{k}: {v}")
                except Exception as e:  # noqa: BLE001
                    errors.append(f"recovery email failed: {e!r}")
                    continue
            h.update(fails=0, alerted=False)

    record = {
        "ts": now.isoformat(timespec="minutes"), "status": status, "credits": getattr(fc, "credits", None),
        "seconds": round(time.monotonic() - t0),
        "best": {k: next((slim(o) for o in offers if o["kind"] == k), None) for k in KIND_LABEL},
        "top": [slim(o) for o in offers[:5]], "unpriced": [slim(o) for o in unpriced],
    }
    save_state(state)
    append_history(record)
    print(json.dumps(record, indent=1, ensure_ascii=False))
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


def main() -> int:
    if os.environ.get("TEST_EMAIL"):
        send_email("✈️ flight-watch is live (test)", "Test email from the BLR→UDR fare watcher. "
                   f"Real alerts come when the fare is ₹{THRESHOLD:,} or less for 2.")
        return 0
    return run(Live(Firecrawl(os.environ["FIRECRAWL_API_KEY"])))


if __name__ == "__main__":
    sys.exit(main())
