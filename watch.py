#!/usr/bin/env python3
"""flight-watch: one-trip fare watcher, BLR -> UDR, 2 adults. README.md has the rules and the why.

Sources (all through Firecrawl, so no search ever runs from Keerthan's browser or account):
  google      Google Flights full list ("View more flights" clicked), 1 credit per date
  api         Firecrawl's structured Google Flights provider (first page only), 5 credits;
              fallback when `google` fails, and the hidden-city search
  cleartrip   Cleartrip results, 1 credit per load; only to price itineraries Google lists
              without a price (Air India)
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
THRESHOLD = 17_000          # "8.5k" per person, for 2 people

# My calls (logged in README.md)
HUBS = ["BOM", "DEL"]
MIN_SELF_TRANSFER_MIN = 180
HIDDEN_CITY_DESTS = ["DEL", "BOM", "JAI"]
SELF_TRANSFER_EVERY_H = 11
HIDDEN_CITY_EVERY_H = 156   # 6.5 days
FAIL_ALERT_AFTER = 3
MAX_CONFIRM_TRIES = 3

CITY = {"BLR": "Bengaluru", "UDR": "Udaipur"}
FIRECRAWL = "https://api.firecrawl.dev/v2/scrape"
KIND_LABEL = {
    "through": "one ticket",
    "self-transfer": "2 separate tickets",
    "hidden-city": "hidden-city ticket",
}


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
    return re.split(r",| and ", airline)[0].strip()


def key(o: dict) -> str:
    return f"{primary_airline(o['airline'])}|{o['dep']}|{o['arr']}"


def parse_iso(s: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=IST)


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


def parse_google_label(label: str, search_date: str, origin: str, dest: str, link: str) -> dict | None:
    s = re.sub(r"[\u202f\u00a0]", " ", label).strip()
    m = G_RE.match(s)
    if not m:
        return None
    price, stops_txt, nstops, airline, _, dep_t, dep_d, _, arr_t, arr_d, dur, rest = m.groups()
    lays = LAY_RE.findall(rest)
    return {
        "source": "google", "kind": "through",
        "price": int(price.replace(",", "")) if price else None,
        "airline": airline.strip(),
        "flights": None,
        "dep": _g_dt(dep_d, dep_t, search_date).isoformat(),
        "arr": _g_dt(arr_d, arr_t, search_date).isoformat(),
        "dur": dur_min(dur),
        "stops": 0 if stops_txt == "Nonstop" else int(nstops),
        "via": [c.strip() for _, _, c in lays],
        "lay": [dur_min(d) for d, _, _ in lays],
        "origin": origin, "dest": dest, "link": link,
        "refetch": ["google", search_date, origin, dest],
    }


_AIRLINES = r"(IndiGo|Air India Express|Air India|SpiceJet|Akasa Air|Alliance Air|Star Air|Fly91)"
_DUR = r"(\d+h(?: \d+m)?|\d+m)"
CT_A = re.compile(  # "IndiGo / 6E 5205, 6E 6794 / 03:15 / Bengaluru / 5h 30m / 1 stop at BOM / 08:45 / Udaipur / ₹10,652 / /adult"
    _AIRLINES + r"\n((?:[0-9A-Z]{2} \d+)(?:, [0-9A-Z]{2} \d+)*)\n(\d\d:\d\d)\n{o}\n" + _DUR +
    r"\n(Non stop|\d stops?(?: at [A-Z]{3}(?:, [A-Z]{3})*)?)\n(\d\d:\d\d)\n(?:\+\d days?\n)?{d}\n₹([\d,]+)\n/adult", )
CT_B = re.compile(  # "Air India / AI-2802 / 21:00 / 10h 50m / 1 stop / 07:50 / ₹10,329 / /Adult"
    _AIRLINES + r"\n([0-9A-Z]{2}-\d+)\n(\d\d:\d\d)\n" + _DUR +
    r"\n(Non stop|\d stops?)\n(\d\d:\d\d)\n(?:\+\d days?\n)?₹([\d,]+)\n/adult", re.I)


def parse_cleartrip(text: str, date: str, origin: str = ORIGIN, dest: str = DEST, link: str = "") -> list[dict]:
    t = "\n".join(line.strip() for line in text.split("\n") if line.strip())
    pat_a = re.compile(CT_A.pattern.replace("{o}", re.escape(CITY[origin])).replace("{d}", re.escape(CITY[dest])), re.I)
    out, seen = [], set()
    for m in pat_a.finditer(t):
        airline, fl, dep, dur, stops, arr, price = m.groups()
        out.append((airline, [f.replace(" ", "") for f in fl.split(", ")], dep, dur, stops, arr, price))
    for m in CT_B.finditer(t):
        airline, fl, dep, dur, stops, arr, price = m.groups()
        out.append((airline, [fl.replace("-", "")], dep, dur, stops, arr, price))
    offers = []
    for airline, fl, dep, dur, stops, arr, price in out:
        d0 = dt.datetime.fromisoformat(f"{date}T{dep}").replace(tzinfo=IST)
        minutes = dur_min(dur)
        a = d0 + dt.timedelta(minutes=minutes)
        if a.strftime("%H:%M") != arr:  # card arrival must match departure + duration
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
            "stops": 0 if stops.lower() == "non stop" else int(stops[0]),
            "via": via, "lay": [], "origin": origin, "dest": dest, "link": link or cleartrip_url(date, origin, dest),
        })
    return offers


def offers_from_api(data: dict, kind: str = "through") -> list[dict]:
    """Structured provider rows -> offers. kind='hidden-city' keeps only tickets whose FIRST
    segment is ORIGIN->DEST, and treats that segment as the trip."""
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
            dep, arr, dur, stops = s0["departure_local"], s0["arrival_local"], s0["duration_minutes"], 0
            via = []
        else:
            dep, arr, dur = segs[0]["departure_local"], segs[-1]["arrival_local"], f["duration_minutes"]
            stops, via = f.get("stops", len(segs) - 1), [s["destination"] for s in segs[:-1]]
        out.append({
            "source": "api", "kind": kind, "price": int(price) if price is not None else None,
            "airline": ", ".join(dict.fromkeys(s.get("airline_name") or s.get("airline") for s in segs)),
            "flights": [f"{s['airline']}{s['flight_number']}" for s in segs],
            "dep": parse_iso(dep).isoformat(), "arr": parse_iso(arr).isoformat(), "dur": dur,
            "stops": stops, "via": via, "lay": [], "origin": segs[0]["origin"], "dest": segs[-1]["destination"],
            "link": data.get("search_url", ""),
        })
    return out


# ---------------------------------------------------------------- rules
def time_ok(o: dict, now: dt.datetime) -> bool:
    """Keerthan's window, stop and duration rules, ignoring price."""
    dep = parse_iso(o["dep"])
    return (WIN_START <= dep <= WIN_END and dep > now
            and o["stops"] <= MAX_STOPS and o["dur"] <= MAX_TOTAL_MIN)


