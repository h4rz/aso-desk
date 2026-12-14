"""MCP server for the ASO desk, over stdio: apps, keywords, ranks, rivals,
popularity, difficulty, suggestions, idea scans and listing plans.

Everything comes from the desk's database (ASO_DESK_DATA_DIR/desk.sqlite)
through desk/desk_core.py, the same data the web app (desk/server.py) shows. Apple requests are paced across
processes by desk/apple.py, so this can run while the web app does. Tools
run on a worker thread because the database and Apple calls are blocking.
"""

import functools
import sys
import time
from pathlib import Path

import anyio
from mcp.server import MCPServer

sys.path.insert(0, str(Path(__file__).with_name("desk")))
import apple  # noqa: E402
import desk_core as desk  # noqa: E402

mcp = MCPServer("aso")


def threaded(fn):
    @functools.wraps(fn)
    async def run(*args, **kwargs):
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
    return run


def _brief(r):
    p = r["popularity"]
    return {"keyword": r["keyword"], "store": r["store"], "rank": r["rank"], "previousRank": r["previousRank"],
            "trend": r["trend"], "day": r["day"], "popularity": p["value"], "popularitySource": p["source"],
            "plusMinus": p["plusMinus"], "difficulty": r["difficulty"]["score"]}


@mcp.tool()
@threaded
def list_apps() -> list[dict]:
    """Tracked apps with keyword and rival counts."""
    return desk.list_apps()


@mcp.tool()
@threaded
def add_app(app_id: str, store: str = "us") -> dict:
    """Track an App Store app by its numeric ID (e.g. '123456789') or App Store link."""
    return desk.add_app(app_id, store)


@mcp.tool()
@threaded
def get_app_keywords(app_id: str, store: str = "") -> list[dict]:
    """Each tracked keyword's latest rank (None = not in the App Store's list,
    which runs to about 250 apps), previous rank, popularity (5-100, Apple's
    scale; popularitySource "apple" = Apple's own number, "apple-weekly" =
    Apple's weekly list adjusted, "estimate" = ours, ±plusMinus) and
    difficulty (0-100). store: a country code like "us", or "" for all."""
    return [_brief(r) for r in desk.keyword_rows(app_id, store or None)]


@mcp.tool()
@threaded
def add_keywords(app_id: str, keywords: list[str], store: str = "us") -> list[dict]:
    """Track keywords for an app in one App Store country and measure them now
    (rank, difficulty, popularity). A few seconds per keyword (paced App Store
    requests); they refresh daily after that."""
    out = []
    for t in desk.add_keywords(app_id, keywords, store):
        try:
            out.append(desk.fill(t, desk.store_ok(store)))
        except apple.Unavailable as e:
            out.append({"keyword": t, "store": store, "note": f"tracked; measuring later: {e}"})
    have = {o["keyword"] for o in out}
    rows = {r["keyword"]: _brief(r) for r in desk.keyword_rows(app_id, desk.store_ok(store)) if r["keyword"] in have}
    return [rows.get(o["keyword"], o) | ({"note": o["note"]} if "note" in o else {}) for o in out]


@mcp.tool()
@threaded
def remove_keywords(app_id: str, keywords: list[str], store: str = "") -> dict:
    """Stop tracking keywords for an app (all countries, or one store).
    The daily reads stay saved. List the keywords to the user and get a yes first."""
    return {"deleted": desk.remove_keywords(app_id, keywords, store or None)}


@mcp.tool()
@threaded
def get_keyword_history(app_id: str, keyword: str, store: str = "us", days: int = 30) -> list[dict]:
    """Daily rank for one keyword, oldest first (from the daily App Store reads)."""
    return desk.keyword_history(app_id, keyword, store, days)


@mcp.tool()
@threaded
def get_rival_report(app_id: str, store: str = "") -> list[dict]:
    """Per keyword: my rank and each rival's from the same App Store read,
    today and the read before, plus which rivals passed me and which I passed."""
    return desk.rival_report(app_id, store or None)


