"""The ASO desk: apps, keywords, rivals, daily App Store reads, popularity,
difficulty, suggestions, idea scans and a plan per app. server.py serves it
as a web app; ../mcp_server.py gives AI agents the same functions.

Everything lives in desk.sqlite. Facts and estimates stay apart everywhere:
- popularity "apple": Apple Ads' own number, with its date: read for any
  keyword through the desk's Apple Ads web sign-in (apple_ads_auth.py; daily
  for tracked keywords, suggestions and idea-scan terms, at once for new ones),
  plus the keyword suggestions the Apple Ads API gives for your apps and rivals
  (optional, through the `asc` CLI).
- popularity "apple-weekly": Apple's weekly top-searches list (official, but a
  coarser scale; adjusted with a fitted line, error measured).
- popularity "estimate": our guess from App Store autocomplete, error measured.
- difficulty: always ours, from the top 10 apps' ratings and names.
- rank: the position in the App Store app's own search order, read once a day
  per (keyword, store). One read gives our rank and every rival's.
Error sizes come from model.json.
"""

import datetime as dt
import json
import math
import re
import statistics as st
import shutil
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import apple
import apple_ads_auth
import config
import signals

HERE = Path(__file__).resolve().parent

STOP = set("a an and the for of to in on with my your by at from is it its or app apps free best new top "
           "pro lite plus & - + : |".split())
# Words too general to make a suggestion relevant on their own.
GENERIC = STOP | set("tracker track tracking counter log logger planner plan journal diary notes note timer "
                     "calculator ai daily simple easy list maker book guide scanner scan analysis test quiz "
                     "game games widget widgets reminder reminders tool tools online now today day days "
                     "check checker helper assistant coach care life time".split())

SCHEMA = """
create table if not exists apps (id text primary key, name text, seller text, icon text, added text);
create table if not exists keywords (app_id text, term text, store text, added text, primary key (app_id, term, store));
create table if not exists rivals (app_id text, rival_id text, name text, primary key (app_id, rival_id));
create table if not exists reads (term text, store text, day text, ts real, ids text, primary key (term, store, day));
create table if not exists ads_pop (term text, store text, value int, ts real, primary key (term, store));
create table if not exists weekly (term text, store text, week text, value int, primary key (term, store, week));
create table if not exists niches (name text primary key, added text);
create table if not exists snapshot (day text, app_id text, body text, primary key (day, app_id));
create table if not exists rival_changes (day text, app_id text, type text, old text, new text,
  keyword text not null default '', store text not null default '', primary key (day, app_id, type, keyword, store));
create index if not exists snapshot_app on snapshot (app_id, day);
-- dated points imported from other tools (source "astro"): kind rank, popularity, difficulty,
-- rating_count, rating_avg. app_id '' = not about one app (popularity, difficulty); term '' = not about a keyword.
create table if not exists history (app_id text, term text, store text, day text, kind text, value real, source text,
  primary key (app_id, term, store, day, kind, source));
-- folders, tags and keyword lists brought from other tools (kind folder, tag, list)
create table if not exists item_groups (source text, kind text, name text, app_id text, term text, store text,
  primary key (source, kind, name, app_id, term, store));
create index if not exists rival_changes_app on rival_changes (app_id, day);
-- suggested rivals the person dismissed (or stopped tracking), per app
create table if not exists rival_dismissed (app_id text, rival_id text, day text, primary key (app_id, rival_id));
create table if not exists rival_auto (app_id text, rival_id text, day text, primary key (app_id, rival_id));
create table if not exists rival_stopped (app_id text, rival_id text, day text, primary key (app_id, rival_id));
"""
_ready = False


def db():
    global _ready
    con = apple.db()
    if not _ready:
        con.execute("pragma journal_mode=wal")
        con.executescript(SCHEMA)
        _ready = True
    return con


def norm(t):
    return signals.norm(t)


def words(t):
    return [w for w in norm(t).split() if w]


def today():
    return dt.date.today().isoformat()


def store_ok(store):
    store = (store or "us").lower()
    apple.storefront(store)  # raises on an unknown country
    return store


