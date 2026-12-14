#!/usr/bin/env python3
"""Import from Astro: move an Astro (the Mac ASO app) database into the desk.

Astro keeps its data in a Core Data SQLite file. This reads a COPY of it,
read-only (the original is never opened for writing), and maps:
- apps with an App Store id -> the desk's apps (Astro has no "my app" vs
  "competitor" flag, so every one is imported as a tracked app; make some
  rivals afterwards with set_rivals);
- Astro "apps" without an App Store id (its keyword lists) -> groups of kind
  "list", with their keywords' popularity and difficulty, but not tracked daily
  (each tracked keyword costs one App Store request a day);
- keywords per app and store -> tracked keywords;
- rank points (ZDATAPOINT), the latest popularity and difficulty (ZKEYWORD; Astro
  keeps no older ones) and ratings per country (ZRATING, ZRATINGDATAPOINT) ->
  the `history` table, each point dated and labelled source "astro";
- folders (of apps) and tags (of keywords) -> groups.
Re-running adds only what's new. Nothing goes to Apple.

Astro is a trademark of its owner; the desk is not affiliated with it and
reads its file format only so you can bring your own data.

Run: make import-astro FILE=path/to/Astro.sqlite   (no FILE: the one found on this Mac)
  or .venv/bin/python -m desk.import_astro [path] [--dry-run]
"""

import datetime as dt
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import apple  # noqa: E402
import desk_core as core  # noqa: E402

CORE_DATA_EPOCH = 978307200  # 2001-01-01 UTC, where Core Data dates count from
NOT_RANKED = 1000  # Astro's rank for "not in the list" (its lists hold at most 250 apps)
NEEDED = {"ZAPPLICATION", "ZKEYWORD", "ZDATAPOINT", "Z_PRIMARYKEY"}
PLATFORMS = (None, "", "iphone", "ipad")
SOURCE = "astro"


def to_day(ts):
    """A Core Data timestamp as a local YYYY-MM-DD (the desk's days are local)."""
    return dt.datetime.fromtimestamp(float(ts) + CORE_DATA_EPOCH).date().isoformat() if ts is not None else None


# ── Finding and opening the file ─────────────────────────────────────────

def is_astro_store(path):
    """True if the file has Astro's tables. Opened read-only and immutable:
    no lock, no write, not even to its WAL."""
    try:
        con = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro&immutable=1", uri=True, timeout=2)
        try:
            names = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        finally:
            con.close()
    except sqlite3.Error:
        return False
    return NEEDED <= names


def find_stores(home=None):
    """Astro databases on this Mac, newest first: [{"path", "modified", "size"}].
    Looks in app containers (sandboxed apps), group containers and Application
    Support, a few folders deep, and keeps only files with Astro's schema."""
    lib = Path(home or Path.home()) / "Library"
    roots = [(p / "Data/Library/Application Support", 3) for p in sorted((lib / "Containers").glob("*"))]
    roots += [(p, 3) for p in sorted((lib / "Group Containers").glob("*"))]
    roots += [(lib / "Application Support", 2)]
    found = []
    for root, depth in roots:
        if not root.is_dir():
            continue
        base = len(root.parts)
        for d, dirs, files in os.walk(root, onerror=lambda e: None):
            if len(Path(d).parts) - base >= depth:
                dirs[:] = []
            for f in files:
                p = Path(d) / f
                if f.endswith((".sqlite", ".store", ".db")) and is_astro_store(p):
                    st = p.stat()
                    found.append({"path": str(p), "modified": st.st_mtime, "size": st.st_size})
    return sorted(found, key=lambda x: -x["modified"])


def copy_store(path, into):
    """Copy the file and its -wal/-shm next to it into `into`; return the copy."""
    src = Path(path)
    dst = Path(into) / src.name
    for suffix in ("", "-wal", "-shm"):
        if Path(str(src) + suffix).exists():
            shutil.copy2(str(src) + suffix, str(dst) + suffix)
    return dst


# ── Reading Astro's tables ───────────────────────────────────────────────

def _cols(con, table):
    return {r[1] for r in con.execute(f"pragma table_info({table})")}