@mcp.tool()
@threaded
def suggest_rivals(app_id: str, store: str = "") -> dict:
    """Apps ranking above mine on my keywords that I don't track yet, from the
    reads already stored (no App Store request). Each has a kind, in this order:
    "direct" (same niche, similar size, overlaps on 25%+ of my keywords),
    "beatable" (weak: few ratings, stale or far smaller), "big" (many times my
    size), "adjacent" (another niche, a few keywords), plus a one-line reason,
    the developer and the keywords it beats me on. kind is null until its
    details are looked up (the web app queues that)."""
    got = desk.suggested_rivals(app_id, store=store or None)
    got.pop("missing", None)
    return got


@mcp.tool()
@threaded
def set_rivals(app_id: str, rivals: list[dict]) -> dict:
    """Replace an app's rival list. rivals: [{"appId": "123", "name": "Name"}].
    Rival ranks need no extra tracking: they come from the reads of my keywords."""
    return desk.set_rivals(app_id, rivals)


@mcp.tool()
@threaded
def get_rival_changes(app_id: str = "", since: str = "", type: str = "", weekly_digest: bool = False) -> dict:
    """What rivals changed, from the daily listing snapshots and keyword reads:
    type title, subtitle (only once seen in a search), version, release_notes,
    price, rating_count, rating_avg, screenshots, icon, or rank (a move of 5+
    places on one of your keywords), each with old and new value and day.
    app_id: one of your apps (its rivals, itself and its keywords), "" = all.
    since: YYYY-MM-DD (default 30 days ago). type: comma-separated, "" = all.
    weekly_digest: instead, the last 7 days summed up per app."""
    if weekly_digest:
        return desk.rival_digest(app_id or None)
    return {"changes": desk.rival_changes(app_id or None, since or None, type or None)}


@mcp.tool()
@threaded
def keyword_popularity(keyword: str, store: str = "us") -> dict:
    """How many people search a keyword (5-100, Apple's scale). source "apple" =
    Apple Ads' own exact value (asOf = the day it was read; read live through
    the desk's Apple Ads sign-in when that's up, else the last one cached); "apple-weekly" = Apple's weekly top searches, adjusted
    (±plusMinus); "estimate" = our autocomplete-based guess (±plusMinus).
    May take ~15 s for a new keyword (paced App Store requests)."""
    p = desk.popularity(keyword, desk.store_ok(store))
    p.pop("signal", None)
    return p


@mcp.tool()
@threaded
def keyword_difficulty(keyword: str, store: str = "us") -> dict:
    """How hard it is to reach the top 10 for a keyword (0-100, ours), with a
    one-line reason and the top 10 apps' ratings and names."""
    return desk.difficulty(keyword, desk.store_ok(store))


@mcp.tool()
@threaded
def keyword_suggestions(app_id: str) -> list[dict]:
    """New keyword ideas for one of your tracked apps (US), checked to show the same
    kind of apps in search and scored by searches vs difficulty. Uses today's
    list when there is one; otherwise finds them (a few minutes, paced)."""
    got = desk.cached_suggestions(app_id)
    if got and got["at"] > time.time() - 86400:
        return got["items"]
    return desk.compute_suggestions(app_id)


@mcp.tool()
@threaded
def idea_scan(niche: str) -> dict:
    """Scan an app-idea niche (e.g. "sleep sounds"): the searches people type,
    their popularity and difficulty, the top apps, and where the gap is.
    Takes a few minutes for a new niche (paced App Store requests)."""
    return desk.run_scan(niche)


@mcp.tool()
@threaded
def app_plan(app_id: str) -> dict:
    """Everything for one app: rank and trend per keyword, rivals, best
    opportunities, a ready-to-paste keyword field and title/subtitle ideas
    next to the live metadata (read-only from App Store Connect, when the
    optional asc CLI is set up)."""
    plan = desk.app_plan(app_id)
    plan["keywords"] = [_brief(r) | {"rivals": r["rivals"], "passedMe": r["passedMe"], "iPassed": r["iPassed"]}
                        for r in plan["keywords"]]
    return plan


if __name__ == "__main__":
    mcp.run()