def dedupe(offers: list[dict]) -> list[dict]:
    """Same itinerary seen in both date searches (or twice in one) -> keep the lowest real price."""
    best: dict[str, dict] = {}
    for o in offers:
        k = key(o)
        cur = best.get(k)
        if cur is None or (o["price"] is not None and (cur["price"] is None or o["price"] < cur["price"])):
            best[k] = o
    return list(best.values())


def slot_of(o: dict) -> str:
    h = parse_iso(o["dep"]).hour
    return ["12 AM - 8 AM", "8 AM - 12 PM", "12 PM - 4 PM", "4 PM - 8 PM", "8 PM - 12 AM"][
        0 if h < 8 else 1 if h < 12 else 2 if h < 16 else 3 if h < 20 else 4]


def _match_key(o: dict) -> str:
    """Airline group + times. Google says 'Air India Express and Air India' where Cleartrip says 'Air India'."""
    return f"{primary_airline(o['airline']).replace(' Express', '')}|{o['dep']}|{o['arr']}"


def fill_prices(unpriced: list[dict], ct_offers: list[dict]) -> int:
    """Give Google's price-less itineraries the Cleartrip price for the same airline group + times."""
    by_key = {}
    for c in ct_offers:
        k = _match_key(c)
        if k not in by_key or c["price"] < by_key[k]["price"]:
            by_key[k] = c
    n = 0
    for o in unpriced:
        c = by_key.get(_match_key(o))
        if c:
            o.update(price=c["price"], source="cleartrip", flights=c["flights"], link=c["link"],
                     refetch=["cleartrip", o["dep"][:10], slot_of(o)])
            n += 1
    return n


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
            total = (b_arr - a_dep).total_seconds() / 60
            if gap < MIN_SELF_TRANSFER_MIN:
                continue
            o = {"source": "google", "kind": "self-transfer", "price": a["price"] + b["price"],
                 "airline": f"{a['airline']} + {b['airline']}", "flights": None,
                 "dep": a["dep"], "arr": b["arr"], "dur": int(total), "stops": 1, "via": [a["dest"]],
                 "lay": [int(gap)], "origin": a["origin"], "dest": b["dest"], "link": a["link"],
                 "legs": [a, b]}
            if time_ok(o, now):
                pairs.append(o)
    return pairs


