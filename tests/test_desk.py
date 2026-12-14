#!/usr/bin/env python3
"""Offline tests for the rival change tracker (synthetic snapshots and reads),
Apple Ads org discovery (a fake `asc`) and the guard on the password routes.
Runs against a throwaway data folder with ASO_DESK_OFFLINE=1: no request goes to Apple.
Run: make test   (or .venv/bin/python tests/test_desk.py)"""

import datetime as dt
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.TemporaryDirectory(prefix="aso-desk-test-")
os.environ.update({"ASO_DESK_DATA_DIR": TMP.name, "ASO_DESK_OFFLINE": "1", "ASO_DESK_USE_ASC": "0"})
sys.path.insert(0, str(ROOT / "desk"))

import apple  # noqa: E402
import desk_core as core  # noqa: E402
import server  # noqa: E402

APP, RIVAL, OTHER = "100000001", "100000003", "100000009"  # made-up ids
FILL = list(range(200000001, 200000030))


def day(back):
    return (dt.date.today() - dt.timedelta(days=back)).isoformat()


def snap(**kw):
    base = {"trackName": "Rival Test App", "subtitle": None, "version": "1.0", "releaseNotes": "Fixes.", "price": 0.0,
            "userRatingCount": 100, "averageUserRating": 4.51, "screenshotsHash": "aaaa", "iconUrl": "https://x/1.png"}
    return {**base, **kw}


class Diff(unittest.TestCase):
    def test_every_field(self):
        old = snap(subtitle="Track habits")
        new = snap(trackName="Rival: Habits", subtitle="Build habits", version="1.1", releaseNotes="New widgets.",
                   price=2.99, userRatingCount=112, averageUserRating=4.66, screenshotsHash="bbbb", iconUrl="https://x/2.png")
        got = {t: (a, b) for t, a, b in core.diff_snapshots(old, new)}
        self.assertEqual(set(got), set(core.CHANGE_FIELDS))
        self.assertEqual(got["rating_avg"], (4.5, 4.7))
        self.assertEqual(got["rating_count"], (100, 112))

    def test_missing_fields_and_noise_are_not_changes(self):
        self.assertEqual(core.diff_snapshots(snap(subtitle="A"), snap(subtitle=None)), [])
        self.assertEqual(core.diff_snapshots({"trackName": "X"}, snap(trackName="X")), [])  # an older, smaller snapshot
        self.assertEqual(core.diff_snapshots(snap(averageUserRating=4.51), snap(averageUserRating=4.54)), [])

    def test_rank_jumps(self):
        a, b = 300000001, 300000002
        before = FILL[:2] + [a] + FILL[2:20] + [b]  # a #3, b #22
        after = FILL[:9] + [a] + FILL[9:11] + [b] + FILL[11:]  # a #10, b #13
        self.assertEqual(core.diff_ranks(before, after, [a, b]), [(str(a), 3, 10), (str(b), 22, 13)])
        self.assertEqual(core.diff_ranks(before, after, [a], jump=8), [])
        self.assertEqual(core.diff_ranks(FILL, FILL[:5] + [a], [a]), [])  # entering the list needs a rank on both reads


