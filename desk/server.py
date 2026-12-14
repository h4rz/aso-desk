#!/usr/bin/env python3
"""ASO desk: one small, self-hosted web app.

Serves ui.html (with static/app.js and app.css) and a tiny JSON API on ASO_DESK_HOST:ASO_DESK_PORT (default
127.0.0.1:9090), and runs one background worker for everything that asks Apple:
new keywords (filled in at once), one-keyword refreshes, suggestions, idea
scans, and the daily run at NIGHTLY_HOUR (every keyword's App Store read,
then difficulty, rival snapshots, Apple Ads popularity and suggestions).
All Apple requests go through apple.py (paced 3 s apart, 300 per 24 hours).

Run: make run   (or .venv/bin/python desk/server.py)
Flags: --no-apple-ads (never sign in to Apple Ads), --no-nightly (no daily run).
"""

import datetime as dt
import ipaddress
import itertools
import json
import queue
import re
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apple  # noqa: E402
import apple_ads_auth  # noqa: E402
import config  # noqa: E402
import desk_core as core  # noqa: E402
import import_astro  # noqa: E402

ADDRESSES = config.HOSTS
PORT = config.PORT
NIGHTLY_HOUR = config.DAILY_HOUR

# ── Background work ──────────────────────────────────────────────────────

jobs = queue.PriorityQueue()
pending = {}  # job key -> label, while queued or running
failed = {}  # job key -> plain-English reason, until the job succeeds
_seq = itertools.count()
_lock = threading.Lock()
LOG = []


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    LOG.append(line)
    del LOG[:-200]


def enqueue(prio, *key, label=""):
    with _lock:
        if key in pending:
            return
        pending[key] = label or " ".join(map(str, key))
    jobs.put((prio, next(_seq), key))


def run_job(key):
    kind, *args = key
    if kind == "fill":
        core.fill(*args)
    elif kind == "refresh":
        core.fill(*args, force=True)
    elif kind == "collect":  # nightly: the read only; difficulty's lookups are batched afterwards
        term, store = args
        core.collect(term, store)
        if core.popularity(term, store, fetch=False)["value"] is None:
            core.popularity(term, store, fetch=True)
    elif kind == "sugg":
        core.compute_suggestions(args[0])
    elif kind == "scan":
        core.run_scan(args[0], max_age=0 if len(args) > 1 else 7 * 86400)
    elif kind == "lookup":  # names, icons and ratings for suggested rivals: one batched, paced request
        apple.lookup(list(args[1]), args[0])
    elif kind == "lookup-more":  # the ranking sheet's apps: batched (100 a request), paced, within the budget
        apple.lookup(list(args[1]), args[0], source="lookup-more")
    elif kind == "extras":
        core.nightly_extras(log)
    elif kind == "nightly-done":
        core.state("nightly", {**(core.state("nightly") or {}), "day": core.today(), "finished": time.time(),
                               "failed": len([k for k in failed if k[0] == "collect"])})
        log("nightly run finished")


def worker():
    while True:
        _, _, key = jobs.get()
        try:
            run_job(key)
            failed.pop(key, None)
        except apple.Unavailable as e:
            failed[key] = str(e)
            log(f"{key}: {e}")
        except Exception as e:  # noqa: BLE001 (one bad job must not stop the worker)
            failed[key] = str(e)[:200]
            log(f"{key}: {e}\n{traceback.format_exc()}")
        finally:
            with _lock:
                pending.pop(key, None)


def nightly():
    """Start the day's run once, at NIGHTLY_HOUR or later (also after a restart)."""
    while True:
        st = core.state("nightly") or {}
        if dt.datetime.now().hour >= NIGHTLY_HOUR and st.get("started") != core.today():
            core.state("nightly", {**st, "started": core.today()})
            log("nightly run started")
            for term, store in core.all_pairs():
                enqueue(5, "collect", term, store, label=f"Daily read: {term}")
            enqueue(6, "extras", label="Daily: difficulty, rivals, Apple Ads, suggestions")
            enqueue(7, "nightly-done", label="Daily run")
        time.sleep(60)


# ── API ──────────────────────────────────────────────────────────────────

def status():
    nf = apple.next_free()
    st = core.state("nightly") or {}
    with core.db() as con:
        ads = core.state("adsPop") or {}
        week = con.execute("select max(week) from weekly where store='us'").fetchone()[0]
    return {"appleUsed": apple.used(), "budget": apple.budget(), "nextFree": nf, "paused": apple.paused_until(),
            "nightly": st, "queue": list(pending.values())[:20], "queued": len(pending),
            "failed": [{"job": " ".join(map(str, k)), "why": v} for k, v in list(failed.items())[:20]],
            "adsPopAt": ads.get("ts"), "weeklyWeek": week, "log": LOG[-30:],
            "appleAds": apple_ads_auth.shared().status(),
            "adsOrgs": core.state("adsOrgs"), "adsOrgId": core.ads_org_id()}