def read(con):
    """Everything the import uses, as plain dicts, plus what couldn't be read."""
    skipped = []
    ent = {name: n for n, name in con.execute("select Z_ENT, Z_NAME from Z_PRIMARYKEY")}
    tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    has_folder = "ZFOLDER" in _cols(con, "ZAPPLICATION")
    apps = [dict(zip(("pk", "appId", "name", "developer", "platform", "folder"), r)) for r in con.execute(
        f"select Z_PK, ZAPPID, ZNAME, ZDEVELOPER, ZPLATFORM, {'ZFOLDER' if has_folder else 'null'} from ZAPPLICATION")]
    keywords = [dict(zip(("pk", "app", "text", "store", "rank", "popularity", "difficulty", "updated"), r)) for r in con.execute(
        "select Z_PK, ZAPPLICATION, ZTEXT, ZSTORE, ZCURRENTRANKING, ZPOPULARITY, ZDIFFICULTY, ZLASTUPDATE from ZKEYWORD")]
    points = con.execute("select ZKEYWORD, ZDATE, ZRANKING from ZDATAPOINT order by ZDATE").fetchall()
    out = {"apps": apps, "keywords": keywords, "points": points, "folders": {}, "tags": {}, "keywordTags": [],
           "ratings": [], "skipped": skipped}
    if "ZFOLDER" in tables:
        out["folders"] = dict(con.execute("select Z_PK, ZNAME from ZFOLDER"))
    a, r, k, t = (ent.get(x) for x in ("Application", "Rating", "Keyword", "Tag"))
    join = f"Z_{a}RATINGS"
    if {"ZRATING", "ZRATINGDATAPOINT", join} <= tables and r:
        owner = dict((rating, app) for app, rating in con.execute(f"select Z_{a}APPLICATIONS, Z_{r}RATINGS from {join}"))
        current = con.execute("select Z_PK, ZSTORE, ZDATE, ZUSERRATINGCOUNT, ZAVERAGEUSERRATING from ZRATING").fetchall()
        store_of = {pk: store for pk, store, *_ in current}
        # the dated points first, then each country's current numbers (which win on the same day)
        for rating, ts, n, avg in con.execute("select ZRATING, ZDATE, ZUSERRATINGCOUNT, ZAVERAGEUSERRATING "
                                              "from ZRATINGDATAPOINT order by ZDATE"):
            out["ratings"].append((owner.get(rating), store_of.get(rating), ts, n, avg))
        out["ratings"] += [(owner.get(pk), store, ts, n, avg) for pk, store, ts, n, avg in current]
    elif "ZRATING" in tables:
        skipped.append({"what": "ratings", "count": None, "why": "this Astro version links ratings to apps differently"})
    join = f"Z_{k}TAGS"
    if "ZTAG" in tables and join in tables and t:
        out["tags"] = dict(con.execute("select Z_PK, ZNAME from ZTAG"))
        out["keywordTags"] = con.execute(f"select Z_{k}KEYWORDS, Z_{t}TAGS from {join}").fetchall()
    return out


# ── Mapping into the desk ────────────────────────────────────────────────

def plan(data):
    """The rows to write and the summary, without touching the desk's database."""
    skipped = list(data["skipped"])
    apps, lists, bad_platform = {}, {}, 0
    for a in data["apps"]:
        if a["platform"] not in PLATFORMS:
            bad_platform += 1
            continue
        aid = str(a["appId"] or "").strip()
        if aid.isdigit() and len(aid) >= 6:
            apps[a["pk"]] = a | {"appId": aid}
        else:
            lists[a["pk"]] = a
    if bad_platform:
        skipped.append({"what": "apps", "count": bad_platform, "why": "not an iPhone or iPad app (the desk reads the iOS App Store)"})
    kw, bad_store, orphan = {}, 0, 0
    for k in data["keywords"]:
        store, term = (k["store"] or "").lower(), core.norm(k["text"] or "")
        if k["app"] not in apps and k["app"] not in lists:
            orphan += 1
            continue
        if not term or not apple.STORES.get(store, {}).get("sf"):
            bad_store += 1
            continue
        kw[k["pk"]] = k | {"term": term, "store": store}
    if bad_store:
        skipped.append({"what": "keywords", "count": bad_store, "why": "empty, or a store the desk doesn't know"})
    if orphan:
        skipped.append({"what": "keywords", "count": orphan, "why": "their app was skipped"})

    rows = {"apps": [], "keywords": [], "history": [], "groups": []}
    first = {}
    for k in kw.values():
        d = to_day(k["updated"])
        if d:
            first[k["app"]] = min(first.get(k["app"], d), d)
    for pk, a in apps.items():
        rows["apps"].append((a["appId"], a["name"], a["developer"], None, first.get(pk) or core.today()))
        if a["folder"] in data["folders"]:
            rows["groups"].append((SOURCE, "folder", data["folders"][a["folder"]] or "", a["appId"], "", ""))
    for k in kw.values():
        app = apps.get(k["app"])
        d = to_day(k["updated"])
        if app:
            rows["keywords"].append((app["appId"], k["term"], k["store"], d or core.today()))
            if d and k["rank"] is not None:
                rows["history"].append((app["appId"], k["term"], k["store"], d, "rank",
                                        None if k["rank"] >= NOT_RANKED else k["rank"], SOURCE))
        else:
            rows["groups"].append((SOURCE, "list", lists[k["app"]]["name"] or "", "", k["term"], k["store"]))
        if d:
            for kind in ("popularity", "difficulty"):
                if k[kind] is not None:
                    rows["history"].append(("", k["term"], k["store"], d, kind, k[kind], SOURCE))
    no_kw = 0
    for kpk, ts, rank in data["points"]:
        k = kw.get(kpk)
        if not k or k["app"] not in apps or ts is None:
            no_kw += 1
            continue
        rows["history"].append((apps[k["app"]]["appId"], k["term"], k["store"], to_day(ts), "rank",
                                None if rank is None or rank >= NOT_RANKED else rank, SOURCE))
    if no_kw:
        skipped.append({"what": "rank points", "count": no_kw, "why": "they belong to a keyword list or a skipped keyword "
                                                                     "(a list has no app to rank)"})
    no_app = 0
    for app_pk, store, ts, n, avg in data["ratings"]:
        a = apps.get(app_pk)
        if not a or ts is None or not store:
            no_app += 1
            continue
        d = to_day(ts)
        if n is not None:
            rows["history"].append((a["appId"], "", store.lower(), d, "rating_count", n, SOURCE))
        if avg is not None:
            rows["history"].append((a["appId"], "", store.lower(), d, "rating_avg", round(avg, 4), SOURCE))
    if no_app:
        skipped.append({"what": "rating points", "count": no_app, "why": "no App Store app or no date"})
    for kpk, tpk in data["keywordTags"]:
        k = kw.get(kpk)
        if k and tpk in data["tags"]:
            app = apps.get(k["app"])
            rows["groups"].append((SOURCE, "tag", data["tags"][tpk] or "", app["appId"] if app else "", k["term"], k["store"]))
    # same key twice (several points on one day): the later one wins, as in Astro
    hist = {}
    for r in rows["history"]:
        hist[r[:5] + (r[6],)] = r
    rows["history"] = list(hist.values())
    rows["groups"] = list(dict.fromkeys(rows["groups"]))
    found = {"apps": len(apps), "keywordLists": len(lists), "keywords": len(rows["keywords"]),
             "listKeywords": sum(1 for g in rows["groups"] if g[1] == "list"),
             "historyPoints": len(rows["history"]), "groups": len(rows["groups"])}
    return rows, found, skipped