class Tracker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        con = core.db()
        now = time.time()
        with con:
            con.execute("insert into apps values (?,?,?,?,?)", (APP, "Test Habit App: Daily", "Seller", None, "2026-01-01"))
            con.execute("insert into apps values (?,?,?,?,?)", (OTHER, "Other Test App", "Seller", None, "2026-01-02"))
            con.execute("insert into rivals values (?,?,?)", (APP, RIVAL, "Rival Test App"))
            con.execute("insert into keywords values (?,?,?,?)", (APP, "habit tracker", "us", "2026-01-01"))
            con.execute("insert into keywords values (?,?,?,?)", (OTHER, "other words", "us", "2026-01-01"))
            con.execute("insert into keywords values (?,?,?,?)", (OTHER, "habit tracker", "us", "2026-01-03"))  # shared pair
            con.execute("insert into keywords values (?,?,?,?)", (OTHER, "never read", "gb", "2026-01-04"))
            con.execute("insert into ads_pop values (?,?,?,?)", ("habit tracker", "us", 42, now))
            snaps = {3: snap(), 2: snap(version="1.1", releaseNotes="Widgets.", userRatingCount=110),
                     1: snap(version="1.1", releaseNotes="Widgets.", userRatingCount=130, screenshotsHash="bbbb"),
                     0: snap(version="1.1", releaseNotes="Widgets.", userRatingCount=130, screenshotsHash="bbbb", price=1.99)}
            for back, body in snaps.items():
                con.execute("insert into snapshot values (?,?,?)", (day(back), RIVAL, json.dumps(body)))
                con.execute("insert into snapshot values (?,?,?)", (day(back), APP, json.dumps(snap(trackName="Test Habit App: Daily"))))
                con.execute("insert into snapshot values (?,?,?)", (day(back), OTHER, json.dumps(
                    snap(trackName="Other Test App", userRatingCount=50 + back))))
            orders = {2: [int(RIVAL)] + FILL[:10] + [int(APP)], 1: FILL[:6] + [int(RIVAL)] + FILL[6:8] + [int(APP)], 0: FILL[:6] + [int(RIVAL), int(APP)]}
            for back, ids in orders.items():
                con.execute("insert into reads values (?,?,?,?,?)", ("habit tracker", "us", day(back), now, json.dumps(ids)))
                con.execute("insert into reads values (?,?,?,?,?)", ("other words", "us", day(back), now,
                                                                     json.dumps(FILL[:back * 6] + [int(RIVAL)])))
        core.detect_changes()

    def test_events_for_one_app(self):
        got = core.rival_changes(APP, since=day(7))
        kinds = sorted((c["appId"], c["type"], c["day"]) for c in got)
        self.assertIn((RIVAL, "version", day(2)), kinds)
        self.assertIn((RIVAL, "release_notes", day(2)), kinds)
        self.assertIn((RIVAL, "screenshots", day(1)), kinds)
        self.assertIn((RIVAL, "price", day(0)), kinds)
        self.assertNotIn(OTHER, {c["appId"] for c in got})  # not this app's rival
        ranks = [c for c in got if c["type"] == "rank"]
        self.assertEqual({(c["appId"], c["old"], c["new"], c["keyword"]) for c in ranks}, {(RIVAL, 1, 7, "habit tracker")})
        version = next(c for c in got if c["type"] == "version")
        self.assertEqual((version["old"], version["new"], version["name"], version["mine"]), ("1.0", "1.1", "Rival Test App", False))
        self.assertIn("1.1", version["text"])
        self.assertEqual(got, sorted(got, key=lambda c: c["day"], reverse=True))

    def test_rank_moves_only_on_the_apps_keywords(self):
        got = core.rival_changes(APP, since=day(7), types="rank")
        self.assertTrue(got)
        self.assertEqual({c["keyword"] for c in got}, {"habit tracker"})  # "other words" is another app's keyword
        self.assertIn("other words", {c.get("keyword") for c in core.rival_changes(None, since=day(7), types=["rank"])})

    def test_filters(self):
        self.assertEqual({c["type"] for c in core.rival_changes(APP, since=day(7), types="price,icon")}, {"price"})
        self.assertEqual({c["day"] for c in core.rival_changes(APP, since=day(0))}, {day(0)})
        self.assertRaises(ValueError, core.rival_changes, APP, None, "bogus")
        self.assertRaises(ValueError, core.rival_changes, APP, "last week")

    def test_idempotent(self):
        n = len(core.rival_changes(since=day(7)))
        core.detect_changes()
        self.assertEqual(len(core.rival_changes(since=day(7))), n)

    def test_digest(self):
        d = core.rival_digest(APP)
        self.assertEqual((d["from"], d["to"]), (day(6), day(0)))
        r = next(a for a in d["apps"] if a["appId"] == RIVAL)
        self.assertEqual(r["ratingsGained"], 30)
        self.assertEqual({c["type"] for c in r["changes"]}, {"version", "release_notes", "screenshots", "price"})
        self.assertTrue(r["rankMoves"])
        self.assertTrue(any(line.startswith("Rival Test App:") and "+30 ratings" in line for line in d["lines"]))
        self.assertEqual(core.rival_digest(APP, end=day(30))["apps"], [])

    def test_keyword_page(self):
        p = core.keyword_page(sort="rank")
        self.assertEqual(p["total"], 4)
        self.assertEqual([(r["app"], r["keyword"], r["rank"]) for r in p["rows"]],
                         [("Test Habit App", "habit tracker", 8), ("Other Test App", "habit tracker", None),
                          ("Other Test App", "never read", None), ("Other Test App", "other words", None)])  # unknown last
        self.assertEqual(p["rows"][0]["change"], 2)
        self.assertEqual([r["rank"] for r in core.keyword_page(sort="rank", order="desc")["rows"]], [8, None, None, None])
        page = core.keyword_page(sort="keyword", limit=3)
        self.assertEqual((len(page["rows"]), page["nextOffset"]), (3, 3))
        last = core.keyword_page(sort="keyword", limit=3, offset=3)
        self.assertEqual((len(last["rows"]), last["nextOffset"]), (1, None))
        self.assertEqual({r["keyword"] for r in core.keyword_page(source="apple")["rows"]}, {"habit tracker"})
        self.assertEqual(core.keyword_page(sort="popularity")["rows"][0]["popularity"]["value"], 42)
        self.assertEqual({r["appId"] for r in core.keyword_page(app_id=APP)["rows"]}, {APP})
        self.assertEqual({r["store"] for r in core.keyword_page(store="gb")["rows"]}, {"gb"})
        for bad in ({"sort": "x"}, {"order": "up"}, {"source": "guess"}, {"limit": 0}, {"limit": 501}, {"offset": -1}):
            self.assertRaises(ValueError, core.keyword_page, **bad)
        got = server.get("/api/keywords/table", {"sort": ["popularity"], "limit": ["2"]})
        self.assertEqual((got["total"], len(got["rows"]), got["order"]), (4, 2, "desc"))

    def test_reads_are_shared_per_keyword_and_store(self):
        """Two apps track "habit tracker" (us): one read a day serves both. A second
        collect() today is answered from the database (offline: a request would raise)."""
        self.assertEqual(core.collect("habit tracker", "us")[:1], [FILL[0]])
        pr = core.refresh_progress()
        self.assertEqual((pr["keywordRows"], pr["pairs"], pr["done"], pr["remaining"]), (4, 3, 2, 1))
        self.assertEqual(pr["etaSeconds"], apple.GAP)
        self.assertGreater(pr["nextRun"], time.time() - 120)
        self.assertIn("pairs", server.get("/api/refresh", {}))

    def test_http_routes(self):
        got = server.get("/api/rivals/changes", {"app": [APP], "type": ["version"], "since": [day(7)]})
        self.assertEqual([c["type"] for c in got["changes"]], ["version"])
        self.assertIn("lines", server.get("/api/rivals/digest", {"app": [APP]}))