def apps_payload():
    out = []
    watch = core.rival_watch()["apps"]
    for a in core.list_apps():
        rows = core.keyword_rows(a["appId"])
        a["topTen"] = sum(1 for r in rows if r["rank"] and r["rank"] <= 10)
        per = {}
        for r in rows:
            n = per.setdefault(r["store"], {"code": r["store"], "keywords": 0, "topTen": 0})
            n["keywords"] += 1
            n["topTen"] += 1 if r["rank"] and r["rank"] <= 10 else 0
        a["stores"] = sorted(per.values(), key=lambda x: (-x["keywords"], x["code"]))
        a["shortName"] = core.short_name(a["name"])
        a["autoTracked"] = core.auto_notice(a["appId"])  # the daily run's picks, until seen or undone
        a["ratings"] = watch.get(a["appId"], {}).get("userRatingCount")
        a["rivalList"] = [{**r, "ratings": watch.get(r["appId"], {}).get("userRatingCount"),
                           "icon": icon(r["appId"], watch)} for r in core.rivals(a["appId"])]
        out.append(a)
    return out


def icon(app_id, watch=None):
    """An app's icon: from its newest snapshot, else from the App Store lookup cache."""
    got = (watch or {}).get(str(app_id), {}).get("artworkUrl100")
    return got or (apple.cached_only("app", f"us|{app_id}") or {}).get("artworkUrl100")


def field(rows, key="top10", me=None):
    """{app id: {name, icon, ratings}} for the apps at the top of these rows' reads, their
    rivals and the app itself (lookup cache only)."""
    out = {}
    for s in {r["store"] for r in rows}:
        ids = {i for r in rows if r["store"] == s for i in r.get(key) or []}
        ids |= {str(x["appId"]) for r in rows if r["store"] == s for x in r.get("rivals") or []}
        if me:
            ids.add(str(me))
        out.update({i: {"name": c["name"], "icon": c["icon"], "ratings": c.get("ratings")}
                    for i, c in core.app_cards(ids, s).items() if i not in out})
    return out


_tried = {}


def ranking(app_id, term, store, offset, limit):
    """A keyword's full ranking, a page at a time. Apps the cache doesn't know yet
    are looked up in the background (one batched request per 100, within the budget)."""
    got = core.ranking(app_id, term, store, offset, limit)
    missing = tuple(got.pop("missing"))
    key = ("lookup-more", got["store"], missing)
    if missing and (key not in failed or time.time() - _tried.get(key, 0) > 600):  # a failed try waits 10 minutes
        _tried[key] = time.time()
        enqueue(3, *key, label=f"Looking up apps ranking for {got['term']}")
    got["lookingUp"] = bool(missing) and key in pending
    got["lookupError"] = failed.get(key) if missing else None
    return got


def icons(app_id):
    """{app id: icon url} for an app and its rivals."""
    watch = core.rival_watch(app_id)["apps"]
    return {i: icon(i, watch) for i in watch}


def listing(app_id):
    plan = core.app_plan(app_id)
    return {k: plan[k] for k in ("appId", "name", "meta", "opportunities", "keywordField", "titleIdeas")}


def ideas():
    return [{"niche": n, "scan": core.cached_scan(n), "scanning": ("scan", n) in pending or ("scan", n, "force") in pending}
            for n in core.niches()]


def rivals_page(app_id):
    watch = core.rival_watch(app_id)
    rows = core.keyword_rows(app_id)
    for i, w in watch["apps"].items():
        ranked = [r for r in rows if r["day"]]
        if i == str(app_id):
            continue
        ahead = sum(1 for r in ranked for x in r["rivals"] if x["appId"] == i and core._ahead(x["rank"], r["rank"]))
        behind = sum(1 for r in ranked for x in r["rivals"] if x["appId"] == i and core._ahead(r["rank"], x["rank"]))
        w["aheadOfMe"], w["behindMe"], w["keywords"] = ahead, behind, len(ranked)
    for i, w in watch["apps"].items():
        if not w.get("days"):  # no daily snapshot yet (just added): the App Store lookup cache, if it has one
            got = apple.cached_only("app", f"us|{i}") or {}
            w.update({k: got.get(k) for k in core.SNAP_KEYS if got.get(k) is not None and w.get(k) is None})
        w["artworkUrl100"] = icon(i, watch["apps"])
    return watch


