"""Every request the desk sends to Apple's App Store endpoints, paced and
cached in desk.sqlite.

These are the endpoints the App Store app and iTunes use. They are not an
official, documented API: they can change or break without notice.

Rules (shared with other tools on this machine, so be gentle):
- at least GAP seconds between any two requests, across processes;
- a 429 or 403 stops that source for 30 minutes;
- at most `budget` requests per rolling 24 hours (ASO_DESK_BUDGET, default
  1000), except the daily batched app lookup (one request for every rival).
Answers are cached, so asking twice costs nothing.
"""

import fcntl
import hashlib
import json
import plistlib
import sqlite3
import threading
import time
from pathlib import Path

import requests

import config

HERE = Path(__file__).resolve().parent
DB = config.DATA_DIR / "desk.sqlite"
GAP = 3.0
COOLDOWN = 30 * 60
STORES = {r["code"]: r for r in json.loads((HERE / "stores.json").read_text())}  # every App Store storefront
UA = "AppStore/3.0 iOS/18.0 model/iPhone16,1 hwp/t8130 build/22A3354 (6; dt:290)"
DAY = 86400


def storefront(store):
    """X-Apple-Store-Front for a country code, iPhone. The US keeps its checked
    "143441-1,29"; elsewhere the language part is left out (with "-1" Apple's
    search answers 400 in other stores), so each store uses its own language."""
    found = STORES.get((store or "us").lower())
    if not found or not found["sf"]:
        raise ValueError(f"unknown App Store country: {store}")
    return "143441-1,29" if found["code"] == "us" else f"{found['sf']},29"


class Unavailable(Exception):
    """Apple is cooling down, or today's request budget is spent."""


_local = threading.local()


def db():
    """This thread's connection to desk.sqlite (one per thread, reused: opening
    one per call ran launchd's 256-file limit out)."""
    con = getattr(_local, "con", None)
    if con is None:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB, timeout=30)
        con.executescript("""
          create table if not exists req (ts real, source text, status int);
          create table if not exists cache (kind text, key text, ts real, body text, primary key (kind, key));
          create index if not exists req_ts on req (ts);
          create index if not exists req_source on req (source, status, ts);
        """)
        _local.con = con
    return con


BUDGET_RANGE = (10, 10000)  # at 3 s apart, 28,800 requests is the most a day can hold


def budget():
    """Requests allowed per rolling 24 hours: the one set in the app
    (POST /api/settings), else ASO_DESK_BUDGET, else 1000."""
    got = (cached_only("state", "settings") or {}).get("dailyBudget")
    return int(got) if got else config.budget()


def used(hours=24):
    with db() as con:
        return con.execute("select count(*) from req where ts > ?", (time.time() - hours * 3600,)).fetchone()[0]


def next_free():
    """When the next request fits the 24-hour budget again (epoch seconds), or None if it fits now."""
    with db() as con:
        ts = [r[0] for r in con.execute("select ts from req where ts > ? order by ts", (time.time() - DAY,))]
    if len(ts) < budget():
        return None
    return ts[len(ts) - budget()] + DAY


def paused_until():
    """{source: epoch} for sources Apple asked us to slow down on (403/429) in the last 30 minutes."""
    with db() as con:
        rows = con.execute("select source, max(ts) from req where status in (403, 429) and ts > ? group by source",
                           (time.time() - COOLDOWN,)).fetchall()
    return {s: t + COOLDOWN for s, t in rows}