class SuggestedRivals(unittest.TestCase):
    """Apps that beat an app on its keywords, from the reads already stored (no request)."""
    ME, TRACKED, A, B, C = "400000001", "400000002", 400000011, 400000012, 400000013

    @classmethod
    def setUpClass(cls):
        now = time.time()
        with core.db() as con:
            con.execute("insert into apps values (?,?,?,?,?)", (cls.ME, "Suggest Test App", "Seller", None, "2026-02-01"))
            con.execute("insert into rivals values (?,?,?)", (cls.ME, cls.TRACKED, "Tracked Rival"))
            for t in ("alpha one", "alpha two", "alpha three", "alpha four"):
                con.execute("insert into keywords values (?,?,?,?)", (cls.ME, t, "us", "2026-02-01"))
            me, tr = int(cls.ME), int(cls.TRACKED)
            reads = {"alpha one": [cls.A, cls.B, tr, me, cls.C],  # A, B and the rival above me; C below
                     "alpha two": [cls.A, me, cls.B],  # A above
                     "alpha three": FILL[:12] + [cls.A],  # I'm not ranked: only the top 10 count, A is #13
                     # "alpha four" has no read yet
                     }
            for t, ids in reads.items():
                con.execute("insert into reads values (?,?,?,?,?)", (t, "us", day(0), now, json.dumps(ids)))
            con.execute("insert or replace into cache values ('app',?,?,?)", (f"us|{cls.A}", now, json.dumps(
                {"trackId": cls.A, "trackName": "Alpha Rival: Long Name", "artworkUrl100": "https://x/a.png",
                 "userRatingCount": 1234, "averageUserRating": 4.6, "sellerName": "A Inc"})))

    @classmethod
    def tearDownClass(cls):  # leave the database as the other tests expect it
        with core.db() as con:
            for t, col in (("apps", "id"), ("rivals", "app_id"), ("keywords", "app_id"), ("rival_dismissed", "app_id")):
                con.execute(f"delete from {t} where {col}=?", (cls.ME,))
            con.execute("delete from reads where term like 'alpha %'")
        server.pending.clear()

    def setUp(self):
        with core.db() as con:
            con.execute("delete from rival_dismissed where app_id=?", (self.ME,))
        server.failed.clear()
        server.pending.clear()

    def test_by_country(self):
        self.assertEqual(core.suggested_rivals(self.ME, store="gb")["of"], 0)  # nothing tracked in the UK
        self.assertEqual(core.suggested_rivals(self.ME, store="us")["of"], 3)

    def test_counts_apps_above_me(self):
        got = core.suggested_rivals(self.ME, limit=50)
        counts = {i["appId"]: i["above"] for i in got["items"]}
        self.assertEqual(got["of"], 3)  # keywords with a read
        self.assertEqual(counts[str(self.A)], 2)  # one and two; #13 on three is outside the top 10
        self.assertEqual(counts[str(self.B)], 1)
        self.assertNotIn(str(self.C), counts)  # below me
        self.assertNotIn(self.TRACKED, counts)  # already a rival
        self.assertNotIn(self.ME, counts)
        self.assertEqual(counts[str(FILL[0])], 1)  # top 10 of "alpha three", where I'm not ranked
        self.assertNotIn(str(FILL[10]), counts)
        self.assertEqual(got["items"][0]["appId"], str(self.A))  # most often first
        a = got["items"][0]
        self.assertEqual((a["name"], a["ratings"], a["rating"], a["icon"]), ("Alpha Rival: Long Name", 1234, 4.6, "https://x/a.png"))
        self.assertEqual(a["keywords"], ["alpha one", "alpha two"])
        self.assertIn(str(self.B), got["missing"])  # no cached lookup: the caller queues one
        self.assertNotIn(str(self.A), got["missing"])

    def test_skips_my_other_apps(self):
        with core.db() as con:
            con.execute("insert into apps values (?,?,?,?,?)", (str(self.B), "Also Mine", "Seller", None, "2026-02-02"))
        try:
            self.assertNotIn(str(self.B), {i["appId"] for i in core.suggested_rivals(self.ME)["items"]})
        finally:
            with core.db() as con:
                con.execute("delete from apps where id=?", (str(self.B),))

    def test_dismiss_and_undo(self):
        server.post("/api/rivals/dismiss", {"app": self.ME, "rivalId": str(self.A)})
        got = core.suggested_rivals(self.ME)
        self.assertNotIn(str(self.A), {i["appId"] for i in got["items"]})
        self.assertEqual(got["dismissed"], 1)
        server.post("/api/rivals/undismiss", {"app": self.ME, "rivalId": str(self.A)})
        self.assertIn(str(self.A), {i["appId"] for i in core.suggested_rivals(self.ME)["items"]})
        self.assertRaises(KeyError, core.suggested_rivals, "499999999")  # not a tracked app

    def test_route_queues_one_lookup_and_no_request(self):
        before = apple.used()
        got = server.get("/api/rivals/suggested", {"app": [self.ME]})
        self.assertNotIn("missing", got)
        self.assertTrue(got["lookingUp"])
        keys = [k for k in server.pending if k[0] == "lookup"]
        self.assertEqual(len(keys), 1)
        self.assertIn(str(FILL[0]), keys[0][2])  # the shown items without a cached lookup
        server.get("/api/rivals/suggested", {"app": [self.ME]})
        self.assertEqual(len([k for k in server.pending if k[0] == "lookup"]), 1)  # not queued twice
        self.assertEqual(apple.used(), before)