def should_alert(st: dict, best_price: int | None) -> bool:
    """Ping when the price reaches the target; again only on a new low, or after it went back above."""
    if best_price is None or best_price > THRESHOLD:
        st["armed"] = True
        return False
    return st.get("armed", True) or (st.get("last") is not None and best_price < st["last"])


# ---------------------------------------------------------------- live fetching
class Firecrawl:
    def __init__(self, key: str):
        self.key, self.credits = key, 0

    def call(self, body: dict, timeout: int = 150) -> dict:
        last = "unknown"
        for attempt in range(2):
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
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                last = repr(e)[:300]
            time.sleep(8)
        raise RuntimeError(f"Firecrawl failed twice: {last}")


G_CLICK = r"""(()=>{const els=[...document.querySelectorAll('*')].filter(e=>/^\s*View more flights\s*$/i.test(e.textContent||'')&&e.offsetParent!==null);if(!els.length)return 'none';const t=els[els.length-1];(t.closest('button,[role=button],[jsaction]')||t).click();return 'clicked'})()"""
G_GRAB = r"""(()=>{const s=[],seen=new Set();document.querySelectorAll('[aria-label]').forEach(e=>{const a=e.getAttribute('aria-label');if(/Leaves .* and arrives .*Select flight\s*$/.test(a)&&!seen.has(a)){seen.add(a);s.push(a)}});const b=document.body.innerText;return JSON.stringify({results:(b.match(/(\d+) results? returned/)||[])[1]||null,none:/No results returned/.test(b),oops:/something went wrong/i.test(b),labels:s})})()"""
CT_CLICK = r"""(()=>{const w=%s;const el=[...document.querySelectorAll('*')].find(e=>e.children.length===0&&(e.textContent||'').trim()===w);if(!el)return 'missing';(el.closest('label,[role=checkbox],button,li,div')||el).click();return 'ok'})()"""


