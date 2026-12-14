#!/usr/bin/env python3
"""Query timings at scale, on synthetic data (no request goes to Apple).

100 apps, 2 rivals each, 3,000 tracked keyword rows over 1,500 unique
(keyword, store) pairs, 30 days of App Store reads (200 apps each), daily
snapshots, a year of Apple request log. Seeds a throwaway data folder, then
prints the median time of the desk's hot queries.
Run: make bench   (or .venv/bin/python tests/bench_scale.py [--no-indexes])"""

import datetime as dt
import json
import os
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.TemporaryDirectory(prefix="aso-desk-bench-")
os.environ.update({"ASO_DESK_DATA_DIR": TMP.name, "ASO_DESK_OFFLINE": "1", "ASO_DESK_USE_ASC": "0"})
sys.path.insert(0, str(ROOT / "desk"))

import apple  # noqa: E402
import desk_core as core  # noqa: E402
import server  # noqa: E402

APPS, PER_APP, PAIRS, DAYS, LIST = 100, 30, 1500, 30, 200


def seed():
    rnd = random.Random(7)
    con = core.db()
    now, today = time.time(), dt.date.today()
    apps = [str(300000000 + i) for i in range(APPS)]
    rivals = [str(400000000 + i) for i in range(APPS * 2)]
    pool = [int(x) for x in apps + rivals] + list(range(500000000, 500003000))
    pairs = [(f"term {i}", "us" if i % 3 else "gb") for i in range(PAIRS)]
    with con:
        for i, a in enumerate(apps):
            con.execute("insert into apps values (?,?,?,?,?)", (a, f"App {i}", "Seller", None, "2026-01-01"))
            for r in rivals[2 * i:2 * i + 2]:
                con.execute("insert into rivals values (?,?,?)", (a, r, f"Rival {r}"))
            for t, s in (pairs[(i * PER_APP // 2 + k) % PAIRS] for k in range(PER_APP)):  # each pair tracked by 2 apps
                con.execute("insert or ignore into keywords values (?,?,?,?)", (a, t, s, "2026-01-01"))
        rows = []
        for t, s in pairs:
            ids = rnd.sample(pool, LIST)
            for back in range(DAYS):
                rnd.shuffle(ids[:40])
                rows.append((t, s, (today - dt.timedelta(days=back)).isoformat(), now, json.dumps(ids)))
        con.executemany("insert or replace into reads values (?,?,?,?,?)", rows)
        con.executemany("insert or replace into ads_pop values (?,?,?,?)",
                        [(t, s, rnd.randint(5, 80), now) for t, s in pairs[::2]])
        con.executemany("insert or replace into cache values ('app',?,?,?)",
                        [(f"{s}|{i}", now, json.dumps({"trackId": i, "trackName": f"App {i}", "userRatingCount": rnd.randint(0, 10 ** 5),
                                                       "currentVersionReleaseDate": "2026-10-01T00:00:00Z", "_ts": now}))
                         for i in pool for s in ("us", "gb")])
        snaps = []
        for a in apps + rivals:
            for back in range(DAYS):
                snaps.append(((today - dt.timedelta(days=back)).isoformat(), a, json.dumps(
                    {"trackName": f"App {a}", "version": f"1.{back // 7}", "userRatingCount": 1000 - back, "averageUserRating": 4.5,
                     "screenshotsHash": "x", "iconUrl": "u", "price": 0.0, "releaseNotes": f"n{back // 7}"})))
        con.executemany("insert or replace into snapshot values (?,?,?)", snaps)
        con.executemany("insert into req values (?,?,?)", [(now - k * 290, "search", 200) for k in range(110000)])
    core.detect_changes(days=DAYS)  # every event of the 30 days, as the old default would have stored
    n = con.execute("select count(*) from keywords").fetchone()[0]
    return apps, n


def timed(fn, runs=5):
    out = []
    for _ in range(runs):
        t = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t)
    return statistics.median(out) * 1000


def main():
    t = time.perf_counter()
    apps, n = seed()
    if "--no-indexes" in sys.argv:  # to see what the indexes alone are worth
        with core.db() as con:
            for (name,) in con.execute("select name from sqlite_master where type='index' and sql is not null").fetchall():
                con.execute(f"drop index {name}")
        print("indexes dropped")
    print(f"seeded {n} keyword rows, {len(core.all_pairs())} unique pairs, {APPS} apps in {time.perf_counter() - t:.1f}s")
    a = apps[0]
    cases = [
        ("keyword table, one app (30 rows)", lambda: core.keyword_rows(a)),
        ("rival watch, one app", lambda: core.rival_watch(a)),
        ("rival changes, one app, 30 days", lambda: core.rival_changes(a)),
        ("status (budget, pauses)", lambda: (apple.used(), apple.next_free(), apple.paused_until())),
        ("detect changes (nightly)", lambda: core.detect_changes()),
    ]
    if hasattr(core, "keyword_page"):
        cases += [
            ("keyword page, all apps, by rank, 50", lambda: core.keyword_page(sort="rank", limit=50)),
            ("keyword page, all apps, by popularity, offset 2000", lambda: core.keyword_page(sort="popularity", offset=2000)),
            ("keyword page, one app, source=apple", lambda: core.keyword_page(app_id=a, source="apple")),
            ("refresh progress", lambda: core.refresh_progress()),
        ]
    else:
        cases.append(("all keyword rows, every app (3,000)", lambda: [core.keyword_rows(x) for x in apps]))
    for name, fn in cases:
        runs = 1 if "every app" in name or "nightly" in name else 5
        print(f"{name:52} {timed(fn, runs):9.1f} ms")


if __name__ == "__main__":
    try:
        main()
    finally:
        TMP.cleanup()