class AutoTrack(unittest.TestCase):
    """Why a suggested rival is worth tracking, and auto-tracking direct rivals (no App Store request)."""
    ME = "410000001"
    D1, D2, D3, D4, W, B, J = 410000011, 410000012, 410000013, 410000014, 410000015, 410000016, 410000017

    def setUp(self):
        now, recent = time.time(), dt.date.today().isoformat()
        meta = {self.ME: ("Health & Fitness", 5000), self.D1: ("Health & Fitness", 8000), self.D2: ("Health & Fitness", 3000),
                self.D3: ("Health & Fitness", 20000), self.D4: ("Health & Fitness", 6000), self.W: ("Health & Fitness", 40),
                self.B: ("Health & Fitness", 900000), self.J: ("Games", 6000)}
        me = int(self.ME)
        reads = {"beta one": [self.D1, self.D2, self.D3, self.W, self.B, me], "beta two": [self.D1, self.D2, self.J, me],
                 "beta three": [self.D4, me], "beta four": [self.B, me]}
        with core.db() as con:
            con.execute("insert into apps values (?,?,?,?,?)", (self.ME, "Auto Test App", "Seller", None, "2026-02-01"))
            for t, ids in reads.items():
                con.execute("insert into keywords values (?,?,?,?)", (self.ME, t, "us", "2026-02-01"))
                con.execute("insert into reads values (?,?,?,?,?)", (t, "us", day(0), now, json.dumps(ids)))
            for i, (g, r) in meta.items():
                con.execute("insert or replace into cache values ('app',?,?,?)", (f"us|{i}", now, json.dumps(
                    {"trackId": int(i), "trackName": f"App {i}: Subtitle", "sellerName": f"Dev {i}", "primaryGenreName": g,
                     "userRatingCount": r, "averageUserRating": 4.5, "currentVersionReleaseDate": recent + "T00:00:00Z"})))

    def tearDown(self):
        with core.db() as con:
            for t in ("apps", "keywords", "rivals", "rival_dismissed", "rival_auto", "rival_stopped"):
                con.execute(f"delete from {t} where {'id' if t == 'apps' else 'app_id'}=?", (self.ME,))
            con.execute("delete from reads where term like 'beta %'")
            con.execute("delete from cache where kind='app' and key like 'us|4100000%'")
        core.state("autoTracked", {})
        core.save_settings({"autoTrackRivals": True})

    def test_classification(self):
        got = core.suggested_rivals(self.ME, limit=20)
        kinds = {int(x["appId"]): x["kind"] for x in got["items"]}
        self.assertEqual(kinds, {self.D1: "direct", self.D2: "direct", self.D3: "direct", self.D4: "direct",
                                 self.W: "beatable", self.B: "big", self.J: "adjacent"})
        self.assertEqual([x["kind"] for x in got["items"]], ["direct"] * 4 + ["beatable", "big", "adjacent"])
        reason = {int(x["appId"]): x["reason"] for x in got["items"]}
        self.assertEqual(reason[self.D1], "Same niche · beats you on 2 of 4 · similar size")
        self.assertEqual(reason[self.W], "Only 40 ratings · you can pass it")
        self.assertEqual(reason[self.B], "900K ratings · learn from it; hard to beat")
        self.assertEqual(reason[self.J], "Games app · overlaps on 1 keyword")
        self.assertEqual(got["items"][0]["seller"], f"Dev {self.D1}")  # same-named apps are told apart by developer
        old = {"primaryGenreName": "Health & Fitness", "userRatingCount": 5000, "currentVersionReleaseDate": "2024-01-02T00:00:00Z"}
        self.assertEqual(core.classify_rival({"userRatingCount": 5000}, old, 1, 4), ("beatable", "Not updated since Jan 2024 · you can pass it"))
        self.assertEqual(core.classify_rival({}, {}, 1, 4), (None, None))  # details not looked up yet

    def test_auto_track_cap_dismissed_stopped_undo(self):
        core.dismiss_rival(self.ME, self.D2)  # dismissed: never added
        core.add_rival(self.ME, self.D4, "Mine")  # one rival already tracked counts toward the cap
        core.remove_rival(self.ME, self.D4)  # ...and stopping it means it's never auto-added again
        core.add_rival(self.ME, self.J, "Adjacent I track")
        got = core.auto_track_all(log=lambda *_: None).get(self.ME, [])
        self.assertEqual([int(x["appId"]) for x in got], [self.D1, self.D3])  # 1 tracked + 2 = cap of 3
        self.assertEqual({r["appId"]: r["auto"] for r in core.rivals(self.ME)}, {str(self.J): False, str(self.D1): True, str(self.D3): True})
        self.assertEqual(core.auto_track_all(log=lambda *_: None).get(self.ME), None)  # full: nothing more
        self.assertEqual([x["appId"] for x in core.auto_notice(self.ME)], [str(self.D1), str(self.D3)])
        self.assertEqual(server.post("/api/rivals/auto-seen", {"app": self.ME, "undo": True})["undone"], [str(self.D1), str(self.D3)])
        self.assertEqual([r["appId"] for r in core.rivals(self.ME)], [str(self.J)])
        self.assertEqual(core.auto_notice(self.ME), [])
        self.assertEqual(core.auto_track_all(log=lambda *_: None).get(self.ME), None)  # undone ones stay out; B, W, J never
        added = [int(x["appId"]) for x in core.track_direct(self.ME)]  # the button: stopped ones too, never dismissed
        self.assertEqual(sorted(added), [self.D1, self.D3, self.D4])

    def test_setting_off_and_track_all(self):
        core.save_settings({"autoTrackRivals": False})
        self.assertFalse(core.settings()["autoTrackRivals"])
        self.assertEqual(core.auto_track_all(log=lambda *_: None), {})
        got = server.post("/api/rivals/track-direct", {"app": self.ME})["added"]  # the button: every direct rival, no cap
        self.assertEqual(sorted(int(x["appId"]) for x in got), [self.D1, self.D2, self.D3, self.D4])
        self.assertFalse(any(r["auto"] for r in core.rivals(self.ME)))
        self.assertRaises(ValueError, core.save_settings, {"autoTrackRivals": "yes"})


