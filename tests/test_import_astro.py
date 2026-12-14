#!/usr/bin/env python3
"""Offline tests for desk/import_astro.py against a tiny, made-up Astro database
(same tables as Astro's Core Data file, invented rows). No request goes to Apple.
Run: make test   (or .venv/bin/python tests/test_import_astro.py)"""

import datetime as dt
import hashlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = tempfile.TemporaryDirectory(prefix="aso-desk-test-")
os.environ.update({"ASO_DESK_DATA_DIR": str(Path(TMP.name) / "data"), "ASO_DESK_OFFLINE": "1", "ASO_DESK_USE_ASC": "0"})
sys.path.insert(0, str(ROOT / "desk"))

import desk_core as core  # noqa: E402
import import_astro as A  # noqa: E402
import server  # noqa: E402

# Astro's tables (Core Data), as its file defines them.
SCHEMA = """
CREATE TABLE ZAPPLICATION ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZPAUSE INTEGER, ZFOLDER INTEGER, ZLASTUPDATERATINGS TIMESTAMP, ZAPPID VARCHAR, ZDEVELOPER VARCHAR, ZNAME VARCHAR, ZPLATFORM VARCHAR, ZICON BLOB );
CREATE TABLE Z_1RATINGS ( Z_1APPLICATIONS INTEGER, Z_6RATINGS INTEGER, PRIMARY KEY (Z_1APPLICATIONS, Z_6RATINGS) );
CREATE TABLE ZBINARYDATA ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZKEYWORD INTEGER, ZRANKEDAPPS BLOB, ZRECOMMENDATION BLOB );
CREATE TABLE ZDATAPOINT ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZRANKING INTEGER, ZKEYWORD INTEGER, ZDATE TIMESTAMP );
CREATE TABLE ZFOLDER ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCREATEDAT TIMESTAMP, ZNAME VARCHAR, ZID BLOB, ZCOLOR BLOB );
CREATE TABLE ZKEYWORD ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZAPPSCOUNT INTEGER, ZCURRENTRANKING INTEGER, ZDIFFICULTY INTEGER, ZPOPULARITY INTEGER, ZPREVIOUSRANKING INTEGER, ZAPPLICATION INTEGER, ZBINARYDATA INTEGER, ZLASTUPDATE TIMESTAMP, ZNOTE VARCHAR, ZSTORE VARCHAR, ZTEXT VARCHAR, ZTOPAPPSICONURLS BLOB );
CREATE TABLE Z_5TAGS ( Z_5KEYWORDS INTEGER, Z_8TAGS INTEGER, PRIMARY KEY (Z_5KEYWORDS, Z_8TAGS) );
CREATE TABLE ZRATING ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZPREVIOUSUSERRATINGCOUNT INTEGER, ZUSERRATINGCOUNT INTEGER, ZAVERAGEUSERRATING FLOAT, ZDATE TIMESTAMP, ZPREVIOUSAVERAGEUSERRATING FLOAT, ZCOUNTRYNAME VARCHAR, ZSTORE VARCHAR );
CREATE TABLE ZRATINGDATAPOINT ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZUSERRATINGCOUNT INTEGER, ZRATING INTEGER, ZAVERAGEUSERRATING FLOAT, ZDATE TIMESTAMP );
CREATE TABLE ZTAG ( Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZNAME VARCHAR, ZID BLOB, ZCOLOR BLOB );
CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR, Z_SUPER INTEGER, Z_MAX INTEGER);
CREATE TABLE Z_METADATA (Z_VERSION INTEGER PRIMARY KEY, Z_UUID VARCHAR(255), Z_PLIST BLOB);
"""
ME, RIVAL = "100000001", "100000002"  # made-up App Store ids


def cd(day, hour=12):
    """A Core Data timestamp (seconds since 2001-01-01) for a local day and hour."""
    return dt.datetime.fromisoformat(f"{day}T{hour:02d}:00:00").timestamp() - A.CORE_DATA_EPOCH