class Live:
    def __init__(self, fc: Firecrawl):
        self.fc = fc

    def google(self, date: str, origin: str, dest: str, max_stops: int | None = None):
        url = google_url(date, origin, dest, max_stops)
        body = {"url": url, "formats": ["links"], "onlyMainContent": True, "maxAge": 0,
                "location": {"country": "IN", "languages": ["en-IN"]},
                "actions": [{"type": "wait", "milliseconds": 9000},
                            {"type": "executeJavascript", "script": G_CLICK},
                            {"type": "wait", "milliseconds": 7000},
                            {"type": "executeJavascript", "script": G_GRAB}]}
        last = ""
        for attempt in range(3):  # Google intermittently serves "Oops, something went wrong"
            if attempt:
                time.sleep(10)
            js = (self.fc.call(body).get("actions") or {}).get("javascriptReturns") or []
            if len(js) < 2:
                last = "page scripts returned nothing"
                continue
            g = json.loads(js[-1]["value"])
            if g["oops"]:
                last = "Google: 'Oops, something went wrong'"
                continue
            if not g["labels"]:
                last = "Google listed no flights" if g["none"] else "no flight rows found (page changed?)"
                continue
            rows = [parse_google_label(lab, date, origin, dest, url) for lab in g["labels"]]
            good = [r for r in rows if r]
            if len(good) < len(rows) * 0.8:
                last = f"only {len(good)}/{len(rows)} rows parsed (label format changed?)"
                continue
            results = int(g["results"]) if g["results"] else None
            meta = {"rows": len(good), "results": results, "expanded": js[0]["value"] == "clicked"}
            if results and len(rows) < results:
                meta["partial"] = f"{len(rows)} of {results} rows"
            return good, meta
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
        offers = parse_cleartrip(text, date, link=url)
        if not m or not offers:
            raise RuntimeError("Cleartrip results not readable (blocked or page changed)")
        meta = {"shown": int(m.group(1)), "rows": len(offers)}
        if len(offers) < int(m.group(1)):
            meta["partial"] = f"{len(offers)} of {m.group(1)} cards read"
        return offers, meta


# ---------------------------------------------------------------- confirm, email
def confirm(o: dict, fetch) -> dict | None:
    """Re-read the offer at its source; return it with the fresh price, or None."""
    if o["kind"] == "self-transfer":
        fresh = [confirm(leg, fetch) for leg in o["legs"]]
        if all(fresh):
            return {**o, "price": fresh[0]["price"] + fresh[1]["price"], "legs": fresh}
        return None
    if o["kind"] == "hidden-city":
        d = fetch.api(o["dep"][:10], ORIGIN, o["final_dest"], max_stops=1,
                      connecting_airports={"include": [DEST]})
        rows = offers_from_api(d, "hidden-city")
    elif o.get("refetch", [None])[0] == "cleartrip":
        rows, _ = fetch.cleartrip(o["refetch"][1], o["refetch"][2])
    elif o.get("refetch", [None])[0] == "google":
        _, date, origin, dest = o["refetch"]
        rows, _ = fetch.google(date, origin, dest, MAX_STOPS if (origin, dest) == (ORIGIN, DEST) else None)
    else:  # api fallback row
        d = fetch.api(o["dep"][:10], o["origin"], o["dest"], max_stops=MAX_STOPS)
        rows = offers_from_api(d)
    match = [r for r in rows if _match_key(r) == _match_key(o) and r["price"] is not None]
    if not match:
        return None
    r = min(match, key=lambda x: x["price"])
    return {**o, "price": r["price"], "seen": now_ist().isoformat(timespec="minutes")}


def describe(o: dict) -> str:
    dep, arr = parse_iso(o["dep"]), parse_iso(o["arr"])
    via = f"1 stop, {fmt_dur(o['lay'][0]) + ' at ' if o['lay'] else 'via '}{', '.join(o['via'])}" if o["stops"] else "nonstop"
    fl = f" ({' + '.join(o['flights'])})" if o.get("flights") else ""
    return (f"{o['airline']}{fl}: {dep:%a %d %b %H:%M} -> {arr:%a %d %b %H:%M} "
            f"({fmt_dur(o['dur'])}, {via})")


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
        "Seen twice: once in the regular check, once again just now.", "",
        "  " + describe(o),
        f"  ₹{o['price']:,} for {ADULTS} adults, seen on {o['source']} at {o.get('seen', '')} IST",
    ]
    if o["kind"] in CAVEATS:
        lines += ["", "  " + CAVEATS[o["kind"]].format(final=o.get("final_dest", ""))]
    if o["kind"] == "self-transfer":
        lines += ["", "  Leg prices: " + "; ".join(f"{describe(leg)} ₹{leg['price']:,}" for leg in o["legs"])]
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
        lines += ["", "Other options in your window right now:"] + [
            f"  ₹{x['price']:,}  {describe(x)}  [{KIND_LABEL[x['kind']]}, {x['source']}]" for x in others[:5]]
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