class Ranking(unittest.TestCase):
    """A keyword's full ranking from the stored read; details only from the lookup cache."""
    ME, RIVAL, OWN = "420000001", "420000002", "420000003"

    def setUp(self):
        now = time.time()
        ids = [420000010 + k for k in range(120)]
        ids[3], ids[7], ids[60] = int(self.RIVAL), int(self.ME), int(self.OWN)
        self.ids = ids
        with core.db() as con:
            for i, n in ((self.ME, "Rank Test App"), (self.OWN, "My Other App")):
                con.execute("insert into apps values (?,?,?,?,?)", (i, n, "Seller", None, "2026-02-01"))
            con.execute("insert into rivals values (?,?,?)", (self.ME, self.RIVAL, "Tracked"))
            con.execute("insert into keywords values (?,?,?,?)", (self.ME, "gamma zyn", "us", "2026-02-01"))
            con.execute("insert into reads values (?,?,?,?,?)", ("gamma zyn", "us", day(1), now - 86400, json.dumps(list(reversed(ids)))))
            con.execute("insert into reads values (?,?,?,?,?)", ("gamma zyn", "us", day(0), now, json.dumps(ids)))
            for i in ids[:5]:  # only these have cached details
                con.execute("insert or replace into cache values ('app',?,?,?)", (f"us|{i}", now, json.dumps(
                    {"trackId": i, "trackName": f"Zyn App {i}", "sellerName": f"Dev {i}", "userRatingCount": 1200,
                     "averageUserRating": 4.4, "releaseDate": "2023-05-01T07:00:00Z", "artworkUrl100": f"https://x/{i}.png"})))
            con.execute("insert or replace into cache values ('search2',?,?,?)", ("us|gamma zyn", now, json.dumps(
                {"ids": ids, "top": [{"id": ids[0], "name": "Zyn App", "subtitle": "Quit zyn pouches fast"}]})))

    def tearDown(self):
        with core.db() as con:
            for t, col in (("apps", "id"), ("rivals", "app_id"), ("keywords", "app_id")):
                con.execute(f"delete from {t} where {col} in (?,?)", (self.ME, self.OWN))
            con.execute("delete from reads where term='gamma zyn'")
            con.execute("delete from cache where key like 'us|4200000%' or key='us|gamma zyn'")
        server.pending.clear()
        server.failed.clear()

    def test_pages_in_read_order_with_cached_details_only(self):
        got = core.ranking(self.ME, "Gamma  Zyn", "us", 0, 50)
        self.assertEqual((got["total"], got["offset"], got["nextOffset"], got["day"]), (120, 0, 50, day(0)))  # latest read
        self.assertEqual([r["appId"] for r in got["rows"]], [str(i) for i in self.ids[:50]])
        first = got["rows"][0]
        self.assertEqual((first["rank"], first["name"], first["subtitle"], first["released"], first["known"]),
                         (1, f"Zyn App {self.ids[0]}", "Quit zyn pouches fast", "2023-05-01", True))
        self.assertEqual(got["rows"][3]["tracked"], True)
        self.assertEqual(got["rows"][7]["me"], True)
        unknown = got["rows"][10]
        self.assertEqual((unknown["known"], unknown.get("name"), unknown["subtitle"]), (False, None, None))  # nothing made up
        self.assertEqual(unknown["url"], f"https://apps.apple.com/us/app/id{self.ids[10]}")
        self.assertEqual(len(got["missing"]), 45)  # 50 on the page, 5 cached
        last = core.ranking(self.ME, "gamma zyn", "us", 100, 50)
        self.assertEqual((len(last["rows"]), last["nextOffset"], last["rows"][0]["rank"]), (20, None, 101))
        self.assertTrue(core.ranking(self.ME, "gamma zyn", "us", 50, 50)["rows"][10]["own"])  # my other app, #61

    def test_route_queues_one_budgeted_lookup(self):
        got = server.get("/api/ranking", {"app": [self.ME], "term": ["gamma zyn"], "store": ["us"]})
        self.assertNotIn("missing", got)
        keys = [k for k in server.pending if k[0] == "lookup-more"]
        self.assertEqual(len(keys), 1)
        self.assertEqual(len(keys[0][2]), 45)  # one batch for the page's unknown apps
        server.get("/api/ranking", {"app": [self.ME], "term": ["gamma zyn"], "store": ["us"]})
        self.assertEqual(len([k for k in server.pending if k[0] == "lookup-more"]), 1)  # not queued twice

    def test_lanes_and_table_carry_the_top_of_the_read(self):
        row = core.keyword_rows(self.ME)[0]
        self.assertEqual((row["listSize"], row["top10"]), (120, [str(i) for i in self.ids[:10]]))
        got = server.get("/api/keywords", {"app": [self.ME]})
        self.assertEqual(set(got["field"]), {str(i) for i in self.ids[:5]})  # icons only for apps the cache knows
        page = server.get("/api/keywords/table", {"app": [self.ME]})
        self.assertEqual(page["rows"][0]["top"], [str(i) for i in self.ids[:5]])
        self.assertEqual(page["rows"][0]["listSize"], 120)