def build(path):
    """A made-up Astro file: a meditation app, a rival, a keyword list, a Mac app."""
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.executemany("insert into Z_PRIMARYKEY values (?,?,0,0)", list(enumerate(
        ["Application", "BinaryData", "DataPoint", "Folder", "Keyword", "Rating", "RatingDataPoint", "Tag"], 1)))
    con.execute("insert into ZFOLDER (Z_PK, ZNAME) values (1, 'Wellness')")
    con.execute("insert into ZTAG (Z_PK, ZNAME) values (1, 'core')")
    apps = [(1, ME, "Demo Labs", "Mindful Demo: Meditate", "iphone", 1), (2, RIVAL, "Other Demo Co", "Calm Sample", "iphone", None),
            (3, "101", None, "Sleep ideas", "iphone", None), (4, "100000004", "Demo Labs", "Mindful Demo for Mac", "mac", None)]
    con.executemany("insert into ZAPPLICATION (Z_PK, ZAPPID, ZDEVELOPER, ZNAME, ZPLATFORM, ZFOLDER) values (?,?,?,?,?,?)", apps)
    kws = [(1, 1, "Meditation", "us", 12, 60, 70, "2026-11-03"), (2, 1, "sleep sounds", "gb", 1000, 45, 50, "2026-11-03"),
           (3, 1, "nowhere", "zz", 5, 5, 5, "2026-11-03"), (4, 2, "meditation", "us", 3, 60, 70, "2026-11-03"),
           (5, 3, "breathing app", "us", 1000, 30, 20, "2026-11-02"), (6, 4, "focus timer", "us", 1000, 20, 20, "2026-11-02")]
    con.executemany("insert into ZKEYWORD (Z_PK, ZAPPLICATION, ZTEXT, ZSTORE, ZCURRENTRANKING, ZPOPULARITY, ZDIFFICULTY, ZLASTUPDATE) "
                    "values (?,?,?,?,?,?,?,?)", [k[:7] + (cd(k[7]),) for k in kws])
    con.executemany("insert into ZDATAPOINT (ZKEYWORD, ZRANKING, ZDATE) values (?,?,?)", [
        (1, 20, cd("2026-11-01")), (1, 16, cd("2026-11-02", 9)), (1, 15, cd("2026-11-02", 18)), (1, 12, cd("2026-11-03")),
        (2, 1000, cd("2026-11-03")), (5, 1000, cd("2026-11-02"))])
    con.execute("insert into Z_5TAGS values (1, 1)")
    con.execute("insert into ZRATING (Z_PK, ZSTORE, ZCOUNTRYNAME, ZUSERRATINGCOUNT, ZAVERAGEUSERRATING, ZDATE) "
                "values (1, 'us', 'United States', 1500, 4.8, ?)", (cd("2026-11-03"),))
    con.execute("insert into Z_1RATINGS values (1, 1)")
    con.executemany("insert into ZRATINGDATAPOINT (ZRATING, ZUSERRATINGCOUNT, ZAVERAGEUSERRATING, ZDATE) values (1,?,?,?)",
                    [(1400, 4.7, cd("2026-11-01")), (1450, 4.75, cd("2026-11-02")), (1490, 4.79, cd("2026-11-03", 8))])
    con.commit()
    con.close()


def digest(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(folder).iterdir())}