def state(key, value=None):
    """Small persistent facts (last nightly run and so on)."""
    with db() as con:
        if value is None:
            row = con.execute("select body from cache where kind='state' and key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None
        con.execute("insert or replace into cache values ('state',?,?,?)", (key, time.time(), json.dumps(value)))
        return value


# ── Apps, keywords, rivals, niches ───────────────────────────────────────

def _app_id(app_id):
    m = re.search(r"(\d{6,})", str(app_id))
    if not m:
        raise ValueError(f"not an App Store app id: {app_id}")
    return m.group(1)


def list_apps():
    with db() as con:
        apps = con.execute("select id, name, seller, icon, added from apps order by added, rowid").fetchall()
        out = []
        for i, name, seller, icon, added in apps:
            n = con.execute("select count(*) from keywords where app_id=?", (i,)).fetchone()[0]
            r = con.execute("select count(*) from rivals where app_id=?", (i,)).fetchone()[0]
            out.append({"appId": i, "name": name, "developer": seller, "icon": icon, "keywordCount": n, "rivals": r})
    return out


def app_info(app_id):
    with db() as con:
        row = con.execute("select id, name, seller, icon from apps where id=?", (str(app_id),)).fetchone()
    if not row:
        raise KeyError(f"app {app_id} is not tracked")
    return {"appId": row[0], "name": row[1], "developer": row[2], "icon": row[3]}


def short_name(name):
    return re.split(r"\s*[:\-–|]\s*", name or "")[0].strip() or name


def add_app(app_id, store="us"):
    app_id = _app_id(app_id)
    found = apple.lookup([app_id], store_ok(store))
    if not found:
        raise ValueError(f"No App Store app {app_id} in the {store.upper()} store.")
    a = found[0]
    with db() as con:
        new = con.execute("select 1 from apps where id=?", (app_id,)).fetchone() is None
        con.execute("insert or replace into apps values (?,?,?,?,coalesce((select added from apps where id=?),?))",
                    (app_id, a["trackName"], a.get("sellerName"), a.get("artworkUrl100"), app_id, today()))
    return {"appId": app_id, "name": a["trackName"], "added": new}


def remove_app(app_id):
    with db() as con:
        for t in ("keywords", "rivals"):
            con.execute(f"delete from {t} where app_id=?", (str(app_id),))
        n = con.execute("delete from apps where id=?", (str(app_id),)).rowcount
    return {"removed": n}


def tracked(app_id, store=None):
    """[(term, store)] for an app."""
    q, args = "select term, store from keywords where app_id=?", [str(app_id)]
    if store:
        q, args = q + " and store=?", args + [store]
    with db() as con:
        return con.execute(q + " order by term", args).fetchall()


def _tracked_terms(app_id):
    return list(dict.fromkeys(t for t, _ in tracked(app_id)))


def all_pairs():
    with db() as con:
        return con.execute("select distinct term, store from keywords order by store, term").fetchall()


def add_keywords(app_id, keywords, store="us"):
    """Track keywords (no Apple requests here; fill() does those). Returns the new terms."""
    app_info(app_id)
    store = store_ok(store)
    terms = list(dict.fromkeys(norm(k) for k in keywords if norm(k)))
    with db() as con:
        for t in terms:
            con.execute("insert or ignore into keywords values (?,?,?,?)", (str(app_id), t, store, today()))
    return terms


def remove_keywords(app_id, keywords, store=None):
    terms = [norm(k) for k in keywords]
    n = 0
    with db() as con:
        for t in terms:
            if store:
                n += con.execute("delete from keywords where app_id=? and term=? and store=?", (str(app_id), t, store)).rowcount
            else:
                n += con.execute("delete from keywords where app_id=? and term=?", (str(app_id), t)).rowcount
    return n


def move_keyword(app_id, term, old, new):
    """Track a keyword in another store instead (keeps its added date)."""
    new = store_ok(new)
    with db() as con:
        con.execute("update or ignore keywords set store=? where app_id=? and term=? and store=?",
                    (new, str(app_id), norm(term), old))
        con.execute("delete from keywords where app_id=? and term=? and store=?", (str(app_id), norm(term), old))
    return new


def rivals(app_id):
    """Tracked rivals; "auto" when the daily run added it (auto-track direct rivals)."""
    with db() as con:
        return [{"appId": r, "name": n, "auto": bool(a)} for r, n, a in con.execute(
            "select r.rival_id, r.name, x.rival_id from rivals r left join rival_auto x"
            " on x.app_id=r.app_id and x.rival_id=r.rival_id where r.app_id=? order by r.rowid", (str(app_id),))]


def set_rivals(app_id, items):
    """Replace an app's rival list. items: [{"appId": "...", "name": "..."}]."""
    app_info(app_id)
    with db() as con:
        con.execute("delete from rivals where app_id=?", (str(app_id),))
        for r in items:
            con.execute("insert or replace into rivals values (?,?,?)",
                        (str(app_id), _app_id(r["appId"]), r.get("name") or ""))
    return {str(app_id): rivals(app_id)}


def add_rival(app_id, rival_id, name=None):
    rival_id = _app_id(rival_id)
    if not name:
        found = apple.lookup([rival_id])
        if not found:
            raise ValueError(f"No App Store app {rival_id} in the US store.")
        name = short_name(found[0]["trackName"])
    with db() as con:
        con.execute("insert or replace into rivals values (?,?,?)", (str(app_id), rival_id, name))
        con.execute("delete from rival_stopped where app_id=? and rival_id=?", (str(app_id), rival_id))
    return {"appId": rival_id, "name": name}


def remove_rival(app_id, rival_id):
    """Stop tracking a rival. It's remembered, so auto-track never adds it back."""
    with db() as con:
        con.execute("delete from rival_auto where app_id=? and rival_id=?", (str(app_id), str(rival_id)))
        n = con.execute("delete from rivals where app_id=? and rival_id=?", (str(app_id), str(rival_id))).rowcount
        if n:
            con.execute("insert or replace into rival_stopped values (?,?,?)", (str(app_id), str(rival_id), today()))
        return n


SUGGEST_TOP = 10  # only the apps people see: an app counts as beating you when it's in the top 10, above you


# Why a suggested rival is worth tracking, from the lookup cache (genre, ratings, last update).
KINDS = ("direct", "beatable", "big", "adjacent")  # display order
STALE_DAYS, WEAK_RATINGS, SIZE_X, TINY = 182, 100, 10, 5000


def _meta(app_id, store="us"):
    """An app's cached lookup (store, then US), else its newest snapshot. No request."""
    got = apple.cached_only("app", f"{store}|{app_id}") or apple.cached_only("app", f"us|{app_id}")
    if got:
        return got
    with db() as con:
        row = con.execute("select body from snapshot where app_id=? order by day desc limit 1", (str(app_id),)).fetchone()
    return json.loads(row[0]) if row else {}


def classify_rival(me, them, above, of):
    """("direct" | "beatable" | "big" | "adjacent", reason) for an app that ranks
    above yours on `above` of your `of` keywords; None when its details aren't cached."""
    if not them or them.get("userRatingCount") is None:
        return None, None
    r, mine = them["userRatingCount"] or 0, (me or {}).get("userRatingCount")
    upd = (them.get("currentVersionReleaseDate") or "")[:10]
    stale = upd and (dt.date.today() - dt.date.fromisoformat(upd)).days > STALE_DAYS
    same = bool(me and me.get("primaryGenreName") and me.get("primaryGenreName") == them.get("primaryGenreName"))
    kw = f"{above} keyword{'' if above == 1 else 's'}"
    if r < WEAK_RATINGS:
        return "beatable", f"{f'Only {r} rating' if r else 'No ratings yet'}{'s' if r > 1 else ''} · you can pass it"
    if stale:
        return "beatable", f"Not updated since {dt.date.fromisoformat(upd).strftime('%b %Y')} · you can pass it"
    similar = mine is not None and (r <= max(mine, 1) * SIZE_X and mine <= r * SIZE_X or (mine < TINY / SIZE_X and r < TINY))
    if mine is not None and not similar and r > mine:
        return "big", f"{_short_count(r)} ratings · learn from it; hard to beat"
    if same and similar and of and above / of >= 0.25:
        return "direct", f"Same niche · beats you on {above} of {of} · similar size"
    genre = them.get("primaryGenreName")
    where = ("Same category, smaller" if mine and r * SIZE_X < mine else "Same category") if same else \
        f"{genre} app" if genre else "Different niche"
    return "adjacent", f"{where} · overlaps on {kw}"


def _short_count(n):
    return f"{n / 1e6:.1f}M".replace(".0M", "M") if n >= 1e6 else f"{round(n / 1e3)}K" if n >= 1e3 else str(n)


def suggested_rivals(app_id, limit=8, store=None):
    """Apps that beat this app on its own keywords, most often first, from the
    App Store reads the desk already has (no request here). An app beats you on
    a keyword when, in the latest read, it's in the top SUGGEST_TOP and above
    you (or you're not in the list). Skips this app, your other apps, tracked
    rivals and dismissed ones. Names, icons and ratings come from the lookup
    cache; ids it has no copy of are listed in "missing" so the caller can
    queue one paced lookup for them.
    Each gets a kind (KINDS: direct rival, beatable, big player, adjacent) and a
    one-line reason; items are ordered by kind, then most often above you.
    {"items": [{"appId", "name", "icon", "seller", "ratings", "rating", "above", "keywords",
     "store", "kind", "reason"}], "of": keywords with a read, "missing": [app id], "dismissed": n}"""
    app_id = str(app_id)
    app_info(app_id)
    with db() as con:
        skip = {r[0] for r in con.execute("select id from apps")}
        skip |= {r[0] for r in con.execute("select rival_id from rivals where app_id=?", (app_id,))}
        dismissed = {r[0] for r in con.execute("select rival_id from rival_dismissed where app_id=?", (app_id,))}
    count, terms, stores, of = {}, {}, {}, 0
    for t, s in tracked(app_id, store):
        ids = latest_ids(t, s)
        if not ids:
            continue
        of += 1
        me = rank_in(ids, app_id)
        for x in ids[:SUGGEST_TOP if me is None else min(me - 1, SUGGEST_TOP)]:
            i = str(x)
            if i in skip or i in dismissed:
                continue
            count[i] = count.get(i, 0) + 1
            if t not in terms.setdefault(i, []):  # the same keyword in two countries is listed once
                terms[i].append(t)
            stores.setdefault(i, s)
    best = sorted(count, key=lambda i: (-count[i], i))[:limit * 2]
    me = _meta(app_id, store or "us")
    items, missing = [], []
    for i in best:
        a = apple.cached_only("app", f"{stores[i]}|{i}") or apple.cached_only("app", f"us|{i}")
        if not a:
            missing.append(i)
            a = {}
        kind, reason = classify_rival(me, a, count[i], of)
        items.append({"appId": i, "name": a.get("trackName"), "icon": a.get("artworkUrl100"),
                      "seller": a.get("sellerName"), "ratings": a.get("userRatingCount"),
                      "rating": a.get("averageUserRating"), "above": count[i], "keywords": terms[i][:5],
                      "store": stores[i], "kind": kind, "reason": reason})
    rank = {k: n for n, k in enumerate(KINDS)}
    items.sort(key=lambda x: (rank.get(x["kind"], len(KINDS)), -x["above"], x["appId"]))
    return {"items": items[:limit], "of": of, "missing": missing, "dismissed": len(dismissed)}


AUTO_CAP = 3  # auto-track fills an app's rivals up to this many


def auto_track_on():
    return (state("settings") or {}).get("autoTrackRivals", True)


def track_direct(app_id, cap=None, auto=False):
    """Track this app's "direct rival" suggestions. With cap, only until the app
    has that many rivals. Never an app you dismissed; with auto=True (the daily
    run) never one you stopped tracking either, and the ones added are recorded
    as auto-tracked. Returns [{"appId", "name"}]."""
    app_id = str(app_id)
    with db() as con:
        stopped = {r[0] for r in con.execute("select rival_id from rival_stopped where app_id=?", (app_id,))} if auto else set()
    room = None if cap is None else cap - len(rivals(app_id))
    added = []
    for x in suggested_rivals(app_id, limit=50)["items"]:
        if room is not None and len(added) >= room:
            break
        if x["kind"] != "direct" or x["appId"] in stopped or not x["name"]:
            continue
        add_rival(app_id, x["appId"], short_name(x["name"]))
        if auto:
            with db() as con:
                con.execute("insert or replace into rival_auto values (?,?,?)", (app_id, x["appId"], today()))
        added.append({"appId": x["appId"], "name": short_name(x["name"])})
    return added


def auto_track_all(log=print):
    """The daily run: auto-track direct rivals for every app (when the setting is on),
    and remember what it added so the web app can show it with an Undo."""
    if not auto_track_on():
        return {}
    got = {}
    for a in list_apps():
        added = track_direct(a["appId"], cap=AUTO_CAP, auto=True)
        if added:
            got[a["appId"]] = added
    if got:
        state("autoTracked", {"day": today(), "apps": got})
    log(f"auto-tracked rivals: {got or 'none'}")
    return got


def auto_notice(app_id):
    """Rivals the last daily run auto-tracked for this app and that are still tracked (the notice), or []."""
    st = state("autoTracked") or {}
    now = {r["appId"] for r in rivals(app_id) if r["auto"]}
    return [x for x in (st.get("apps") or {}).get(str(app_id), []) if x["appId"] in now]


def auto_notice_seen(app_id, undo=False):
    """Hide the notice; with undo, stop tracking those rivals too (and never auto-add them again)."""
    items = auto_notice(app_id)
    if undo:
        for x in items:
            remove_rival(app_id, x["appId"])
    st = dict(state("autoTracked") or {})
    apps = dict(st.get("apps") or {})
    apps.pop(str(app_id), None)
    state("autoTracked", {**st, "apps": apps})
    return {"undone" if undo else "seen": [x["appId"] for x in items]}


def dismiss_rival(app_id, rival_id):
    """Hide an app from this app's suggested rivals (kept until undismissed)."""
    with db() as con:
        con.execute("insert or replace into rival_dismissed values (?,?,?)", (str(app_id), _app_id(rival_id), today()))
    return {"dismissed": _app_id(rival_id)}


def undismiss_rival(app_id, rival_id):
    with db() as con:
        n = con.execute("delete from rival_dismissed where app_id=? and rival_id=?", (str(app_id), _app_id(rival_id))).rowcount
    return {"undismissed": n}


def prefs():
    """What the web app remembers for every device: pinned apps (None = the
    first five), the last apps opened, and each app's chosen country
    ({app id: store}; missing = all countries)."""
    got = state("prefs") or {}
    return {"pins": got.get("pins"), "recent": got.get("recent") or [], "country": got.get("country") or {}}


def save_prefs(body):
    got = dict(state("prefs") or {})
    for k, most in (("pins", 50), ("recent", 10)):
        if k in body:
            v = body[k]
            if v is None and k == "pins":
                got.pop(k, None)
                continue
            if not isinstance(v, list) or len(v) > most or not all(isinstance(x, (str, int)) for x in v):
                raise ValueError(f"{k} is a list of up to {most} app ids")
            got[k] = list(dict.fromkeys(_app_id(x) for x in v))
    if "country" in body:  # {app id: store | null}; null or "all" = all countries
        v = body["country"]
        if not isinstance(v, dict) or len(v) > 50:
            raise ValueError("country is {app id: country code or null}")
        cc = dict(got.get("country") or {})
        for a, s in v.items():
            if s in (None, "", "all"):
                cc.pop(_app_id(a), None)
            elif not isinstance(s, str):
                raise ValueError("country is {app id: country code or null}")
            else:
                cc[_app_id(a)] = store_ok(s)
        got["country"] = cc
    state("prefs", got)
    return prefs()


def niches():
    with db() as con:
        return [r[0] for r in con.execute("select name from niches order by added, rowid")]


def add_niche(name):
    name = norm(name)
    with db() as con:
        con.execute("insert or ignore into niches values (?,?)", (name, today()))
    return name


def remove_niche(name):
    with db() as con:
        return con.execute("delete from niches where name=?", (norm(name),)).rowcount


# ── Daily App Store reads (our rank and every rival's) ───────────────────

def collect(term, store="us", force=False):
    """Today's App Store order for a (keyword, store). One paced request, once a day
    (force: read again now). Never stores a stale order as today's: if Apple is
    unavailable, it raises."""
    term, d = norm(term), today()
    with db() as con:
        row = con.execute("select ids from reads where term=? and store=? and day=?", (term, store, d)).fetchone()
    if row and not force:
        return json.loads(row[0])
    start = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    age = 0 if force else time.time() - start  # otherwise reuse a search made earlier today
    s = apple.search(term, store, max_age=age, stale_ok=False)
    with db() as con:
        con.execute("insert or replace into reads values (?,?,?,?,?)", (term, store, d, time.time(), json.dumps(s["ids"])))
    return s["ids"]


def reads(term, store="us", days=None):
    """[(day, ids)] oldest first."""
    q, args = "select day, ids from reads where term=? and store=?", [norm(term), store]
    if days:
        q, args = q + " and day >= ?", args + [(dt.date.today() - dt.timedelta(days=int(days))).isoformat()]
    with db() as con:
        return [(d, json.loads(i)) for d, i in con.execute(q + " order by day", args)]


def latest_ids(term, store="us"):
    with db() as con:
        row = con.execute("select ids from reads where term=? and store=? order by day desc limit 1",
                          (norm(term), store)).fetchone()
    return json.loads(row[0]) if row else None


def rank_in(ids, app_id):
    try:
        return ids.index(int(app_id)) + 1
    except (ValueError, AttributeError, TypeError):
        return None


# ── Popularity ───────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def model():
    p = HERE / "model.json"
    return json.loads(p.read_text()) if p.exists() else {}


def estimate_from_signal(sig):
    """Our popularity guess from autocomplete depth (model.json)."""
    m = model().get("hints")
    if not m or sig is None:
        return None
    if sig["depth"] is None:
        return m["never"]
    for row in m["table"]:
        if row["depthMax"] >= sig["depth"] and (row["posMax"] is None or sig["pos"] <= row["posMax"]):
            return row["value"]
    return m["never"]


def apple_ads_values(store="us"):
    """({term: Apple Ads popularity}, {}) for a store (for calibration scripts)."""
    with db() as con:
        return dict(con.execute("select term, value from ads_pop where store=?", (store,)).fetchall()), {}


def _weekly(term, store):
    with db() as con:
        row = con.execute("select value, week from weekly where term=? and store=? order by week desc limit 1",
                          (term, store)).fetchone()
    return row


EXACT_MAX_AGE = 7 * 86400  # popularity(fetch=True) asks Apple Ads again when its number is older than this


def _exact(value, ts):
    when = dt.date.fromtimestamp(ts).isoformat() if ts else None
    return {"value": value, "source": "apple", "plusMinus": 0, "asOf": when,
            "note": "Apple Ads' own number" + (f", {when}" if when else "")}


def save_exact(values, store, ts=None):
    ts = ts or time.time()
    with db() as con:
        con.executemany("insert or replace into ads_pop values (?,?,?,?)",
                        [(norm(t), store, v, ts) for t, v in values.items()])


def fetch_exact(terms, store="us"):
    """Apple Ads' exact popularity for terms in one store, saved. {} when the
    desk isn't signed in to Apple Ads (callers fall back quietly)."""
    if not terms:
        return {}
    try:
        got = apple_ads_auth.shared().popularities(terms, store)
    except apple_ads_auth.NotSignedIn:
        return {}
    save_exact(got, store)
    return got


def popularity(term, store="us", fetch=True):
    """{"value", "source", "plusMinus", "note"}. value None = not measured yet."""
    t = norm(term)
    with db() as con:
        row = con.execute("select value, ts from ads_pop where term=? and store=?", (t, store)).fetchone()
    if fetch and (not row or time.time() - (row[1] or 0) > EXACT_MAX_AGE):
        got = fetch_exact([t], store)
        if t in got:
            return _exact(got[t], time.time())
    if row:
        return _exact(row[0], row[1])
    wk = _weekly(t, store)
    m = model()
    if not (wk and m.get("weekly")):
        with db() as con:
            imp = con.execute("select value, day, source from history where app_id='' and term=? and store=? "
                              "and kind='popularity' order by day desc limit 1", (t, store)).fetchone()
        if imp:
            return {"value": int(imp[0]), "source": imp[2], "plusMinus": None, "asOf": imp[1],
                    "note": f"imported from {imp[2].capitalize()}, {imp[1]}"}
    if wk and m.get("weekly"):
        w = m["weekly"]
        floor = apple.STORES.get(store, {}).get("floor") or 40
        v = wk[0] - (floor - 40)  # put other stores on the US scale, whose bottom is 40
        note = "Apple's weekly top searches, adjusted" + ("" if store == "us" else " (error measured in the US)")
        return {"value": max(5, min(100, round(w["a"] + w["b"] * v))), "source": "apple-weekly",
                "plusMinus": w["err"], "note": note}
    try:
        sig = signals.hint_signal(t, store, cached_only=not fetch)
    except (LookupError, apple.Unavailable):
        sig = None
    v = estimate_from_signal(sig)
    if v is None:
        return {"value": None, "source": "none", "plusMinus": None, "note": "not measured yet"}
    note = "our estimate from App Store autocomplete" + ("" if store == "us" else " (error measured in the US)")
    return {"value": v, "source": "estimate", "plusMinus": m["hints"]["err"], "note": note, "signal": sig}


def refresh_ads_popularity(max_age_days=7):
    """Apple Ads' keyword suggestions, with Apple's exact popularity, for each of
    your apps and each rival (read-only Apple Ads API via `asc`). Weekly."""
    if not _asc_ads_ready():
        return {"skipped": "needs the asc CLI and ASO_DESK_ADS_ORG_ID"}
    last = state("adsPop") or {}
    if time.time() - last.get("ts", 0) < max_age_days * 86400:
        return {"skipped": "fresh"}
    with db() as con:
        ids = [r[0] for r in con.execute("select id from apps union select rival_id from rivals")]
    got, errors = 0, []
    for app_id in ids:
        body = {"filters": [{"field": "promotedObjectId", "operator": "EQUALS", "value": [app_id]},
                            {"field": "promotedObjectType", "operator": "EQUALS", "value": ["APPSTORE_APP"]}],
                "pagination": {"offset": 0, "pageSize": 1000}}
        try:
            res = _asc_ads(["suggestions", "keywords", "find"], body).get("result", [])
        except RuntimeError as e:
            errors.append(f"{app_id}: {e}")
            continue
        save_ads_suggestions(app_id, res)
        got += len(res)
    state("adsPop", {"ts": time.time(), "values": got, "errors": errors[:5]})
    return {"values": got, "errors": errors}


def refresh_exact(pairs, max_age=20 * 3600, log=print):
    """Apple Ads' exact popularity for (term, store) pairs, batched per store;
    skips numbers younger than max_age. Quietly nothing without a sign-in."""
    if not apple_ads_auth.shared().signed_in():
        return {"skipped": "Apple Ads not signed in"}
    by_store = {}
    with db() as con:
        fresh = {(t, s) for t, s in con.execute("select term, store from ads_pop where ts > ?", (time.time() - max_age,))}
    for t, s in pairs:
        t = norm(t)
        if t and (t, s) not in fresh:
            by_store.setdefault(s, []).append(t)
    got = 0
    for s, terms in by_store.items():
        terms = list(dict.fromkeys(terms))
        try:
            vals = apple_ads_auth.shared().popularities(terms, s)
        except apple_ads_auth.NotSignedIn as e:
            log(f"Apple Ads popularity ({s}): {e}")
            break
        save_exact(vals, s)
        got += len(vals)
    return {"asked": sum(len(v) for v in by_store.values()), "got": got}


def extra_pairs():
    """Suggestion and idea-scan terms (US), for the daily exact popularity."""
    out = []
    with db() as con:
        for (body,) in con.execute("select body from cache where kind='sugg'"):
            out += [(x["keyword"], "us") for x in json.loads(body)]
        for (body,) in con.execute("select body from cache where kind='scan'"):
            out += [(x["keyword"], "us") for x in json.loads(body).get("terms", [])]
    return out


def save_ads_suggestions(app_id, res, ts=None):
    """Store Apple Ads' suggestions for one app: [{"text", "popularity"}] (US)."""
    ts = ts or time.time()
    res = [x for x in res if x.get("text") and isinstance(x.get("popularity"), int)]
    with db() as con:
        for x in res:
            con.execute("insert or replace into ads_pop values (?,?,?,?)", (norm(x["text"]), "us", x["popularity"], ts))
        con.execute("insert or replace into cache values ('adsSugg',?,?,?)",
                    (str(app_id), ts, json.dumps([norm(x["text"]) for x in res])))


def refresh_weekly(store="us"):
    """Apple's weekly top searches (the newest finished Sun-Sat week) for a store."""
    if not _asc_ads_ready():
        return {"skipped": "needs the asc CLI and ASO_DESK_ADS_ORG_ID"}
    d = dt.date.today()
    week = d - dt.timedelta(days=(d.weekday() + 1) % 7 + 7)  # last finished week's Sunday
    with db() as con:
        if con.execute("select 1 from weekly where store=? and week=? limit 1", (store, week.isoformat())).fetchone():
            return {"skipped": "have it"}
    rows, offset = {}, 0
    while True:
        body = {"filters": [{"field": "countryOrRegion", "operator": "EQUALS", "value": store.upper()}],
                "timeRange": {"start": week.isoformat(), "end": (week + dt.timedelta(days=6)).isoformat(),
                              "timeZone": "UTC", "granularity": "WEEKLY_SUN_SAT"},
                "pagination": {"offset": offset, "pageSize": 5000}}
        page = (_asc_ads(["insights", "search-term-popularity", "find"], body).get("result") or {}).get("rows") or []
        for r in page:
            t, v = norm(r.get("searchTerm") or ""), r.get("searchPopularity1to100")
            if t and isinstance(v, int):
                rows[t] = max(v, rows.get(t, 0))
        offset += len(page)
        if len(page) < 5000:
            break
    with db() as con:
        con.executemany("insert or replace into weekly values (?,?,?,?)",
                        [(t, store, week.isoformat(), v) for t, v in rows.items()])
    return {"week": week.isoformat(), "terms": len(rows)}


def asc_ready():
    """True when the optional `asc` CLI may be used (ASO_DESK_USE_ASC, and it's on PATH)."""
    return not config.OFFLINE and config.USE_ASC != "0" and shutil.which("asc") is not None


def ads_org_id():
    """The Apple Ads account (org) id for `asc ads`: ASO_DESK_ADS_ORG_ID, else the
    one found by discover_ads_orgs() (the only one, or the one you picked)."""
    return config.ADS_ORG_ID or (state("adsOrgs") or {}).get("picked")


def _orgs_in(body):
    """Every {"orgId", "name"} in an ACL answer, whatever its nesting."""
    out, todo = {}, [body]
    while todo:
        x = todo.pop()
        if isinstance(x, list):
            todo += x
        elif isinstance(x, dict):
            if x.get("orgId") is not None:
                out.setdefault(str(x["orgId"]), x.get("orgName") or x.get("name"))
            todo += list(x.values())
    return [{"orgId": k, "name": v} for k, v in sorted(out.items())]


def discover_ads_orgs(run=subprocess.run):
    """Find the Apple Ads accounts `asc` can read (`asc ads acls list`, read-only).
    One account is used at once; with several, you pick one (pick_ads_org).
    Only the optional `asc` path needs this: the Apple Ads web sign-in reads
    popularity without an org id."""
    if config.ADS_ORG_ID:
        return {"skipped": "ASO_DESK_ADS_ORG_ID is set"}
    if not asc_ready():
        return {"skipped": "needs the asc CLI"}
    try:
        r = run(["asc", "ads", "acls", "list", "--output", "json"], capture_output=True, text=True, timeout=60)
        orgs = _orgs_in(json.loads(r.stdout)) if r.returncode == 0 else None
    except (subprocess.TimeoutExpired, ValueError, OSError):
        orgs = None
    if orgs is None:
        return {"error": "asc couldn't list Apple Ads accounts (is `asc ads auth` set up?)"}
    old = (state("adsOrgs") or {}).get("picked")
    ids = [o["orgId"] for o in orgs]
    picked = old if old in ids else ids[0] if len(ids) == 1 else None
    return state("adsOrgs", {"orgs": orgs, "picked": picked, "at": time.time()})


def pick_ads_org(org_id):
    st_ = state("adsOrgs") or {}
    if str(org_id) not in [o["orgId"] for o in st_.get("orgs", [])]:
        raise ValueError("That isn't one of the Apple Ads accounts found.")
    return state("adsOrgs", {**st_, "picked": str(org_id)})


def _asc_ads_ready():
    return asc_ready() and bool(ads_org_id())


def _asc_ads(cmd, body):
    r = subprocess.run(["asc", "ads", *cmd, "--file", "-", "--ad-account", ads_org_id()], input=json.dumps(body),
                       capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return json.loads(r.stdout)


# ── Difficulty ───────────────────────────────────────────────────────────

def top_apps(term, store="us", fetch=True, n=10):
    """The first n apps for a search (today's read when there is one), with ratings and dates."""
    t = norm(term)
    ids = latest_ids(t, store)
    s = apple.cached_only("search2", f"{store}|{t}")
    if ids is None:
        if fetch:
            s = apple.search(t, store)
        if not s:
            return None
        ids = s["ids"]
    subs = {x["id"]: x.get("subtitle") for x in (s or {}).get("top", [])}
    head = ids[:n]
    if fetch:
        apps = apple.lookup(head, store)
    else:
        apps = [a for a in (apple.cached_only("app", f"{store}|{i}") for i in head) if a]
    if not apps:
        return None
    return [{"id": a["trackId"], "name": a.get("trackName", ""), "subtitle": subs.get(a["trackId"]),
             "ratings": a.get("userRatingCount") or 0, "stars": a.get("averageUserRating") or 0,
             "icon": a.get("artworkUrl100"), "updated": (a.get("currentVersionReleaseDate") or "")[:10],
             "released": (a.get("releaseDate") or "")[:10], "seller": a.get("sellerName", "")} for a in apps]


def _k(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e4 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)


def difficulty(term, store="us", fetch=True):
    """{"score" 0-100, "reason", "weakest", "top"}: how hard the top 10 are to pass.
    Mostly how many ratings the top 5 have (log scale: 100k+ average = maxed),
    plus a little for how many top-10 apps have the phrase in their name."""
    apps = top_apps(term, store, fetch)
    if not apps:
        return {"score": None, "reason": "Not checked yet.", "top": []}
    t, ws = norm(term), words(term)
    top5 = sorted(apps[:5], key=lambda a: -a["ratings"])
    strength = min(1.0, st.mean(math.log10(a["ratings"] + 1) for a in top5) / 5)
    exact = sum(1 for a in apps if t in norm(a["name"]))
    partial = sum(1 for a in apps if t not in norm(a["name"]) and all(w in norm(a["name"]) for w in ws))
    title = (exact + 0.5 * partial) / len(apps)
    score = round(100 * (0.8 * strength + 0.2 * title))
    avg5 = round(st.mean(a["ratings"] for a in apps[:5]))
    big = sum(1 for a in apps[:5] if a["ratings"] >= 100_000)
    now = dt.date.today()
    fresh = sum(1 for a in apps if a["updated"] and (now - dt.date.fromisoformat(a["updated"])).days <= 120)
    weakest = min(apps, key=lambda a: a["ratings"])
    bits = [f"top 5 average {_k(avg5)} ratings",
            f"{exact} of {len(apps)} have the exact phrase in their name" + (f" ({partial} more have all the words)" if partial else "")]
    if big:
        bits.append(f"{big} big name{'s' if big > 1 else ''} with 100k+ ratings")
    bits.append(f"{fresh} updated in the last 4 months")
    weak = sum(1 for a in apps if a["ratings"] < 100)
    weak5 = sum(1 for a in apps[:5] if a["ratings"] < 100)
    bits.append(f"{weak} of the top 10 have under 100 ratings")
    return {"score": score, "reason": "; ".join(bits).capitalize() + ".", "weakest": weakest["ratings"], "weakCount": weak5,
            "exactInTitle": exact, "label": "easy" if score < 34 else "medium" if score < 60 else "hard", "top": apps}


def fill(term, store="us", force=False):
    """Everything a new keyword needs, fastest first: today's App Store read
    (rank, 1 request), the top 10's ratings (difficulty, 1 request), then
    popularity (instant when Apple has it, else ~5 cached autocomplete requests)."""
    out = {"keyword": norm(term), "store": store}
    ids = collect(term, store, force)
    if force:
        apple.lookup(ids[:10], store, max_age=0)
    out["difficulty"] = difficulty(term, store, fetch=True)["score"]
    out["popularity"] = popularity(term, store, fetch=True)["value"]
    return out


# ── App metadata (read-only) ─────────────────────────────────────────────

def _asc_json(*args):
    if not asc_ready():
        raise RuntimeError("the asc CLI isn't set up (optional)")
    r = subprocess.run(["asc", *args, "--output", "json"], capture_output=True, text=True, timeout=120)
    out = r.stdout.strip()
    if r.returncode != 0 or not out:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return json.loads(out[out.find("{"):])


def metadata(app_id, max_age=86400):
    """Live title, subtitle and keyword field (en-US), from App Store Connect
    through the optional `asc` CLI, read-only. Cached for a day. Apps not in
    your App Store Connect account (or no `asc`) get {"error": ...}."""
    def fetch():
        out = {}
        try:
            info = _asc_json("localizations", "list", "--app", app_id, "--type", "app-info")
        except RuntimeError as e:
            m = re.search(r"(\S+)\s+READY_FOR_DISTRIBUTION", str(e))
            if not m:
                raise
            info = _asc_json("localizations", "list", "--app", app_id, "--type", "app-info", "--app-info", m.group(1))
            pending = re.search(r"(\S+)\s+(IN_REVIEW|WAITING_FOR_REVIEW|PREPARE_FOR_SUBMISSION)", str(e))
            if pending:
                try:
                    nxt = _asc_json("localizations", "list", "--app", app_id, "--type", "app-info", "--app-info", pending.group(1))
                    for x in nxt.get("data", []):
                        if x["attributes"].get("locale") == "en-US":
                            out["pending"] = {"state": pending.group(2), "title": x["attributes"].get("name"),
                                              "subtitle": x["attributes"].get("subtitle")}
                except RuntimeError:
                    pass
        for x in info.get("data", []):
            if x["attributes"].get("locale") == "en-US":
                out["title"] = x["attributes"].get("name") or ""
                out["subtitle"] = x["attributes"].get("subtitle") or ""
        ver = _asc_json("localizations", "list", "--app", app_id)
        for x in ver.get("data", []):
            if x["attributes"].get("locale") == "en-US":
                out["keywords"] = x["attributes"].get("keywords") or ""
        out["readAt"] = time.time()
        return out
    try:
        return _cached_local("meta", app_id, max_age, fetch)
    except Exception as e:  # noqa: BLE001 (not our app, or asc is down)
        return {"error": str(e)[:200]}


def _cached_local(kind, key, max_age, fetch):
    with db() as con:
        row = con.execute("select ts, body from cache where kind=? and key=?", (kind, key)).fetchone()
    if row and time.time() - row[0] < max_age:
        return json.loads(row[1])
    try:
        body = fetch()
    except Exception:
        if row:
            return json.loads(row[1])
        raise
    with db() as con:
        con.execute("insert or replace into cache values (?,?,?,?)", (kind, key, time.time(), json.dumps(body)))
    return body


# ── Relevance ────────────────────────────────────────────────────────────

def _stem(w):
    return w[:-2] if w.endswith("es") and len(w) > 4 else w[:-1] if w.endswith("s") and len(w) > 3 else w


def vocabulary(app_id, terms):
    """Topic words for an app: from its title, subtitle, keyword field and tracked keywords,
    minus generic words. A suggestion is relevant when it shares one of these."""
    meta = metadata(app_id)
    text = " ".join([meta.get("title", ""), meta.get("subtitle", ""), meta.get("keywords", "").replace(",", " "), *terms])
    return {_stem(w) for w in words(text) if w not in GENERIC and len(w) > 2}


def relevant(term, vocab):
    return any(_stem(w) in vocab for w in words(term) if w not in GENERIC)


@lru_cache(maxsize=1)
def _dictionary():
    try:
        return {w.strip().lower() for w in open("/usr/share/dict/words")}
    except OSError:
        return set()


def brand_phrases(app_id, terms):
    """Words that only exist as other apps' names (made-up brand words):
    made-up words (not in the system dictionary) found in the names of top
    apps, that are not in our own title, subtitle or keyword field. Real
    words like "strong" can't be told apart from plain searches, so they pass."""
    meta = metadata(app_id)
    ours = {_stem(w) for w in words(f"{meta.get('title', '')} {meta.get('subtitle', '')} "
                                   f"{meta.get('keywords', '').replace(',', ' ')}")}
    names = []
    for t in terms:
        names += [a["name"] for a in (top_apps(t, fetch=False) or [])]
    with db() as con:
        for (body,) in con.execute("select body from cache where kind='search2'"):
            names += [a.get("name") or "" for a in json.loads(body).get("top", [])[:3]]
        all_rivals = con.execute("select name from rivals").fetchall()
    names += [r[0] for r in all_rivals]
    dic = _dictionary()
    seen = {}
    for n in set(names):
        for w in set(words(n)):
            seen[w] = seen.get(w, 0) + 1
    made_up = {w for w, c in seen.items()
               if c < 3  # a word in many different apps' names is the niche's vocabulary, not a brand
               and len(w) > 3 and w.isalpha() and not w.endswith(("ing", "ed")) and w not in dic
               and _stem(w) not in dic and w.replace("our", "or") not in dic and _stem(w) not in ours}
    rival_heads = {words(r[0])[0] for r in all_rivals if words(r[0])}
    return made_up | {w for w in rival_heads if _stem(w) not in ours}


def is_brand(term, brands):
    return any(w in brands for w in words(term))


def looks_like_app_name(hint):
    return any(c in hint for c in ":|–—") or " - " in hint or len(hint.split()) > 4


# ── Suggestions ──────────────────────────────────────────────────────────

def _peers(app_id, terms):
    """Apps in the top 10 for this app's tracked keywords (from the daily reads)."""
    ids = set()
    for t in terms:
        ids.update((latest_ids(t) or [])[:10])
    ids.discard(int(app_id))
    return ids


def check_fit(term, peers, own_title, fetch=True):
    """Does a search show the same kind of apps as ours? Returns
    {"shared": how many of its top 25 apps also rank in our keywords' top 10,
     "brand": the app it is the name of, if it is someone else's app}."""
    s = apple.search(term) if fetch else apple.cached_only("search2", f"us|{norm(term)}")
    if not s:
        return None
    shared = len(set(s["ids"][:25]) & peers)
    brand = None
    t = norm(term)
    for a in s.get("top", [])[:2]:
        name = norm(a.get("name") or "")
        if (name == t or name.startswith(t + " ")) and t not in norm(own_title) and len(t.split()) <= 2:
            brand = a.get("name")
    return {"shared": shared, "brand": brand}


FIT_MIN = 4  # of a candidate's top 25 apps, at least this many must also rank for our keywords


def suggestions(app_id, terms=None, fetch=True, limit=15, check=20):
    """New keyword ideas for an app (US), scored. Sources: Apple Ads suggestions
    (exact popularity), App Store autocomplete after the app's best keywords,
    and phrases in top competitors' names and subtitles. A cheap word filter
    goes first; then the most popular candidates are searched once to make
    sure the same kind of apps show up (and that it isn't another app's name)."""
    app_id = str(app_id)
    terms = terms if terms is not None else _tracked_terms(app_id)
    vocab = vocabulary(app_id, terms)
    have = {norm(t) for t in terms}
    title = metadata(app_id).get("title", "") or app_info(app_id)["name"]
    cands = {}

    for t in _ads_suggested(app_id):
        cands.setdefault(t, set()).add("Apple Ads")

    seeds = sorted(terms, key=lambda t: -(popularity(t, fetch=False)["value"] or 0))[:6]
    for sd in seeds:
        for prefix in (sd, sd + " "):
            try:
                got = apple.hints(prefix) if fetch else apple.cached_only("hints", f"us|{prefix.lower()}")
            except apple.Unavailable:
                got = None
            for hnt in got or []:
                if not looks_like_app_name(hnt):
                    cands.setdefault(norm(hnt), set()).add("autocomplete")
        for a in (top_apps(sd, fetch=False) or [])[:8]:
            for field in (a.get("name") or "", a.get("subtitle") or ""):
                for part in re.split(r"[:|\-–—&,()]", field.lower()):
                    ws = [w for w in words(part) if w not in STOP]
                    for n in (2, 3):
                        for i in range(len(ws) - n + 1):
                            cands.setdefault(" ".join(ws[i:i + n]), set()).add("competitor names")

    out = [{"keyword": t, "sources": sorted(src)} for t, src in cands.items()
           if t and t not in have and relevant(t, vocab)]
    if fetch:  # Apple Ads' exact numbers for every candidate, batched (nothing without a sign-in)
        fetch_exact([x["keyword"] for x in out], "us")
    for x in out:
        x["popularity"] = popularity(x["keyword"], fetch=False)
        x["popularity"].pop("signal", None)
    if fetch:  # estimate popularity for a few unknown ones, the most corroborated first
        unknown = [x for x in out if x["popularity"]["value"] is None]
        unknown.sort(key=lambda x: (-len(x["sources"]), len(x["keyword"])))
        for x in unknown[:8]:
            try:
                x["popularity"] = popularity(x["keyword"], fetch=True)
                x["popularity"].pop("signal", None)
            except apple.Unavailable:
                break
    brands = brand_phrases(app_id, terms)
    out = [x for x in out if (x["popularity"]["value"] or 0) > 5 and not is_brand(x["keyword"], brands)
           and all(len(w) > 1 for w in words(x["keyword"]))]
    out.sort(key=lambda x: (-(len(x["sources"]) > 1), -(x["popularity"]["value"] or 0)))

    peers = _peers(app_id, terms)
    kept = []
    for x in out:
        if len(kept) >= limit:
            break
        fit = None
        if check > 0:
            try:
                fit = check_fit(x["keyword"], peers, title, fetch=fetch)
            except apple.Unavailable:
                fit = check_fit(x["keyword"], peers, title, fetch=False)
            if fit is not None:
                check -= 1
        if fit is None:
            continue  # unchecked candidates are not shown
        if fit["brand"] or fit["shared"] < FIT_MIN:
            continue
        x["fit"] = fit["shared"]
        try:
            x["difficulty"] = difficulty(x["keyword"], fetch=fetch)
        except apple.Unavailable:
            x["difficulty"] = difficulty(x["keyword"], fetch=False)
        x["difficulty"].pop("top", None)
        x["score"] = _opportunity(x["popularity"]["value"], x["difficulty"]["score"])
        kept.append(x)
    kept.sort(key=lambda x: -x["score"])
    return kept


def _ads_suggested(app_id):
    """Terms Apple Ads suggested for this app (from the last suggestions pull)."""
    with db() as con:
        row = con.execute("select body from cache where kind='adsSugg' and key=?", (str(app_id),)).fetchone()
    return json.loads(row[0]) if row else []


def cached_suggestions(app_id):
    """The last computed suggestions (the nightly run and the page's refresh compute them)."""
    with db() as con:
        row = con.execute("select ts, body from cache where kind='sugg' and key=?", (str(app_id),)).fetchone()
    if not row:
        return None
    have = {t for t, _ in tracked(app_id)}
    return {"at": row[0], "items": [x for x in json.loads(row[1]) if x["keyword"] not in have]}


def compute_suggestions(app_id, fetch=True):
    items = suggestions(app_id, fetch=fetch)
    with db() as con:
        con.execute("insert or replace into cache values ('sugg',?,?,?)", (str(app_id), time.time(), json.dumps(items)))
    return items


def _opportunity(pop, diff):
    """Bigger is better: real searches you could plausibly rank for."""
    if not pop:
        return 0
    return round(pop * (1 - 0.7 * (diff if diff is not None else 50) / 100), 1)


# ── Idea scanner ─────────────────────────────────────────────────────────

def idea_scan(niche, fetch=True, max_terms=10, store="us"):
    """Expand a niche phrase through autocomplete, then estimate popularity and
    difficulty for the terms people actually type. Shows where the gap is."""
    n = norm(niche)
    terms = [n]
    for prefix in (n, n + " "):
        try:
            got = apple.hints(prefix, store) if fetch else apple.cached_only("hints", f"{store}|{prefix}")
        except apple.Unavailable:
            got = None
        for h in got or []:
            h = norm(h)
            if h and not looks_like_app_name(h) and h not in terms:
                terms.append(h)
    terms = terms[:max_terms]
    if fetch:  # Apple Ads' exact numbers in one request (nothing without a sign-in)
        fetch_exact(terms, store)
    rows = []
    for t in terms:
        try:
            p = popularity(t, store, fetch=fetch)
        except apple.Unavailable:
            p = popularity(t, store, fetch=False)
        p.pop("signal", None)
        rows.append({"keyword": t, "popularity": p})
    rows.sort(key=lambda r: -(r["popularity"]["value"] or 0))
    for r in rows[:6]:
        try:
            d = difficulty(r["keyword"], store, fetch=fetch)
        except apple.Unavailable:
            d = difficulty(r["keyword"], store, fetch=False)
        r["difficulty"] = {k: v for k, v in d.items() if k != "top"}
        r["topApps"] = [{"name": a["name"], "ratings": a["ratings"], "updated": a["updated"], "icon": a.get("icon")}
                        for a in (d.get("top") or [])[:5]]
    for r in rows[6:]:
        r["difficulty"] = {"score": None, "reason": "Not checked."}
    # A suggestion that is just another app's full name is not a search to target.
    rows = [r for r in rows if not (len(r["keyword"].split()) >= 3 and any(
        norm(x["name"]).startswith(r["keyword"]) for x in r.get("topApps", [])[:2]))]
    for r in rows:
        r["score"] = _opportunity(r["popularity"]["value"], r["difficulty"]["score"])
    checked = [r for r in rows if r["difficulty"]["score"] is not None]
    best = max(checked, key=lambda r: r["score"]) if checked else None
    return {"niche": niche, "terms": rows, "best": best["keyword"] if best else None,
            "verdict": _scan_verdict(rows, best), "at": time.time()}


def cached_scan(niche):
    with db() as con:
        row = con.execute("select ts, body from cache where kind='scan' and key=?", (norm(niche),)).fetchone()
    return {"at": row[0], **json.loads(row[1])} if row else None


def run_scan(niche, max_age=7 * 86400):
    if apple.next_free():  # out of Apple requests: a scan now would be mostly guesses
        got = cached_scan(niche)
        if got:
            return got
        raise apple.Unavailable(f"daily budget of {apple.budget()} Apple requests is spent")
    return _cached_local("scan", norm(niche), max_age, lambda: idea_scan(niche, fetch=True))


def _scan_verdict(rows, best):
    if not best:
        return "Not enough data yet."
    p, d = best["popularity"]["value"] or 0, best["difficulty"]["score"]
    weak = best["difficulty"].get("weakCount")
    demand = "real demand" if p >= 30 else "some demand" if p >= 15 else "very little search demand"
    room = ("the top apps are weak" if d <= 35 else "the top apps are beatable with steady ratings" if d <= 55
            else "the top apps are strong")
    gap = (f" Still, {weak} of the top 5 apps have under 100 ratings, so a focused app could get in." if weak and weak >= 2 and d > 55
           else f" {weak} of the top 5 apps have under 100 ratings, so there is room to get in." if weak and weak >= 2
           else " The top 5 are established apps, so expect a slow climb." if weak is not None else "")
    return f"Best opening: \"{best['keyword']}\" ({demand}; {room}).{gap}"


# ── Keyword rows (the table), history, rivals ────────────────────────────

def _trend(hist):
    ranks = [r for _, r in hist]
    if len(ranks) < 2:
        return "new"
    a, b = ranks[-2], ranks[-1]
    if a == b:
        return "same"
    if b is None:
        return "dropped out"
    if a is None:
        return "new entry"
    return "up" if b < a else "down"


def _ahead(a, b):
    """True when rank a is better than rank b (None = not in the list)."""
    return a is not None and (b is None or a < b)


def keyword_rows(app_id, store=None, days=30, fetch=False):
    """One row per tracked keyword: rank today and its history, change since the
    previous read, popularity, difficulty, and each rival's rank in the same read."""
    app_id = str(app_id)
    rv = rivals(app_id)
    with db() as con:
        added = dict(((t, s), a) for t, s, a in con.execute(
            "select term, store, added from keywords where app_id=?", (app_id,)))
    rows = []
    for t, s in tracked(app_id, store):
        rs = reads(t, s, days)
        hist = [(d, rank_in(ids, app_id)) for d, ids in rs]
        last = rs[-1][1] if rs else None
        prev = rs[-2][1] if len(rs) > 1 else None
        me, me_before = rank_in(last, app_id), rank_in(prev, app_id)
        p = popularity(t, s, fetch=fetch)
        p.pop("signal", None)
        d = difficulty(t, s, fetch=False)
        riv = []
        for r in rv:
            now = rank_in(last, r["appId"])
            before = rank_in(prev, r["appId"]) if prev is not None else None
            riv.append({"appId": r["appId"], "name": r["name"], "rank": now, "previousRank": before,
                        "passedMe": prev is not None and _ahead(now, me) and not _ahead(before, me_before),
                        "iPassed": prev is not None and _ahead(me, now) and not _ahead(me_before, before)})
        change = None
        if prev is not None and me is not None and me_before is not None:
            change = me_before - me  # positive = climbed
        rows.append({
            "keyword": t, "store": s, "added": added.get((t, s)), "rank": me, "previousRank": me_before,
            "change": change, "trend": _trend(hist), "history": hist, "day": rs[-1][0] if rs else None,
            "listSize": len(last) if last else None, "top10": [str(x) for x in (last or [])[:10]],
            "popularity": p, "difficulty": {k: v for k, v in d.items() if k != "top"},
            "rivals": riv, "passedMe": [r["name"] for r in riv if r["passedMe"]],
            "iPassed": [r["name"] for r in riv if r["iPassed"]],
            "pending": last is None,
        })
    return rows


def app_cards(ids, store="us"):
    """{app id: {name, icon, seller, ratings, rating, released, updated, genre, url}}
    from the lookup cache only (the store's copy, else the US one). Ids it has no
    copy of are left out: nothing is made up."""
    ids = [str(i) for i in ids]
    got = apple.cached_many("app", [f"{s}|{i}" for i in ids for s in dict.fromkeys((store, "us"))])
    out = {}
    for i in ids:
        a = got.get(f"{store}|{i}") or got.get(f"us|{i}")
        if a:
            out[i] = {"name": a.get("trackName"), "icon": a.get("artworkUrl100"), "seller": a.get("sellerName"),
                      "ratings": a.get("userRatingCount"), "rating": a.get("averageUserRating"),
                      "released": (a.get("releaseDate") or "")[:10] or None,
                      "updated": (a.get("currentVersionReleaseDate") or "")[:10] or None,
                      "genre": a.get("primaryGenreName"), "url": a.get("trackViewUrl")}
    return out


def ranking(app_id, term, store="us", offset=0, limit=50):
    """Every app in a keyword's latest App Store read, in order, a page at a time:
    position, name, subtitle (when the stored search result has it), developer,
    ratings, rating, release date, and whether it's you, your other app or a
    tracked rival, plus the suggested-rival label where there is one.
    {"term", "store", "day", "total", "offset", "nextOffset", "rows", "missing": [id]}"""
    app_id, term, store = str(app_id), norm(term), store_ok(store)
    offset, limit = max(0, int(offset)), min(max(1, int(limit)), 100)
    with db() as con:
        row = con.execute("select day, ids from reads where term=? and store=? order by day desc limit 1", (term, store)).fetchone()
    day, ids = (row[0], [str(x) for x in json.loads(row[1])]) if row else (None, [])
    page = ids[offset:offset + limit]
    cards = app_cards(page, store)
    subs = {str(x["id"]): x.get("subtitle") for x in (apple.cached_only("search2", f"{store}|{term}") or {}).get("top", [])}
    with db() as con:
        own = {r[0] for r in con.execute("select id from apps")}
    tracked_ids = {r["appId"] for r in rivals(app_id)}
    kinds = {x["appId"]: x for x in suggested_rivals(app_id, limit=50, store=store)["items"] if x["kind"]}
    rows = []
    for k, i in enumerate(page):
        c = cards.get(i, {})
        rows.append({"rank": offset + k + 1, "appId": i, **c, "subtitle": subs.get(i), "known": i in cards,
                     "url": c.get("url") or f"https://apps.apple.com/{store}/app/id{i}",
                     "me": i == app_id, "own": i in own and i != app_id, "tracked": i in tracked_ids,
                     "kind": kinds.get(i, {}).get("kind"), "reason": kinds.get(i, {}).get("reason")})
    end = offset + limit
    return {"term": term, "store": store, "day": day, "total": len(ids), "offset": offset, "limit": limit,
            "nextOffset": end if end < len(ids) else None, "rows": rows, "missing": [i for i in page if i not in cards]}


PAGE_SORTS = ("keyword", "app", "store", "rank", "change", "popularity", "difficulty", "added")
DESC_FIRST = ("change", "popularity")  # their natural order is biggest first
SOURCES = ("apple", "apple-weekly", "astro", "estimate", "none")


def keyword_page(app_id=None, store=None, source=None, sort="keyword", order="", limit=50, offset=0):
    """Tracked keywords across every app (or one), one row per (app, keyword,
    store), filtered, sorted and paged: {"total", "offset", "limit",
    "nextOffset", "rows"}. Leaner than keyword_rows (no history, no rival
    ranks), and each (keyword, store) is worked out once however many apps
    track it. Unknown values (no rank yet) always sort last."""
    if sort not in PAGE_SORTS:
        raise ValueError(f"sort must be one of {', '.join(PAGE_SORTS)}")
    order = order or ("desc" if sort in DESC_FIRST else "asc")
    if order not in ("asc", "desc"):
        raise ValueError("order must be asc or desc")
    sources = [x for x in (source or "").split(",") if x] if isinstance(source, str) else list(source or [])
    if set(sources) - set(SOURCES):
        raise ValueError(f"source must be one of {', '.join(SOURCES)}")
    limit, offset = int(limit), int(offset)
    if not 1 <= limit <= 500 or offset < 0:
        raise ValueError("limit is 1-500 and offset 0 or more")
    q, args = "select k.app_id, a.name, k.term, k.store, k.added from keywords k join apps a on a.id = k.app_id where 1", []
    if app_id:
        q, args = q + " and k.app_id=?", args + [str(app_id)]
    if store:
        q, args = q + " and k.store=?", args + [store_ok(store)]
    with db() as con:
        tracked_rows = con.execute(q, args).fetchall()
    pairs, rows = {}, []
    for i, name, t, s, added in tracked_rows:
        if (t, s) not in pairs:
            with db() as con:
                last2 = con.execute("select day, ids from reads where term=? and store=? order by day desc limit 2", (t, s)).fetchall()
            pos = [{x: k + 1 for k, x in enumerate(json.loads(ids))} for _, ids in last2]
            p = popularity(t, s, fetch=False)
            pairs[(t, s)] = (last2[0][0] if last2 else None, pos, p, difficulty(t, s, fetch=False))
        day, pos, p, d = pairs[(t, s)]
        if sources and p["source"] not in sources:
            continue
        me = pos[0].get(int(i)) if pos else None
        before = pos[1].get(int(i)) if len(pos) > 1 else None
        rows.append({"appId": i, "app": short_name(name), "keyword": t, "store": s, "added": added, "day": day,
                     "rank": me, "previousRank": before,
                     "listSize": len(pos[0]) if pos else None, "top": [str(x) for x in list(pos[0])[:5]] if pos else [],
                     "change": before - me if me is not None and before is not None else None,
                     "popularity": {k: p.get(k) for k in ("value", "source", "plusMinus", "asOf")},
                     "difficulty": {"score": d.get("score"), "label": d.get("label")}, "pending": day is None})
    value = {"keyword": lambda r: r["keyword"], "app": lambda r: r["app"].lower(), "store": lambda r: r["store"],
             "rank": lambda r: r["rank"], "change": lambda r: r["change"], "added": lambda r: r["added"],
             "popularity": lambda r: r["popularity"]["value"], "difficulty": lambda r: r["difficulty"]["score"]}[sort]
    rows.sort(key=lambda r: (r["keyword"], r["app"].lower(), r["store"]))
    known = sorted((r for r in rows if value(r) is not None), key=value, reverse=order == "desc")
    rows = known + [r for r in rows if value(r) is None]
    end = offset + limit
    return {"total": len(rows), "offset": offset, "limit": limit, "nextOffset": end if end < len(rows) else None,
            "sort": sort, "order": order, "rows": rows[offset:end]}


def next_daily_run(now=None, nightly=None):
    """When the daily refresh starts next (epoch): at DAILY_HOUR, or at once
    when that hour has passed and today's hasn't started."""
    now = now or dt.datetime.now()
    nightly = state("nightly") if nightly is None else nightly
    at = now.replace(hour=config.DAILY_HOUR, minute=0, second=0, microsecond=0)
    if (nightly or {}).get("started") == now.date().isoformat():
        at += dt.timedelta(days=1)
    elif now >= at:
        at = now
    return at.timestamp()


def refresh_progress(queued=None):
    """Today's rank refresh. Ranks are read once per unique (keyword, store) and
    shared by every app that tracks it, so the work is the number of unique
    pairs, not of tracked keywords. One App Store request each, 3 s apart
    (apple.GAP); a pair whose read fails on today's budget waits for tomorrow."""
    d = today()
    with db() as con:
        rows = con.execute("select count(*) from keywords").fetchone()[0]
        total = con.execute("select count(*) from (select distinct term, store from keywords)").fetchone()[0]
        done = con.execute("select count(*) from (select distinct term, store from keywords) k join reads r "
                           "on r.term = k.term and r.store = k.store and r.day = ?", (d,)).fetchone()[0]
    left = max(0, apple.budget() - apple.used())
    remaining = total - done
    nightly = state("nightly") or {}
    eta = remaining * apple.GAP
    return {"keywordRows": rows, "pairs": total, "done": done, "remaining": remaining, "queued": queued,
            "running": nightly.get("started") == d and nightly.get("day") != d,
            "etaSeconds": eta if remaining else 0, "etaAt": time.time() + eta if remaining and remaining <= left else None,
            "budget": apple.budget(), "budgetLeft": left, "fitsBudget": remaining <= left,
            "nextRun": next_daily_run(nightly=nightly), "lastFinished": nightly.get("finished")}


def settings():
    got = state("settings") or {}
    url = notify_url()
    return {"dailyBudget": apple.budget(),
            "dailyBudgetFrom": "app" if got.get("dailyBudget") else "env" if config._env("ASO_DESK_BUDGET") else "default",
            "dailyBudgetRange": list(apple.BUDGET_RANGE), "minGapSeconds": apple.GAP,
            "pauseAfter429Minutes": apple.COOLDOWN // 60,
            # the URL may hold a private topic: only its host is shown
            "notifyUrlSet": bool(url), "notifyUrlHost": urlsplit(url).hostname if url else None,
            "notifyUrlFrom": "app" if got.get("notifyUrl") else "env" if config.NOTIFY_URL else None,
            "autoTrackRivals": auto_track_on(), "autoTrackCap": AUTO_CAP}


def notify_url():
    """Where "a 2FA code is waiting" is also POSTed: set in the app, else ASO_DESK_NOTIFY_URL."""
    return (state("settings") or {}).get("notifyUrl") or config.NOTIFY_URL


def save_settings(body):
    """{"dailyBudget": n} sets the App Store request budget per 24 hours; null
    goes back to ASO_DESK_BUDGET. Spacing (3 s) and the pause after a 429/403
    are fixed."""
    got = dict(state("settings") or {})
    if "dailyBudget" in body:
        v = body["dailyBudget"]
        if v is None:
            got.pop("dailyBudget", None)
        else:
            if isinstance(v, bool) or not isinstance(v, (int, str)) or not str(v).isdigit():
                raise ValueError("dailyBudget is a whole number")
            lo, hi = apple.BUDGET_RANGE
            if not lo <= int(v) <= hi:
                raise ValueError(f"dailyBudget is {lo}-{hi}")
            got["dailyBudget"] = int(v)
    if "autoTrackRivals" in body:
        if not isinstance(body["autoTrackRivals"], bool):
            raise ValueError("autoTrackRivals is true or false")
        got["autoTrackRivals"] = body["autoTrackRivals"]
    if "notifyUrl" in body:
        v = (body["notifyUrl"] or "").strip() if isinstance(body["notifyUrl"], (str, type(None))) else None
        if v is None:
            raise ValueError("notifyUrl is a URL or null")
        if not v:
            got.pop("notifyUrl", None)
        else:
            u = urlsplit(v)
            if u.scheme not in ("http", "https") or not u.hostname or len(v) > 500:
                raise ValueError("The notification URL starts with https:// (or http://), like https://ntfy.sh/your-topic.")
            got["notifyUrl"] = v
    state("settings", got)
    return settings()


def keyword_detail(app_id, term, store="us", days=30):
    """The inspector: one keyword's numbers, why it's hard, the position
    history, who ranks (top 10, your rivals and you) and what would help."""
    app_id, t = str(app_id), norm(term)
    row = next((r for r in keyword_rows(app_id, store, days) if r["keyword"] == t), None)
    if row is None:
        raise KeyError(f"{term} is not tracked for this app in {store.upper()}")
    d = difficulty(t, store, fetch=False)
    ids = latest_ids(t, store) or []
    mine = {r["appId"]: r["name"] for r in rivals(app_id)}
    want = list(dict.fromkeys(ids[:10] + [int(i) for i in mine if rank_in(ids, i)] +
                              ([int(app_id)] if rank_in(ids, app_id) else [])))
    info = {a["trackId"]: a for a in (apple.cached_only("app", f"{store}|{i}") for i in want) if a}
    who = []
    for i in want:
        a = info.get(i, {})
        who.append({"appId": str(i), "rank": rank_in(ids, i), "name": a.get("trackName") or mine.get(str(i)) or str(i),
                    "ratings": a.get("userRatingCount"), "icon": a.get("artworkUrl100"),
                    "me": str(i) == app_id, "rival": str(i) in mine})
    who.sort(key=lambda x: x["rank"] or 9999)
    if not rank_in(ids, app_id):
        who.append({"appId": app_id, "rank": None, "name": app_info(app_id)["name"], "me": True, "ratings": None,
                    "icon": app_info(app_id)["icon"]})
    row["who"] = who
    row["rivalHistory"] = {r: [(day, rank_in(i, r)) for day, i in reads(t, store, days)] for r in mine}
    row["top"] = d.get("top", [])
    row["fix"] = _fix(app_id, t, row, d)
    return row


def _fix(app_id, term, row, d):
    """One plain next step for a keyword, from facts we have."""
    meta = metadata(app_id)
    if not meta.get("title"):
        return None
    have = {_stem(w) for w in words(f"{meta['title']} {meta.get('subtitle', '')}")}
    field = {_stem(w) for w in words(meta.get("keywords", "").replace(",", " "))}
    need = [w for w in words(term) if w not in STOP]
    missing = [w for w in need if _stem(w) not in have]
    rank = row["rank"]
    if rank is not None and rank <= 3:
        return "You're near the top. Keep it in your title or subtitle and keep ratings coming."
    if missing:
        where = [w for w in missing if _stem(w) in field]
        if len(where) == len(missing):
            return (f"\"{' '.join(missing)}\" is only in your keyword field. Words in the title or subtitle count "
                    f"more: try fitting \"{term}\" into the subtitle (Listing tab).")
        return (f"\"{' '.join(missing)}\" isn't in your title, subtitle or keyword field. Add it (the Listing "
                f"tab suggests a field that fits).")
    top5 = [a["ratings"] for a in (d.get("top") or [])[:5]]
    if top5:
        return (f"Every word is already in your title or subtitle. What's left is ratings: the top 5 average "
                f"{_k(round(st.mean(top5)))}.")
    return None


def keyword_history(app_id, keyword, store="us", days=30):
    """Daily rank for one keyword, oldest first: the desk's daily reads, plus
    imported points (source "astro") on days without a read."""
    out = {d: {"day": d, "rank": rank_in(ids, app_id), "listSize": len(ids), "source": "desk"}
           for d, ids in reads(keyword, store, days)}
    since = (dt.date.today() - dt.timedelta(days=int(days))).isoformat() if days else ""
    with db() as con:
        for d, v, src in con.execute("select day, value, source from history where app_id=? and term=? and store=? "
                                     "and kind='rank' and day>=?", (str(app_id), norm(keyword), store, since)):
            out.setdefault(d, {"day": d, "rank": int(v) if v is not None else None, "listSize": None, "source": src})
    return [out[d] for d in sorted(out)]


def imported_history(app_id=None, keyword=None, store=None, kind=None, source=None):
    """Points imported from other tools: [{"appId", "keyword", "store", "day", "kind", "value", "source"}]."""
    q, args = "select app_id, term, store, day, kind, value, source from history where 1", []
    for col, v in (("app_id", app_id), ("term", norm(keyword) if keyword else None), ("store", store),
                   ("kind", kind), ("source", source)):
        if v is not None:
            q, args = q + f" and {col}=?", args + [str(v)]
    with db() as con:
        rows = con.execute(q + " order by app_id, term, store, kind, day", args).fetchall()
    return [dict(zip(("appId", "keyword", "store", "day", "kind", "value", "source"), r)) for r in rows]


def groups(kind=None):
    """Folders, tags and keyword lists imported from other tools, grouped:
    [{"source", "kind", "name", "items": [{"appId", "keyword", "store"}]}]."""
    q, args = "select source, kind, name, app_id, term, store from item_groups", []
    if kind:
        q, args = q + " where kind=?", [kind]
    out = {}
    with db() as con:
        for src, k, name, a, t, s in con.execute(q + " order by source, kind, name, app_id, term", args):
            g = out.setdefault((src, k, name), {"source": src, "kind": k, "name": name, "items": []})
            g["items"].append({"appId": a or None, "keyword": t or None, "store": s or None})
    return list(out.values())


def rival_report(app_id, store=None):
    """Per keyword: my rank and each rival's from the same App Store read,
    today and the read before, plus which rivals passed me and which I passed."""
    out = []
    for r in keyword_rows(app_id, store):
        if r["day"] is None:
            continue
        out.append({"keyword": r["keyword"], "store": r["store"], "day": r["day"], "myRank": r["rank"],
                    "myPreviousRank": r["previousRank"],
                    "rivals": [{"name": x["name"], "rank": x["rank"], "previousRank": x["previousRank"]} for x in r["rivals"]],
                    "passedMe": r["passedMe"], "iPassed": r["iPassed"]})
    return out


# ── Listing (what to paste into App Store Connect) ───────────────────────

def keyword_field(title, subtitle, phrases, current="", limit=100):
    """Pack the most valuable missing words into Apple's 100-character keyword
    field: comma-separated, no spaces, no word already in the title or subtitle
    (Apple combines words across all three)."""
    used = {_stem(w) for w in words(f"{title} {subtitle}")}
    picked, why = [], {}

    def fits(extra):
        return len(",".join(picked + extra)) <= limit

    for ph in phrases:  # best first
        need = [w for w in words(ph["keyword"]) if w not in STOP and _stem(w) not in used
                and _stem(w) not in {_stem(p) for p in picked}]
        if need and fits(need):
            picked += need
            for w in need:
                why[w] = ph["keyword"]
    for w in [w.strip().lower() for w in current.split(",") if w.strip()]:  # then keep current words that still fit
        if _stem(w) not in used and _stem(w) not in {_stem(p) for p in picked} and fits([w]):
            picked.append(w)
            why.setdefault(w, "kept from your current field")
    text = ",".join(picked)
    cur = [w.strip().lower() for w in current.split(",") if w.strip()]
    return {"text": text, "length": len(text), "current": current, "currentLength": len(current),
            "added": [w for w in picked if w not in cur], "dropped": [w for w in cur if w not in picked],
            "why": why}


def _tc(text):
    return " ".join(w.upper() if any(c.isdigit() for c in w) or len(w) <= 2 and w not in STOP else w.capitalize()
                    for w in text.split())


def _covered(text, phrases):
    have = {_stem(w) for w in words(text)}
    return [p for p in phrases if all(_stem(w) in have for w in words(p["keyword"]) if w not in STOP)]


def _title_ideas(meta, phrases):
    """Title and subtitle options (30 characters each) built from whole
    phrases, best first, compared with what the live ones cover."""
    brand = re.split(r"\s*[:\-–]\s*", meta.get("title", ""))[0].strip() or meta.get("title", "")
    good = [p for p in phrases if (p["popularity"] or 0) >= 10 and (p["difficulty"] is None or p["difficulty"] <= 70)
            and len(words(p["keyword"])) >= 2 and norm(p["keyword"]) != norm(brand)]

    def total(text):
        return sum(p["popularity"] or 0 for p in _covered(text, good))

    def pack(first, used_text, limit=30):
        parts = list(first)
        for p in good:
            have = {_stem(w) for w in words(used_text + " " + " ".join(parts))}
            new = [w for w in words(p["keyword"]) if _stem(w) not in have and w not in STOP]
            if not new or len(new) < len(words(p["keyword"])) / 2:
                continue
            cand = " & ".join(parts + [_tc(" ".join(new))]) if parts else _tc(" ".join(new))
            if len(cand) <= limit and len(parts) < 2:
                parts.append(_tc(" ".join(new)))
        return " & ".join(parts)

    live = f"{meta.get('title', '')} {meta.get('subtitle', '')}"
    ideas = [{"title": meta.get("title", ""), "subtitle": pack([], meta.get("title", "")), "kind": "Keep your title"}]
    for p in good[:3]:
        t = f"{brand}: {_tc(p['keyword'])}"
        if len(t) <= 30 and all(norm(t) != norm(i["title"]) for i in ideas):
            ideas.append({"title": t, "subtitle": pack([], t), "kind": "New title"})
            break
    out = []
    for i in ideas:
        both = f"{i['title']} {i['subtitle']}"
        out.append({**i, "titleLength": len(i["title"]), "subtitleLength": len(i["subtitle"]),
                    "covers": [p["keyword"] for p in _covered(both, good)], "reach": total(both)})
    n_live = len(_covered(live, good))
    out = [i for i in out if len(i["covers"]) > n_live]  # only ideas that cover more than what's live
    return {"liveCovers": [p["keyword"] for p in _covered(live, good)], "liveReach": total(live), "ideas": out}


def app_plan(app_id, fetch=False):
    """Everything for one app: rank and trend per keyword, rivals, best
    opportunities, a ready-to-paste keyword field and title/subtitle ideas
    next to the live metadata. fetch=True also recomputes suggestions (paced)."""
    app_id = str(app_id)
    meta = metadata(app_id)
    rows = keyword_rows(app_id)
    sugg = compute_suggestions(app_id) if fetch else ((cached_suggestions(app_id) or {}).get("items") or [])
    pool, seen = [], set()
    for r in rows:
        if r["keyword"] in seen:
            continue
        seen.add(r["keyword"])
        pool.append({"keyword": r["keyword"], "popularity": r["popularity"]["value"], "difficulty": r["difficulty"]["score"],
                     "rank": r["rank"], "tracked": True})
    pool += [{"keyword": s["keyword"], "popularity": s["popularity"]["value"], "difficulty": s["difficulty"]["score"],
              "rank": None, "tracked": False} for s in sugg if s["keyword"] not in seen]
    brands = brand_phrases(app_id, list(seen))
    for x in pool:
        x["score"] = _opportunity(x["popularity"], x["difficulty"])
        x["brand"] = is_brand(x["keyword"], brands)
    pool.sort(key=lambda x: -x["score"])
    for r in rows:
        r["brand"] = is_brand(r["keyword"], brands)
    pool = [x for x in pool if not x["brand"]]
    in_meta = {_stem(w) for w in words(f"{meta.get('title', '')} {meta.get('subtitle', '')}")}
    for x in pool:
        x["inMeta"] = all(_stem(w) in in_meta for w in words(x["keyword"]) if w not in STOP)
    opportunities = [x for x in pool if (x["rank"] is None or x["rank"] > 5) and (x["popularity"] or 0) >= 15
                     and (x["difficulty"] is None or x["difficulty"] <= 60)][:8]
    field = keyword_field(meta.get("title", ""), meta.get("subtitle", ""),
                          [x for x in pool if (x["popularity"] or 0) >= 10], meta.get("keywords", ""))
    name = app_info(app_id)["name"]
    return {"appId": app_id, "name": short_name(name), "meta": meta,
            "keywords": rows, "opportunities": opportunities, "suggestions": sugg,
            "keywordField": field, "titleIdeas": _title_ideas(meta, pool) if meta.get("title") else None}


# ── Rival watch ──────────────────────────────────────────────────────────

SNAP_KEYS = ("trackName", "version", "releaseNotes", "price", "formattedPrice", "userRatingCount",
             "averageUserRating", "currentVersionReleaseDate", "artworkUrl100", "sellerName", "screenshotsHash")


def _known_subtitles():
    """{app id: subtitle} from the US App Store searches already made (the
    newest wins). The iTunes lookup has no subtitle, so an app has one only
    once it has shown in the top 8 of a search the desk read; no extra request."""
    out = {}
    with db() as con:
        for (body,) in con.execute("select body from cache where kind='search2' and key like 'us|%' order by ts"):
            for x in json.loads(body).get("top", []):
                if x.get("subtitle"):
                    out[str(x["id"])] = x["subtitle"]
    return out


def snapshot_apps(fetch=True):
    """Save each tracked app's and rival's listing once a day from one batched
    iTunes lookup (paced like every Apple request): name, subtitle (when known,
    see _known_subtitles), version and release notes, price, ratings, a hash of
    the screenshot URLs and the icon URL. Then record what changed."""
    with db() as con:
        ids = [r[0] for r in con.execute("select id from apps union select rival_id from rivals")]
    if not fetch or not ids:
        return 0
    found = apple.lookup(ids, max_age=6 * 3600)
    subs = _known_subtitles()
    d = today()
    with db() as con:
        for a in found:
            body = {k: a.get(k) for k in SNAP_KEYS}
            body["subtitle"] = subs.get(str(a["trackId"]))
            body["iconUrl"] = a.get("artworkUrl512") or a.get("artworkUrl100")
            con.execute("insert or replace into snapshot values (?,?,?)", (d, str(a["trackId"]), json.dumps(body)))
            con.execute("update apps set name=?, icon=? where id=?", (a["trackName"], a.get("artworkUrl100"), str(a["trackId"])))
    detect_changes()
    return len(found)


# ── Rival changes ────────────────────────────────────────────────────────

RANK_JUMP = 5  # a move of this many places or more on a tracked keyword is an event
# change type -> snapshot field. Two snapshots are compared only where both have the field.
CHANGE_FIELDS = {"title": "trackName", "subtitle": "subtitle", "version": "version", "release_notes": "releaseNotes",
                 "price": "price", "rating_count": "userRatingCount", "rating_avg": "averageUserRating",
                 "screenshots": "screenshotsHash", "icon": "iconUrl"}
CHANGE_TYPES = (*CHANGE_FIELDS, "rank")


def diff_snapshots(old, new):
    """[(type, old value, new value)] between two snapshots of one app. A field
    missing (None) on either side is skipped: an older snapshot without it, or
    a subtitle the desk hasn't seen, is not a change. Ratings compare at one
    decimal, as the App Store shows them."""
    out = []
    for typ, key in CHANGE_FIELDS.items():
        a, b = old.get(key), new.get(key)
        if a is None or b is None:
            continue
        if typ == "rating_avg":
            a, b = round(a, 1), round(b, 1)
        if a != b:
            out.append((typ, a, b))
    return out


def diff_ranks(before, after, watched, jump=RANK_JUMP):
    """[(app id, old rank, new rank)] for watched apps that moved `jump` places
    or more between two reads of one keyword (both reads must rank the app)."""
    pa = {x: k + 1 for k, x in enumerate(before or [])}
    pb = {x: k + 1 for k, x in enumerate(after or [])}
    out = []
    for i in watched:
        a, b = pa.get(int(i)), pb.get(int(i))
        if a is not None and b is not None and abs(a - b) >= jump:
            out.append((str(i), a, b))
    return out


def detect_changes(days=8):
    """Compare consecutive snapshots and consecutive keyword reads of the last
    `days` days, and store every change in rival_changes. Idempotent."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    rows = []
    with db() as con:
        watched = [r[0] for r in con.execute("select id from apps union select rival_id from rivals")]
        for i in watched:
            snaps = con.execute("select day, body from snapshot where app_id=? and day>=? order by day", (i, since)).fetchall()
            for (_, b0), (d1, b1) in zip(snaps, snaps[1:]):
                rows += [(d1, i, t, json.dumps(a), json.dumps(b), "", "") for t, a, b in diff_snapshots(json.loads(b0), json.loads(b1))]
    for t, s in all_pairs():
        rs = reads(t, s, days)
        for (_, ids0), (d1, ids1) in zip(rs, rs[1:]):
            rows += [(d1, i, "rank", json.dumps(a), json.dumps(b), t, s) for i, a, b in diff_ranks(ids0, ids1, watched)]
    with db() as con:
        con.executemany("insert or replace into rival_changes values (?,?,?,?,?,?,?)", rows)
    return len(rows)


def _change_text(c):
    o, n = c["old"], c["new"]
    return {"title": lambda: f'renamed "{o}" → "{n}"',
            "subtitle": lambda: f'subtitle "{o}" → "{n}"',
            "version": lambda: f"shipped version {n} (was {o})",
            "release_notes": lambda: "new release notes",
            "price": lambda: f"price {o} → {n}",
            "rating_count": lambda: f"{'gained' if n > o else 'lost'} {abs(n - o)} rating{'s' if abs(n - o) != 1 else ''}",
            "rating_avg": lambda: f"average rating {o} → {n}",
            "screenshots": lambda: "changed its screenshots",
            "icon": lambda: "changed its icon (or re-uploaded it)",
            "rank": lambda: f'"{c["keyword"]}" ({c["store"]}): #{o} → #{n}'}[c["type"]]()


def rival_changes(app_id=None, since=None, types=None):
    """Stored change events, newest first. app_id: one tracked app, its rivals
    and its own keywords (rank moves); None = every app. since: YYYY-MM-DD
    (default 30 days ago). types: a list or comma-separated CHANGE_TYPES."""
    since = since or (dt.date.today() - dt.timedelta(days=30)).isoformat()
    dt.date.fromisoformat(since)  # ValueError on a bad date
    if isinstance(types, str):
        types = [t.strip() for t in types.split(",") if t.strip()]
    bad = set(types or []) - set(CHANGE_TYPES)
    if bad:
        raise ValueError(f"Unknown change type {', '.join(sorted(bad))}. Types: {', '.join(CHANGE_TYPES)}.")
    ids = kws = None
    if app_id:
        app_id = str(app_id)
        ids = {app_id} | {r["appId"] for r in rivals(app_id)}
        kws = set(tracked(app_id))
    q, args = "select day, app_id, type, old, new, keyword, store from rival_changes where day>=?", [since]
    if ids is not None:
        q, args = q + f" and app_id in ({','.join('?' * len(ids))})", args + sorted(ids)
    with db() as con:
        mine = {i: short_name(n) for i, n in con.execute("select id, name from apps")}
        names = {i: n for i, n in con.execute("select rival_id, name from rivals")}
        rows = con.execute(q + " order by day desc, app_id, type, keyword", args).fetchall()
    out = []
    for d, i, t, o, n, kw, s in rows:
        if (ids is not None and i not in ids) or (types and t not in types) or (t == "rank" and kws is not None and (kw, s) not in kws):
            continue
        if i not in names and i not in mine:
            continue  # an app no longer watched
        c = {"day": d, "appId": i, "type": t, "old": json.loads(o), "new": json.loads(n), "mine": i in mine}
        if t == "rank":
            c.update(keyword=kw, store=s)
        c["name"] = mine.get(i) or names.get(i) or i
        c["text"] = _change_text(c)
        out.append(c)
    return out


def rival_digest(app_id=None, end=None):
    """The week up to `end` (YYYY-MM-DD, default today), per app: listing
    changes, ratings gained, and the biggest rank moves; plus plain lines."""
    end_d = dt.date.fromisoformat(end) if end else dt.date.today()
    start = (end_d - dt.timedelta(days=6)).isoformat()
    per = {}
    for c in reversed(rival_changes(app_id, since=start)):  # oldest first
        if c["day"] > end_d.isoformat():
            continue
        a = per.setdefault(c["appId"], {"appId": c["appId"], "name": c["name"], "mine": c["mine"],
                                        "changes": [], "ratingsGained": 0, "rankMoves": []})
        if c["type"] == "rating_count":
            a["ratingsGained"] += c["new"] - c["old"]
        elif c["type"] == "rank":
            a["rankMoves"].append({k: c[k] for k in ("day", "keyword", "store", "old", "new")})
        else:
            a["changes"].append({k: c[k] for k in ("day", "type", "old", "new", "text")})
    lines = []
    for a in per.values():
        a["rankMoves"].sort(key=lambda m: -abs(m["old"] - m["new"]))
        a["rankMoves"] = a["rankMoves"][:5]
        bits = [x["text"] for x in a["changes"]]
        if a["ratingsGained"]:
            bits.append(f"{'+' if a['ratingsGained'] > 0 else ''}{a['ratingsGained']} ratings")
        bits += [f'"{m["keyword"]}" #{m["old"]} → #{m["new"]}' for m in a["rankMoves"][:3]]
        if bits:
            lines.append(f"{a['name']}: " + "; ".join(bits))
    return {"from": start, "to": end_d.isoformat(), "apps": list(per.values()), "lines": lines}


def rival_watch(app_id=None, fetch=False):
    """Each rival's latest name, version and ratings, and what changed day to
    day (only real snapshots; one day of data = nothing to compare yet)."""
    if fetch:
        try:
            snapshot_apps()
        except apple.Unavailable:
            pass
    with db() as con:
        if app_id:
            ids = [(str(app_id), None)] + [(r, n) for r, n in con.execute(
                "select rival_id, name from rivals where app_id=? order by rowid", (str(app_id),))]
        else:
            ids = [(i, None) for (i,) in con.execute("select id from apps")] + \
                  [(r, n) for r, n in con.execute("select rival_id, name from rivals order by rowid")]
        changes, latest = [], {}
        for i, label in ids:
            snaps = con.execute("select day, body from snapshot where app_id=? order by day desc", (i,)).fetchall()
            if not snaps:
                latest[i] = {"appId": i, "label": label or i, "days": 0, "mine": label is None}
                continue
            now = json.loads(snaps[0][1])
            who = label or short_name(now.get("trackName"))
            latest[i] = {"appId": i, "day": snaps[0][0], **now, "label": who, "days": len(snaps), "mine": label is None}
            for (d1, b1), (d0, b0) in zip(snaps, snaps[1:]):
                a, b = json.loads(b1), json.loads(b0)
                if a.get("trackName") != b.get("trackName"):
                    changes.append({"day": d1, "appId": i, "who": who,
                                    "text": f"renamed: \"{b.get('trackName')}\" → \"{a.get('trackName')}\""})
                if a.get("version") != b.get("version"):
                    changes.append({"day": d1, "appId": i, "who": who,
                                    "text": f"shipped version {a.get('version')} (was {b.get('version')})"})
                gained = (a.get("userRatingCount") or 0) - (b.get("userRatingCount") or 0)
                if gained:
                    changes.append({"day": d1, "appId": i, "who": who,
                                    "text": f"{'gained' if gained > 0 else 'lost'} {abs(gained)} rating{'s' if abs(gained) != 1 else ''}"})
    changes.sort(key=lambda c: c["day"], reverse=True)
    return {"changes": changes, "apps": latest}


# ── Nightly ──────────────────────────────────────────────────────────────

def nightly_extras(log=print):
    """After the rank reads: the top 10's ratings for difficulty (batched),
    rival snapshots, Apple Ads popularity (weekly), Apple's weekly top
    searches (weekly), metadata, and suggestions for each app."""
    log(f"Apple Ads popularity, tracked keywords: {refresh_exact(all_pairs(), log=log)}")
    by_store = {}
    for t, s in all_pairs():
        by_store.setdefault(s, []).extend((latest_ids(t, s) or [])[:10])
    for s, ids in by_store.items():
        try:
            apple.lookup(ids, s, max_age=20 * 3600)
        except apple.Unavailable as e:
            log(f"top-10 lookup ({s}): {e}")
    try:
        log(f"snapshots: {snapshot_apps()}")
    except apple.Unavailable as e:
        log(f"snapshots: {e}")
    log(f"rival changes: {detect_changes()}")  # rank moves from today's reads, even without a new snapshot
    try:
        auto_track_all(log)
    except Exception as e:  # noqa: BLE001
        log(f"auto-track: {e}")
    if not config.ADS_ORG_ID and not state("adsOrgs"):
        log(f"Apple Ads accounts: {discover_ads_orgs()}")
    for step, fn in (("Apple Ads popularity", refresh_ads_popularity),
                     *[(f"weekly top searches {s}", lambda s=s: refresh_weekly(s)) for s in sorted(by_store)]):
        try:
            log(f"{step}: {fn()}")
        except Exception as e:  # noqa: BLE001
            log(f"{step}: {e}")
    for (app_id,) in db().execute("select id from apps").fetchall():
        metadata(app_id)
        try:
            log(f"suggestions {app_id}: {len(compute_suggestions(app_id))}")
        except apple.Unavailable as e:
            log(f"suggestions {app_id}: {e}")
            break
    for n in niches():
        try:
            run_scan(n)
        except apple.Unavailable as e:
            log(f"scan {n}: {e}")
            break
    log(f"Apple Ads popularity, suggestions and scans: {refresh_exact(extra_pairs(), log=log)}")