class Prefs(unittest.TestCase):
    def test_pins_and_recent(self):
        self.assertEqual(core.prefs(), {"pins": None, "recent": [], "country": {}})  # None = the first five apps
        got = server.post("/api/prefs", {"pins": ["https://apps.apple.com/app/id100000001", 100000009], "recent": ["100000003"]})
        self.assertEqual(got, {"pins": ["100000001", "100000009"], "recent": ["100000003"], "country": {}})
        self.assertEqual(server.get("/api/prefs", {}), got)
        self.assertEqual(core.save_prefs({"pins": None})["pins"], None)
        for bad in ({"pins": "x"}, {"recent": [{"a": 1}]}, {"pins": ["nope"]}, {"recent": ["100000001"] * 11}):
            self.assertRaises(ValueError, core.save_prefs, bad)

    def test_country_per_app(self):
        got = core.save_prefs({"country": {"100000001": "GB", "100000009": "us"}})["country"]
        self.assertEqual(got, {"100000001": "gb", "100000009": "us"})
        got = core.save_prefs({"country": {"100000001": "all", "100000009": None}})["country"]
        self.assertEqual(got, {})  # "all" and null both mean every country
        for bad in ({"country": "us"}, {"country": {"100000001": "zz"}}, {"country": {"100000001": 5}}):
            self.assertRaises(ValueError, core.save_prefs, bad)
        self.assertEqual(core.prefs()["country"], {})