def write(rows):
    """Write planned rows; returns how many were new. Re-running adds nothing twice."""
    con = core.db()
    with con:
        new = {
            "apps": con.executemany("insert or ignore into apps values (?,?,?,?,?)", rows["apps"]).rowcount,
            "keywords": con.executemany("insert or ignore into keywords values (?,?,?,?)", rows["keywords"]).rowcount,
            "historyPoints": con.executemany(
                "insert into history values (?,?,?,?,?,?,?) on conflict do update set value=excluded.value "
                "where value is not excluded.value", rows["history"]).rowcount,
            "groups": con.executemany("insert or ignore into item_groups values (?,?,?,?,?,?)", rows["groups"]).rowcount,
        }
    return new


def run(path, dry_run=False):
    """Import one Astro file (copied first). Returns {"source", "found", "imported", "skipped"}."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise ValueError(f"No such file: {path}")
    if not is_astro_store(path):
        raise ValueError("That file isn't an Astro database (its tables don't match).")
    with tempfile.TemporaryDirectory(prefix="aso-desk-astro-") as tmp:
        copy = copy_store(path, tmp)
        con = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
        try:
            data = read(con)
        finally:
            con.close()
    rows, found, skipped = plan(data)
    out = {"source": str(path), "found": found, "skipped": skipped, "dryRun": dry_run}
    if not dry_run:
        out["imported"] = write(rows)
        if rows["keywords"]:
            out["note"] = ("Ranks for the imported keywords start with the next daily run: one App Store "
                           f"request per keyword and country ({core.refresh_progress()['pairs']} now).")
    return out


def summary_lines(r):
    f, lines = r["found"], [f"Astro file: {r['source']}"]
    lines.append(f"Found {f['apps']} apps, {f['keywords']} tracked keywords, {f['keywordLists']} keyword lists "
                 f"({f['listKeywords']} keywords), {f['historyPoints']} history points, {f['groups']} group entries.")
    if "imported" in r:
        i = r["imported"]
        lines.append(f"Imported (new): {i['apps']} apps, {i['keywords']} keywords, {i['historyPoints']} history points, "
                     f"{i['groups']} group entries.")
    else:
        lines.append("Dry run: nothing written.")
    for s in r["skipped"]:
        lines.append(f"Skipped {s['count'] if s['count'] is not None else ''} {s['what']}: {s['why']}.".replace("  ", " "))
    if r.get("note"):
        lines.append(r["note"])
    return lines


def main(argv):
    args = [a for a in argv if a and not a.startswith("--")]
    if args:
        path = args[0]
    else:
        stores = find_stores()
        if not stores:
            print("No Astro database found on this Mac. Give its path: make import-astro FILE=path/to/file.sqlite")
            return 1
        path = stores[0]["path"]
    try:
        r = run(path, dry_run="--dry-run" in argv)
    except ValueError as e:
        print(e)
        return 1
    print("\n".join(summary_lines(r)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