def _paced_get(source, url, params, headers):
    if config.OFFLINE:
        raise Unavailable("offline mode (ASO_DESK_OFFLINE=1)")
    with open(config.DATA_DIR / ".apple.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one request at a time across processes
        now = time.time()
        with db() as con:
            blocked = con.execute("select max(ts) from req where source=? and status in (403, 429)", (source,)).fetchone()[0]
            count = con.execute("select count(*) from req where ts > ?", (now - DAY,)).fetchone()[0]
            last = con.execute("select max(ts) from req").fetchone()[0] or 0
        if blocked and now - blocked < COOLDOWN:
            raise Unavailable(f"Apple asked us to slow down; {source} paused until "
                              f"{time.strftime('%H:%M', time.localtime(blocked + COOLDOWN))}")
        if count >= budget() and source != "lookup":  # lookups are one batched request a day; never starve them
            raise Unavailable(f"daily budget of {budget()} Apple requests is spent")
        if now - last < GAP:
            time.sleep(GAP - (now - last))
        try:
            r = requests.get(url, params=params, headers=headers, timeout=20)
            status = r.status_code
        except requests.RequestException:
            r, status = None, 0
        with db() as con:
            con.execute("insert into req values (?,?,?)", (time.time(), source, status))
    if status in (403, 429):
        raise Unavailable(f"Apple answered {status}; {source} paused for 30 minutes")
    if r is None or status != 200:
        raise Unavailable(f"{source} failed (HTTP {status})")
    return r


def _cached(kind, key, max_age, fetch, stale_ok=True):
    with db() as con:
        row = con.execute("select ts, body from cache where kind=? and key=?", (kind, key)).fetchone()
    if row and time.time() - row[0] < max_age:
        return json.loads(row[1])
    try:
        body = fetch()
    except Unavailable:
        if row and stale_ok:  # stale beats nothing
            return json.loads(row[1])
        raise
    with db() as con:
        con.execute("insert or replace into cache values (?,?,?,?)", (kind, key, time.time(), json.dumps(body)))
    return body


def cached_many(kind, keys):
    """{key: body} for the keys the cache has, in one query."""
    keys, out = list(keys), {}
    with db() as con:
        for k in range(0, len(keys), 500):
            part = keys[k:k + 500]
            for key, body in con.execute(f"select key, body from cache where kind=? and key in ({','.join('?' * len(part))})",
                                         [kind, *part]):
                out[key] = json.loads(body)
    return out


def cached_only(kind, key):
    with db() as con:
        row = con.execute("select body from cache where kind=? and key=?", (kind, key)).fetchone()
    return json.loads(row[0]) if row else None


def hints(prefix, store="us", max_age=30 * DAY):
    """App Store autocomplete for a prefix, in Apple's order."""
    prefix = prefix.lower()

    def fetch():
        r = _paced_get("hints", "https://search.itunes.apple.com/WebObjects/MZSearchHints.woa/wa/hints",
                       {"clientApplication": "Software", "term": prefix},
                       {"X-Apple-Store-Front": storefront(store), "User-Agent": UA})
        return [h["term"].lower() for h in plistlib.loads(r.content).get("hints", []) if h.get("term")]
    return _cached("hints", f"{store}|{prefix}", max_age, fetch)


def search(term, store="us", max_age=7 * DAY, stale_ok=True):
    """{"ids": every app id for a search in the App Store app's own order (up
    to ~250), "top": name, subtitle and rating count of the first 8}.
    This is the App Store app's own search endpoint: the iTunes Search API's
    order is wrong past the first few apps (checked 2026-12-12 on one keyword:
    iTunes said #29; the App Store app and its web page said #47)."""
    term = " ".join(term.lower().split())

    def fetch():
        r = _paced_get("search", "https://search.itunes.apple.com/WebObjects/MZStore.woa/wa/search",
                       {"clientApplication": "Software", "media": "software", "term": term},
                       {"X-Apple-Store-Front": storefront(store), "User-Agent": UA})
        d = r.json()
        bubbles = d.get("pageData", {}).get("bubbles", [])
        res = bubbles[0].get("results", []) if bubbles else []
        ids = [int(x["id"]) for x in res if x.get("entity", "software") == "software"]
        lock = d.get("storePlatformData", {}).get("native-search-lockup", {}).get("results", {})
        top = [{"id": int(k), "name": v.get("name"), "subtitle": v.get("subtitle"),
                "ratings": (v.get("userRating") or {}).get("ratingCount"), "seller": v.get("artistName")}
               for k, v in lock.items()]
        top.sort(key=lambda x: ids.index(x["id"]) if x["id"] in ids else 999)
        return {"ids": ids, "top": top}
    return _cached("search2", f"{store}|{term}", max_age, fetch, stale_ok)


def lookup(ids, store="us", max_age=DAY, source="lookup"):
    """iTunes lookup for app ids: name, ratings, dates, seller (ratings are per
    country). One request per 100 new ids. source "lookup" may pass the daily
    budget (one batched request a day); any other source, e.g. "lookup-more" for
    the ranking sheet, stops at the budget like every other request."""
    ids = list(dict.fromkeys(int(i) for i in ids))
    out, missing = {}, []
    for i in ids:
        hit = cached_only("app", f"{store}|{i}")
        if hit is not None and time.time() - hit.get("_ts", 0) < max_age:
            out[i] = hit
        else:
            missing.append(i)
    for k in range(0, len(missing), 100):
        chunk = missing[k:k + 100]
        try:
            r = _paced_get(source, "https://itunes.apple.com/lookup",
                           {"id": ",".join(map(str, chunk)), "country": store, "entity": "software"}, {})
            got = {x["trackId"]: x for x in r.json().get("results", []) if "trackId" in x}
        except Unavailable:
            got = {}
            for i in chunk:  # fall back to stale copies
                hit = cached_only("app", f"{store}|{i}")
                if hit:
                    out[i] = hit
            if not out:
                raise
        with db() as con:
            for i, x in got.items():
                keep = {k2: x.get(k2) for k2 in ("trackId", "trackName", "sellerName", "averageUserRating",
                                                   "userRatingCount", "currentVersionReleaseDate", "releaseDate",
                                                   "version", "primaryGenreName", "artworkUrl100", "price",
                                                   "bundleId", "trackViewUrl", "releaseNotes", "formattedPrice",
                                                   "currency", "artworkUrl512")}
                shots = x.get("screenshotUrls") or []
                keep["screenshotsHash"] = hashlib.sha256("\n".join(shots).encode()).hexdigest()[:16] if shots else None
                keep["_ts"] = time.time()
                con.execute("insert or replace into cache values ('app',?,?,?)", (f"{store}|{i}", time.time(), json.dumps(keep)))
                out[i] = keep
    return [out[i] for i in ids if i in out]