class Orgs(unittest.TestCase):
    def setUp(self):
        self.saved = core.asc_ready
        core.asc_ready = lambda: True
        with core.db() as con:
            con.execute("delete from cache where kind='state' and key='adsOrgs'")

    def tearDown(self):
        core.asc_ready = self.saved

    def fake(self, body, rc=0):
        return lambda argv, **kw: type("R", (), {"returncode": rc, "stdout": json.dumps(body), "stderr": ""})()

    def test_one_org_is_used(self):
        core.discover_ads_orgs(self.fake({"data": [{"orgId": 111, "orgName": "Test Org", "roleNames": ["Read Only"]}]}))
        self.assertEqual(core.ads_org_id(), "111")

    def test_several_orgs_wait_for_a_pick(self):
        st = core.discover_ads_orgs(self.fake({"data": [{"orgId": 111, "orgName": "A"}, {"orgId": 222, "orgName": "B"}]}))
        self.assertEqual([o["orgId"] for o in st["orgs"]], ["111", "222"])
        self.assertIsNone(core.ads_org_id())
        core.pick_ads_org("222")
        self.assertEqual(core.ads_org_id(), "222")
        self.assertRaises(ValueError, core.pick_ads_org, "333")
        core.discover_ads_orgs(self.fake({"data": [{"orgId": 111}, {"orgId": 222}]}))  # the pick survives a rediscovery
        self.assertEqual(core.ads_org_id(), "222")

    def test_asc_failure(self):
        self.assertIn("error", core.discover_ads_orgs(self.fake({}, rc=1)))
        self.assertIsNone(core.ads_org_id())