def import_astro_route(body):
    """{"action": "detect"} lists Astro files on this Mac; "preview" counts what a
    file holds without writing; "run" imports it. "path" defaults to the newest found."""
    action = body.get("action", "detect")
    if action not in ("detect", "preview", "run"):
        raise ValueError("action is detect, preview or run")
    found = import_astro.find_stores() if action == "detect" or not body.get("path") else []
    if action == "detect":
        return {"stores": found}
    path = body.get("path") or (found[0]["path"] if found else None)
    if not path:
        raise ValueError("No Astro database found on this Mac. Pick the file instead.")
    r = import_astro.run(path, dry_run=action == "preview")
    log(f"Astro import ({action}): {r['found']}")
    return {**r, "lines": import_astro.summary_lines(r)}


def suggested_rivals(app_id, store=None):
    got = core.suggested_rivals(app_id, store=store)
    missing = tuple(got.pop("missing"))
    key = ("lookup", "us", missing)
    if missing and key not in failed:
        enqueue(3, *key, label="Looking up suggested rivals")
    got["lookingUp"] = bool(missing) and key in pending
    return got


def app_search(q):
    """Find an app to track by App Store link, id or name (US store). A name is
    one paced App Store search (cached a week), then one lookup for the first 8."""
    q = (q or "").strip()
    if not q:
        return {"query": q, "results": []}
    m = re.search(r"id(\d{6,})", q) or re.fullmatch(r"(\d{6,})", q)
    ids = [int(m.group(1))] if m else apple.search(q, "us")["ids"][:8]
    found = apple.lookup(ids, "us") if ids else []
    return {"query": q, "results": [{"appId": str(a["trackId"]), "name": a.get("trackName"), "seller": a.get("sellerName"),
                                     "icon": a.get("artworkUrl100"), "ratings": a.get("userRatingCount"),
                                     "rating": a.get("averageUserRating")} for a in found]}


def stores():
    return [{"code": c, "name": s["name"]} for c, s in sorted(apple.STORES.items(), key=lambda x: x[1]["name"]) if s["sf"]]


def q1(qs, k, default=None):
    return qs.get(k, [default])[0]


def get(path, qs):
    if path == "/api/status":
        return status()
    if path == "/api/apps":
        return apps_payload()
    if path == "/api/stores":
        return stores()
    if path == "/api/keywords":
        app = q1(qs, "app")
        rows = core.keyword_rows(app, q1(qs, "store") or None, int(q1(qs, "days", 30)))
        return {"rows": rows, "icons": icons(app), "field": field(rows, me=app),
                "filling": [k[1:] for k in pending if k[0] in ("fill", "refresh")]}
    if path == "/api/keywords/table":
        got = core.keyword_page(q1(qs, "app") or None, q1(qs, "store") or None, q1(qs, "source") or None,
                                q1(qs, "sort") or "keyword", q1(qs, "order") or "", q1(qs, "limit") or 50,
                                q1(qs, "offset") or 0)
        got["field"] = field(got["rows"], "top")
        return got
    if path == "/api/ranking":
        return ranking(q1(qs, "app"), q1(qs, "term"), q1(qs, "store", "us"), q1(qs, "offset", 0), q1(qs, "limit", 50))
    if path == "/api/refresh":
        return core.refresh_progress(queued=sum(1 for k in list(pending) if k[0] == "collect"))
    if path == "/api/settings":
        return core.settings()
    if path == "/api/history":
        return core.imported_history(q1(qs, "app"), q1(qs, "keyword"), q1(qs, "store"), q1(qs, "kind"), q1(qs, "source"))
    if path == "/api/groups":
        return core.groups(q1(qs, "kind"))
    if path == "/api/keyword":
        app = q1(qs, "app")
        d = core.keyword_detail(app, q1(qs, "term"), q1(qs, "store", "us"), int(q1(qs, "days", 30)))
        d["appName"] = core.short_name(core.app_info(app)["name"])
        return d
    if path == "/api/listing":
        return listing(q1(qs, "app"))
    if path == "/api/suggestions":
        app = q1(qs, "app")
        got = core.cached_suggestions(app)
        if got is None:
            enqueue(3, "sugg", app, label="Finding suggestions")
        return {"items": got["items"] if got else None, "at": got["at"] if got else None,
                "computing": ("sugg", app) in pending}
    if path == "/api/ideas":
        return ideas()
    if path == "/api/rivals":
        return rivals_page(q1(qs, "app"))
    if path == "/api/rivals/changes":
        return {"changes": core.rival_changes(q1(qs, "app") or None, q1(qs, "since") or None, q1(qs, "type") or None)}
    if path == "/api/rivals/digest":
        return core.rival_digest(q1(qs, "app") or None, q1(qs, "end") or None)
    if path == "/api/rivals/suggested":
        return suggested_rivals(q1(qs, "app"), q1(qs, "store") or None)
    if path == "/api/appsearch":
        return app_search(q1(qs, "q"))
    if path == "/api/prefs":
        return core.prefs()
    raise KeyError(path)


