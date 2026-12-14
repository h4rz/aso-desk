#!/usr/bin/env python3
"""Calls every tool of ../mcp_server.py over a real stdio MCP session, offline.

The server runs against a throwaway data folder seeded with made-up apps,
keywords and App Store reads, with ASO_DESK_OFFLINE=1 (no request ever goes
to Apple) and ASO_DESK_USE_ASC=0 (no App Store Connect calls).
Run: make test   (or .venv/bin/python tests/test_mcp.py)"""

import datetime as dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.TemporaryDirectory(prefix="aso-desk-test-")
ENV = {"ASO_DESK_DATA_DIR": TMP.name, "ASO_DESK_OFFLINE": "1", "ASO_DESK_USE_ASC": "0"}
os.environ.update(ENV)  # before importing the desk, so the seed goes to the same folder
sys.path.insert(0, str(ROOT / "desk"))

import anyio  # noqa: E402
from mcp import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

import desk_core  # noqa: E402

APP, OTHER, RIVAL = "100000001", "100000002", "100000003"
FILLER = list(range(200000001, 200000020))
TOOLS = {"list_apps", "add_app", "get_app_keywords", "add_keywords", "remove_keywords", "get_keyword_history",
         "get_rival_report", "set_rivals", "keyword_popularity", "keyword_difficulty", "keyword_suggestions",
         "idea_scan", "app_plan", "get_rival_changes", "suggest_rivals"}


def seed():
    """Made-up data, shaped like what the desk stores after real reads."""
    con = desk_core.db()
    now = time.time()
    names = {int(APP): "Test Habit App", int(OTHER): "Other Test App", int(RIVAL): "Rival Test App"}
    with con:
        for i, name in names.items():
            body = {"trackId": i, "trackName": name, "sellerName": "Test Seller", "userRatingCount": 1200,
                    "averageUserRating": 4.5, "currentVersionReleaseDate": "2026-11-01T00:00:00Z",
                    "releaseDate": "2025-01-01T00:00:00Z", "version": "1.0", "artworkUrl100": None, "_ts": now}
            con.execute("insert or replace into cache values ('app',?,?,?)", (f"us|{i}", now, json.dumps(body)))
        for k, i in enumerate(FILLER):
            body = {"trackId": i, "trackName": f"Filler App {k}", "userRatingCount": 10 ** (k % 5), "_ts": now,
                    "currentVersionReleaseDate": "2026-10-01T00:00:00Z"}
            con.execute("insert or replace into cache values ('app',?,?,?)", (f"us|{i}", now, json.dumps(body)))
        con.execute("insert into apps values (?,?,?,?,?)", (APP, names[int(APP)], "Test Seller", None, "2026-01-01"))
        con.execute("insert into rivals values (?,?,?)", (APP, RIVAL, "Rival Test App"))
        today = dt.date.today()
        for term in ("habit tracker", "daily habits"):
            con.execute("insert into keywords values (?,?,?,?)", (APP, term, "us", "2026-01-01"))
            for back, order in ((1, [int(RIVAL), *FILLER[:5], int(APP)]), (0, [*FILLER[:3], int(APP), int(RIVAL)])):
                day = (today - dt.timedelta(days=back)).isoformat()
                con.execute("insert into reads values (?,?,?,?,?)", (term, "us", day, now, json.dumps(order + FILLER[5:])))
        con.execute("insert into ads_pop values (?,?,?,?)", ("habit tracker", "us", 42, now))


async def main():
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "mcp_server.py")],
                                   env={**os.environ, **ENV})
    ok = True
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        names = sorted(t.name for t in (await s.list_tools()).tools)
        print("tools:", ", ".join(names))

        async def call(name, **args):
            nonlocal ok
            res = await s.call_tool(name, args)
            text = "".join(c.text for c in res.content if hasattr(c, "text"))
            status = "FAIL" if res.is_error else "ok"
            ok &= not res.is_error
            print(f"{status:4} {name}({', '.join(f'{k}={v!r}' for k, v in args.items())}) -> {text[:140]}")
            try:
                return json.loads(text)
            except ValueError:
                return text

        def check(cond, what):
            nonlocal ok
            if not cond:
                ok = False
                print("FAIL", what)

        def txt(x):  # a tool's answer as text (a list may arrive as several JSON items)
            return x if isinstance(x, str) else json.dumps(x)

        check(APP in txt(await call("list_apps")), "list_apps has the seeded app")
        await call("add_app", app_id=OTHER)
        kws = await call("get_app_keywords", app_id=APP)
        check("habit tracker" in txt(kws), "get_app_keywords has the seeded keyword")
        check('"rank": 4' in txt(kws), "rank 4 from today's seeded read")
        await call("add_keywords", app_id=OTHER, keywords=["mcp test keyword"], store="gb")
        await call("remove_keywords", app_id=OTHER, keywords=["mcp test keyword"], store="gb")
        await call("get_keyword_history", app_id=APP, keyword="habit tracker")
        await call("get_rival_report", app_id=APP)
        sug = await call("suggest_rivals", app_id=APP)
        check(isinstance(sug, dict) and "items" in sug and "missing" not in sug, "suggested rivals without the lookup queue")
        await call("set_rivals", app_id=APP, rivals=[{"appId": RIVAL, "name": "Rival Test App"}])
        pop = await call("keyword_popularity", keyword="habit tracker")
        check(isinstance(pop, dict) and pop.get("value") == 42 and pop.get("source") == "apple", "exact popularity from the seed")
        await call("keyword_difficulty", keyword="habit tracker")
        await call("keyword_suggestions", app_id=APP)
        await call("idea_scan", niche="habit")
        await call("app_plan", app_id=APP)
        ch = await call("get_rival_changes", app_id=APP)
        check(isinstance(ch, dict) and "changes" in ch, "get_rival_changes answers")
        dg = await call("get_rival_changes", app_id=APP, weekly_digest=True)
        check(isinstance(dg, dict) and "lines" in dg, "get_rival_changes weekly digest")
        missing = TOOLS - set(names)
        if missing:
            ok = False
            print("missing tools:", missing)
    print("ALL PASSED" if ok else "SOME FAILED")
    return ok


if __name__ == "__main__":
    seed()
    try:
        passed = anyio.run(main)
    finally:
        TMP.cleanup()
    sys.exit(0 if passed else 1)