class Import(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(TMP.name) / "astro"
        cls.dir.mkdir()
        cls.file = cls.dir / "Astro.sqlite"
        build(cls.file)
        cls.before = digest(cls.dir)
        cls.first = A.run(cls.file)
        cls.second = A.run(cls.file)

    def test_dates(self):
        self.assertEqual(A.to_day(cd("2026-11-03")), "2026-11-03")
        self.assertEqual(A.to_day(0), dt.datetime.fromtimestamp(A.CORE_DATA_EPOCH).date().isoformat())
        self.assertEqual(dt.datetime.fromtimestamp(A.CORE_DATA_EPOCH, dt.timezone.utc).isoformat(), "2001-01-01T00:00:00+00:00")

    def test_original_untouched(self):
        self.assertEqual(digest(self.dir), self.before)

    def test_apps_and_keywords(self):
        apps = {a["appId"]: a for a in core.list_apps()}
        self.assertEqual(set(apps), {ME, RIVAL})  # the list (no App Store id) and the Mac app aren't apps
        self.assertEqual(apps[ME]["name"], "Mindful Demo: Meditate")
        self.assertEqual(set(core.tracked(ME)), {("meditation", "us"), ("sleep sounds", "gb")})
        f = self.first["found"]
        self.assertEqual((f["apps"], f["keywordLists"], f["keywords"], f["listKeywords"]), (2, 1, 3, 1))
        why = {s["what"]: s for s in self.first["skipped"]}
        self.assertIn("iPhone", next(s["why"] for s in self.first["skipped"] if s["what"] == "apps"))
        self.assertTrue(any("store" in s["why"] for s in self.first["skipped"] if s["what"] == "keywords"))
        self.assertIn("rank points", why)

    def test_history(self):
        h = core.keyword_history(ME, "meditation", "us", days=3650)
        self.assertEqual([(p["day"], p["rank"], p["source"]) for p in h],
                         [("2026-11-01", 20, "astro"), ("2026-11-02", 15, "astro"), ("2026-11-03", 12, "astro")])  # later point of a day wins
        gb = core.keyword_history(ME, "sleep sounds", "gb", days=3650)
        self.assertEqual([p["rank"] for p in gb], [None])  # Astro's 1000 = not ranked
        pop = core.popularity("meditation", "us", fetch=False)
        self.assertEqual((pop["value"], pop["source"], pop["asOf"]), (60, "astro", "2026-11-03"))
        self.assertEqual(core.popularity("breathing app", "us", fetch=False)["value"], 30)  # from a keyword list
        diff = core.imported_history(keyword="meditation", kind="difficulty")
        self.assertEqual([(p["appId"], p["value"]) for p in diff], [("", 70.0)])
        ratings = core.imported_history(app_id=ME, kind="rating_count")
        self.assertEqual([(p["day"], p["value"], p["store"]) for p in ratings],
                         [("2026-11-01", 1400.0, "us"), ("2026-11-02", 1450.0, "us"), ("2026-11-03", 1500.0, "us")])
        self.assertEqual({r["keyword"] for r in core.keyword_page(source="astro")["rows"]}, {"meditation", "sleep sounds"})

    def test_groups(self):
        g = {(x["kind"], x["name"]): x["items"] for x in core.groups()}
        self.assertEqual(g[("folder", "Wellness")], [{"appId": ME, "keyword": None, "store": None}])
        self.assertEqual(g[("tag", "core")], [{"appId": ME, "keyword": "meditation", "store": "us"}])
        self.assertEqual(g[("list", "Sleep ideas")], [{"appId": None, "keyword": "breathing app", "store": "us"}])

    def test_idempotent(self):
        self.assertTrue(all(self.first["imported"].values()))
        self.assertEqual(self.second["imported"], {"apps": 0, "keywords": 0, "historyPoints": 0, "groups": 0})
        self.assertEqual(self.second["found"], self.first["found"])

    def test_dry_run_and_cli(self):
        before = core.db().execute("select count(*) from history").fetchone()[0]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(A.main([str(self.file), "--dry-run"]), 0)
        self.assertIn("Dry run", out.getvalue())
        self.assertEqual(core.db().execute("select count(*) from history").fetchone()[0], before)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(A.main([str(Path(TMP.name) / "missing.sqlite")]), 1)

    def test_detect_and_route(self):
        home = Path(TMP.name) / "home"
        store = home / "Library/Containers/com.example.astro/Data/Library/Application Support/Astro"
        store.mkdir(parents=True)
        build(store / "Astro.sqlite")
        other = home / "Library/Application Support/SomeApp"
        other.mkdir(parents=True)
        sqlite3.connect(other / "Other.sqlite").execute("create table t (x)").connection.close()
        (other / "notes.db").write_text("not a database")
        found = A.find_stores(home)
        self.assertEqual([f["path"] for f in found], [str(store / "Astro.sqlite")])
        self.assertFalse(A.is_astro_store(other / "Other.sqlite"))
        saved = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            self.assertEqual(len(server.post("/api/import/astro", {"action": "detect"})["stores"]), 1)
            r = server.post("/api/import/astro", {"action": "preview"})  # the detected file by default
            self.assertTrue(r["dryRun"])
            self.assertEqual(r["found"]["apps"], 2)
            self.assertTrue(r["lines"])
        finally:
            os.environ["HOME"] = saved
        self.assertRaises(ValueError, server.post, "/api/import/astro", {"action": "run", "path": str(other / "Other.sqlite")})
        self.assertRaises(ValueError, server.post, "/api/import/astro", {"action": "delete"})


if __name__ == "__main__":
    try:
        ok = unittest.main(verbosity=1, exit=False).result.wasSuccessful()
    finally:
        TMP.cleanup()
    sys.exit(0 if ok else 1)