def post(path, body):
    app = body.get("app")
    if path == "/api/apps":
        out = core.add_app(body["appId"], body.get("store", "us"))
        try:
            core.snapshot_apps()
        except apple.Unavailable:
            pass
        return out
    if path == "/api/apps/remove":
        return core.remove_app(body["appId"])
    if path == "/api/keywords":
        kws = body.get("keywords") or []
        if isinstance(kws, str):
            kws = [k for k in kws.replace("\n", ",").split(",")]
        store = core.store_ok(body.get("store", "us"))
        terms = core.add_keywords(app, kws, store)
        for t in terms:
            enqueue(0, "fill", t, store, label=f"Adding {t}")
        return {"added": terms, "store": store}
    if path == "/api/keywords/remove":
        return {"removed": core.remove_keywords(app, body["keywords"], body.get("store"))}
    if path == "/api/keywords/refresh":
        enqueue(0, "refresh", core.norm(body["keyword"]), body.get("store", "us"), label=f"Refreshing {body['keyword']}")
        return {"queued": True}
    if path == "/api/keywords/move":
        new = core.move_keyword(app, body["keyword"], body["from"], body["to"])
        enqueue(0, "fill", core.norm(body["keyword"]), new, label=f"Adding {body['keyword']}")
        return {"store": new}
    if path == "/api/rivals":
        return core.add_rival(app, body["rivalId"], body.get("name"))
    if path == "/api/rivals/remove":
        return {"removed": core.remove_rival(app, body["rivalId"])}
    if path == "/api/rivals/dismiss":
        return core.dismiss_rival(app, body["rivalId"])
    if path == "/api/rivals/undismiss":
        return core.undismiss_rival(app, body["rivalId"])
    if path == "/api/rivals/track-direct":  # "Track all direct rivals": every one shown, no cap
        return {"added": core.track_direct(app)}
    if path == "/api/rivals/auto-seen":  # {"app", "undo": bool}: hide the auto-track notice, or undo it
        return core.auto_notice_seen(app, bool(body.get("undo")))
    if path == "/api/prefs":
        return core.save_prefs(body)
    if path == "/api/niches":
        n = core.add_niche(body["name"])
        enqueue(4, "scan", n, label=f"Scanning {n}")
        return {"niche": n}
    if path == "/api/niches/remove":
        return {"removed": core.remove_niche(body["name"])}
    if path == "/api/niches/rescan":
        enqueue(4, "scan", core.norm(body["name"]), "force", label=f"Scanning {body['name']}")
        return {"queued": True}
    if path == "/api/ads/signin":
        return apple_ads_auth.shared().sign_in_now()
    if path == "/api/ads/code":
        return apple_ads_auth.shared().submit_code(body.get("code"))
    if path == "/api/ads/connect":
        return apple_ads_auth.shared().connect(body.get("appleId"), body.get("password"))
    if path == "/api/ads/disconnect":
        return apple_ads_auth.shared().disconnect()
    if path == "/api/settings":
        return core.save_settings(body)
    if path == "/api/import/astro":
        return import_astro_route(body)
    if path == "/api/ads/org":
        return core.pick_ads_org(body.get("orgId"))
    if path == "/api/suggestions/refresh":
        enqueue(3, "sugg", app, label="Finding suggestions")
        return {"queued": True}
    raise KeyError(path)


# Routes that take or delete the Apple ID's password.
LOCAL_ONLY = ("/api/ads/connect", "/api/ads/disconnect", "/api/import/astro")  # passwords, files on this Mac
LOOPBACK_NAMES = ("localhost",)


def _loopback(host):
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return host.lower() in LOOPBACK_NAMES
    return ip.is_loopback or bool(getattr(ip, "ipv4_mapped", None) and ip.ipv4_mapped.is_loopback)