class Settings(unittest.TestCase):
    def tearDown(self):
        core.save_settings({"dailyBudget": None})

    def test_budget_from_the_api(self):
        self.assertEqual(core.settings()["dailyBudget"], 1000)
        got = server.post("/api/settings", {"dailyBudget": 2000})
        self.assertEqual((got["dailyBudget"], got["dailyBudgetFrom"]), (2000, "app"))
        self.assertEqual(apple.budget(), 2000)
        for bad in (5, 20000, "lots", -1, True, 1.5):
            self.assertRaises(ValueError, core.save_settings, {"dailyBudget": bad})
        self.assertEqual(apple.budget(), 2000)
        core.save_settings({"dailyBudget": None})
        self.assertEqual(apple.budget(), 1000)
        # spacing and the pause after a 429/403 are not settings
        self.assertEqual((apple.GAP, apple.COOLDOWN, got["minGapSeconds"]), (3.0, 1800, 3.0))

    def test_notify_url(self):
        self.assertFalse(core.settings()["notifyUrlSet"])
        got = core.save_settings({"notifyUrl": "https://ntfy.example/private-topic"})
        self.assertEqual((got["notifyUrlSet"], got["notifyUrlHost"], got["notifyUrlFrom"]), (True, "ntfy.example", "app"))
        self.assertNotIn("private-topic", json.dumps(got))  # only the host is shown
        self.assertEqual(core.notify_url(), "https://ntfy.example/private-topic")
        for bad in ("ftp://x", "not a url", 5):
            self.assertRaises(ValueError, core.save_settings, {"notifyUrl": bad})
        self.assertFalse(core.save_settings({"notifyUrl": ""})["notifyUrlSet"])

    def test_next_run(self):
        hour = core.config.DAILY_HOUR
        early = dt.datetime.now().replace(hour=max(0, hour - 1), minute=0, second=0, microsecond=0)
        if hour > 0:
            self.assertEqual(dt.datetime.fromtimestamp(core.next_daily_run(early, {})).hour, hour)
        late = early.replace(hour=23)
        self.assertEqual(core.next_daily_run(late, {}), late.timestamp())  # due now
        tomorrow = dt.datetime.fromtimestamp(core.next_daily_run(late, {"started": late.date().isoformat()}))
        self.assertEqual((tomorrow.date() - late.date()).days, 1)


class Guard(unittest.TestCase):
    def test_manifest_is_installable(self):
        sizes = {i["sizes"] for i in server.MANIFEST["icons"]}
        self.assertEqual(sizes, {"192x192", "512x512", "any"})
        self.assertIn("maskable", {i["purpose"] for i in server.MANIFEST["icons"]})
        for i in server.MANIFEST["icons"]:
            self.assertTrue((ROOT / "desk" / i["src"].lstrip("/")).exists())
        self.assertEqual((server.MANIFEST["display"], server.MANIFEST["start_url"]), ("standalone", "/"))

    def test_password_routes_are_local_only(self):
        f = server.local_only_refusal
        J = "application/json"
        self.assertIsNone(f("127.0.0.1", "127.0.0.1:9090", J))
        self.assertIsNone(f("::1", "[::1]:9090", J))
        self.assertIsNone(f("::ffff:127.0.0.1", "localhost:9090", "application/json; charset=utf-8"))
        self.assertTrue(f("192.168.1.20", "192.168.1.5:9090", J))  # another machine
        self.assertTrue(f("127.0.0.1", "evil.example:9090", J))  # DNS rebinding
        self.assertTrue(f("127.0.0.1", "127.0.0.1:9090", "text/plain"))  # a cross-site form post
        self.assertIsNone(f("192.168.1.20", "192.168.1.5:9090", J, allow_remote=True))
        self.assertTrue(f("192.168.1.20", "192.168.1.5:9090", "text/plain", allow_remote=True))


if __name__ == "__main__":
    try:
        ok = unittest.main(verbosity=1, exit=False).result.wasSuccessful()
    finally:
        TMP.cleanup()
    sys.exit(0 if ok else 1)