def save(state: dict, record: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "state.json").write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    with open(DATA / "history.jsonl", "a") as f:
        f.write(json.dumps(record, separators=(",", ":")) + "\n")


def due(state: dict, name: str, every_h: float, now: dt.datetime) -> bool:
    last = state.get("last_sweep", {}).get(name)
    return last is None or (now - parse_iso(last)).total_seconds() >= every_h * 3600


def slim(o: dict) -> dict:
    return {k: o.get(k) for k in ("kind", "source", "price", "airline", "flights", "dep", "arr", "dur", "via")}


# ---------------------------------------------------------------- run
def run(fetch, now: dt.datetime | None = None, send=send_email) -> int:
    now = now or now_ist()
    if now > WIN_END:
        print(f"Trip window ended {WIN_END:%d %b %H:%M} IST; nothing to check. Disable the workflow.")
        return 0
    state = load_state()
    status: dict[str, str] = {}
    errors: list[str] = []

    # 1. Main check: Google full list for both dates (fallback: structured first page)
    rows: list[dict] = []
    for date in DATES:
        try:
            got, meta = fetch.google(date, ORIGIN, DEST, MAX_STOPS)
            rows += got
            status[f"google:{date}"] = "ok" + (f" ({meta['partial']})" if meta.get("partial") else "")
        except Exception as e:  # noqa: BLE001 - every failure is reported, none is fatal
            status[f"google:{date}"] = f"FAIL {e}"
            try:
                rows += offers_from_api(fetch.api(date, ORIGIN, DEST, max_stops=MAX_STOPS))
                status[f"api:{date}"] = "ok (fallback: first page only)"
            except Exception as e2:  # noqa: BLE001
                status[f"api:{date}"] = f"FAIL {e2}"
                errors.append(f"No fares at all for {date}: google: {e}; fallback: {e2}")
    in_window = [o for o in dedupe(rows) if time_ok(o, now)]

    # 2. Price what Google can't (Air India) from Cleartrip, one load per date + take-off slot
    unpriced = [o for o in in_window if o["price"] is None]
    for date, slot in sorted({(o["dep"][:10], slot_of(o)) for o in unpriced}):
        try:
            ct, meta = fetch.cleartrip(date, slot)
            n = fill_prices([o for o in unpriced if o["dep"][:10] == date and slot_of(o) == slot], ct)
            status[f"cleartrip:{date}:{slot}"] = f"ok, priced {n}" + (f" ({meta['partial']})" if meta.get("partial") else "")
        except Exception as e:  # noqa: BLE001
            status[f"cleartrip:{date}:{slot}"] = f"FAIL {e}"
    unpriced = [o for o in in_window if o["price"] is None]
    offers = [o for o in in_window if o["price"] is not None]

    # 3. Grey area: self-transfer (2 separate tickets), twice a day
    if due(state, "self-transfer", SELF_TRANSFER_EVERY_H, now):
        firsts, seconds, ok = [], [], True
        for date in DATES:
            for hub in HUBS:
                for o, d, bucket in ((ORIGIN, hub, firsts), (hub, DEST, seconds)):
                    try:
                        got, _ = fetch.google(date, o, d)
                        bucket += got
                    except Exception as e:  # noqa: BLE001
                        try:  # nonstop legs fit on the structured provider's first page
                            bucket += offers_from_api(fetch.api(date, o, d, max_stops=0))
                            status[f"self-transfer:{o}-{d}:{date}"] = f"google failed ({e}); api fallback ok"
                        except Exception as e2:  # noqa: BLE001
                            ok = False
                            status[f"self-transfer:{o}-{d}:{date}"] = f"FAIL {e}; fallback: {e2}"
        offers += pair_self_transfer(firsts, seconds, now)
        status["self-transfer"] = "ok" if ok else "partial"
        if ok:
            state.setdefault("last_sweep", {})["self-transfer"] = now.isoformat(timespec="minutes")

    # 4. Grey area: hidden-city (BLR -> X with a stop at UDR), weekly
    if due(state, "hidden-city", HIDDEN_CITY_EVERY_H, now):
        found, ok = 0, True
        for date in DATES:
            for final in HIDDEN_CITY_DESTS:
                try:
                    d = fetch.api(date, ORIGIN, final, max_stops=1, connecting_airports={"include": [DEST]})
                    for o in offers_from_api(d, "hidden-city"):
                        o["final_dest"] = final
                        if o["price"] is not None and time_ok(o, now):
                            offers.append(o)
                            found += 1
                except Exception as e:  # noqa: BLE001
                    ok = False
                    status[f"hidden-city:{final}:{date}"] = f"FAIL {e}"
        status["hidden-city"] = f"{'ok' if ok else 'partial'}, {found} found"
        if ok:
            state.setdefault("last_sweep", {})["hidden-city"] = now.isoformat(timespec="minutes")

    offers.sort(key=lambda o: o["price"])

    # 5. Alerts, one track per kind of ticket
    sent_any = False
    for kind in KIND_LABEL:
        mine = [o for o in offers if o["kind"] == kind]
        if kind != "through" and kind not in [k.split(":")[0] for k in status]:
            continue  # sweep didn't run this time; leave its alert state alone
        st = state.setdefault("alerts", {}).setdefault(kind, {"armed": True, "last": None})
        best = mine[0]["price"] if mine else None
        if not should_alert(st, best):
            continue
        for cand in [o for o in mine if o["price"] <= THRESHOLD][:MAX_CONFIRM_TRIES]:
            try:
                fresh = confirm(cand, fetch)
            except Exception as e:  # noqa: BLE001
                status[f"confirm:{kind}"] = f"FAIL {e}"
                continue
            if fresh and fresh["price"] <= THRESHOLD:
                subj, body = alert_email(fresh, [o for o in offers if o is not cand], unpriced)
                try:
                    send(subj, body)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"alert email failed: {e!r}")
                    break
                st.update(armed=False, last=fresh["price"], at=now.isoformat(timespec="minutes"))
                status[f"alert:{kind}"] = f"sent ₹{fresh['price']:,}"
                sent_any = True
                break
        else:
            status.setdefault(f"alert:{kind}", "candidate not confirmed on re-check")

    # 6. Health: email once on the 3rd failure in a row of anything we depend on, and on recovery
    health = state.setdefault("health", {})
    watched = {k: v for k, v in status.items()
               if k in ("self-transfer", "hidden-city") or k.startswith(("google:", "cleartrip:"))}
    watched["coverage"] = "FAIL " + "; ".join(errors) if errors else "ok"
    for k, v in watched.items():
        h = health.setdefault(k, {"fails": 0, "alerted": False})
        if v.startswith("FAIL") or v.startswith("partial"):
            h["fails"] += 1
            h["last_error"] = v[:300]
            if h["fails"] >= FAIL_ALERT_AFTER and not h["alerted"]:
                try:
                    send(f"⚠️ flight-watch: {k} failing ({h['fails']} runs in a row)",
                         f"{k}: {v}\n\nThe watcher keeps running; this source is not being read.\n"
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
        "ts": now.isoformat(timespec="minutes"), "status": status, "credits": getattr(getattr(fetch, "fc", None), "credits", None),
        "best": {k: next((slim(o) for o in offers if o["kind"] == k), None) for k in KIND_LABEL},
        "top": [slim(o) for o in offers[:5]], "unpriced": [slim(o) for o in unpriced], "alert_sent": sent_any,
    }
    save(state, record)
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