def local_only_refusal(client_ip, host_header, content_type, allow_remote=False):
    """Why the password routes refuse a request (None = allowed). The API has no
    login, so: the request must come from this machine (else anyone who can reach
    the desk could plant or remove the Apple ID, and the password would cross the
    network in plain HTTP), unless ASO_DESK_ALLOW_REMOTE_CONNECT=1; its Host must
    be a loopback name (stops a web page reaching it by DNS rebinding); and it
    must be JSON (a web page can't send that cross-site without the CORS check,
    which this server never passes)."""
    if (content_type or "").split(";")[0].strip().lower() != "application/json":
        return "Send JSON (Content-Type: application/json)."
    if allow_remote:
        return None
    host = (host_header or "").rsplit(":", 1)[0] if not (host_header or "").endswith("]") else host_header
    if not _loopback(client_ip) or not _loopback(host or ""):
        return ("This works only from the Mac the desk runs on (http://127.0.0.1). "
                "To allow it from elsewhere, set ASO_DESK_ALLOW_REMOTE_CONNECT=1.")
    return None


# Installable as an app (Chrome, Edge; Safari's Add to Dock / Home Screen). Browsers
# allow installing only from a secure origin, which includes http://127.0.0.1 and localhost.
MANIFEST = {"id": "/", "name": "ASO desk", "short_name": "ASO desk", "description": "Self-hosted App Store Optimization",
            "display": "standalone", "start_url": "/", "scope": "/", "background_color": "#1b1b1f",
            "theme_color": "#1b1b1f",
            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "/icon-maskable.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
                      {"src": "/static/logo.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}]}


# The web app's own files (a fixed list: nothing else on disk is served).
STATIC = {"/static/app.js": "text/javascript; charset=utf-8", "/static/app.css": "text/css; charset=utf-8",
          "/static/logo.svg": "image/svg+xml"}
# The logo as PNG (made from static/logo.svg): favicon fallback, home screen and install icons.
ICONS = {"/icon.png": "icon.png", "/icon-192.png": "icon-192.png", "/icon-32.png": "icon-32.png",
         "/icon-maskable.png": "icon-maskable.png", "/apple-touch-icon.png": "apple-touch-icon.png"}


class Server(ThreadingHTTPServer):
    # The page fires many requests at once; behind a reverse proxy (HTTP/2 or 3 in front,
    # a new connection per request behind) the default backlog of 5 resets the extras.
    request_queue_size = 128


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep the log for our own lines
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self.send(200, (HERE / "ui.html").read_bytes(), "text/html; charset=utf-8")
        if u.path in STATIC:
            return self.send(200, (HERE / u.path.lstrip("/")).read_bytes(), STATIC[u.path])
        if u.path in ICONS:
            return self.send(200, (HERE / ICONS[u.path]).read_bytes(), "image/png")
        if u.path == "/manifest.json":
            return self.send(200, MANIFEST, "application/manifest+json")
        self.handle_api(lambda: get(u.path, parse_qs(u.query)))

    def do_POST(self):
        path = urlparse(self.path).path
        if path in LOCAL_ONLY:
            why = local_only_refusal(self.client_address[0], self.headers.get("Host"), self.headers.get("Content-Type"),
                                     config.ALLOW_REMOTE_CONNECT)
            if why:
                return self.send(403, {"error": why})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            return self.send(400, {"error": "That wasn't valid JSON."})
        self.handle_api(lambda: post(path, body))

    def handle_api(self, fn):
        try:
            self.send(200, fn())
        except KeyError as e:
            self.send(404, {"error": str(e).strip("'")})
        except (ValueError, apple.Unavailable, apple_ads_auth.SignInError) as e:
            self.send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            log(f"{self.path}: {e}\n{traceback.format_exc()}")
            self.send(500, {"error": str(e)[:300]})


def main():
    core.db()
    ads = apple_ads_auth.shared(owner=True)
    ads.log = log
    ads.after_sign_in = lambda: log(f"Apple Ads accounts: {core.discover_ads_orgs()}")
    if "--no-apple-ads" not in sys.argv:
        ads.start()
    threading.Thread(target=worker, daemon=True).start()
    if "--no-nightly" not in sys.argv:
        threading.Thread(target=nightly, daemon=True).start()
    # Listen on every address; one that isn't up yet (a VPN after a reboot) is retried each 30 s.
    waiting = list(ADDRESSES)
    while True:
        for addr in list(waiting):
            try:
                s = Server((addr, PORT), Handler)
            except OSError as e:
                if not getattr(main, "warned", None):
                    log(f"can't listen on {addr}:{PORT} yet: {e}")
                continue
            waiting.remove(addr)
            threading.Thread(target=s.serve_forever, daemon=True).start()
            log(f"ASO desk on http://{addr}:{PORT}")
        main.warned = True
        if not waiting:
            break
        time.sleep(30)
    threading.Event().wait()


if __name__ == "__main__":
    main()
