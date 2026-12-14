# AGENTS.md

Notes for AI agents (and people) working on this repo. `CLAUDE.md` is a
symlink to this file.

## What this is

ASO desk: a free, self-hosted App Store Optimization tool for iOS apps,
built so an agent can do the ASO job that people usually pay ASO software
for: keyword research, popularity and difficulty, rank tracking, rival
analysis, idea scans for new niches, and drafts of the title, subtitle and
keyword field. Agents use it through the MCP server (15 tools) or the plain
JSON HTTP API. A web app shows the same data to people. Everything lives in
one SQLite file. See README.md for what each number means.

It does not publish anything: it never writes to App Store Connect or Apple
Ads. The Apple Ads sign-in and its 2FA code need a person.

## Layout

```
desk/server.py          web app, JSON API, background worker, daily run
desk/ui.html            the page shell; the front end is desk/static/app.js and app.css (plain, no build)
desk/static/            front end, logo.svg and the app icons
desk/desk_core.py       apps, keywords, rivals, popularity, difficulty, suggestions, scans
desk/apple.py           every App Store request: paced, budgeted, cached
desk/apple_ads_auth.py  Apple Ads web sign-in (SRP, 2FA) and exact popularity reads
desk/signals.py         the autocomplete signal behind the popularity estimate
desk/import_astro.py    import an Astro database (copy, read-only) into the desk
desk/config.py          all settings (ASO_DESK_* environment variables)
desk/model.json         the estimate's lookup table and measured error
desk/stores.json        every App Store storefront id
mcp_server.py           MCP server (stdio, 15 tools)
tests/                  offline tests
docs/                   comparison (compare/: the dated side-by-side), screenshots, launchd template, MCP config
```

Screenshots in `docs/screenshots` come from a separate demo desk (its own `ASO_DESK_DATA_DIR` in a temp
folder) tracking public apps only, with real, paced App Store reads. Never take them from a personal desk.

Data lives in `ASO_DESK_DATA_DIR` (default `./data`): `desk.sqlite`,
`.apple_ads_session.json` (Apple Ads cookies, chmod 600), `.apple.lock`, and
off macOS `.apple_ads_password` (chmod 600, written by "Connect Apple Ads").

## Commands

```sh
make setup   # .venv + requirements.txt (requests, mcp). Non-interactive.
make run     # web app on http://127.0.0.1:9090
make test    # offline tests
make mcp     # MCP server on stdio
make bench   # query timings on synthetic data (100 apps, 3,000 keywords)
make import-astro [FILE=path]   # import from Astro (no FILE: the database found on this Mac)
```

The only step that needs a human is the Apple Ads sign-in: typing the Apple
ID and password into "Connect Apple Ads" in the app, and the 2FA code after.
Don't try to do either for the user.

## Configure

All settings are `ASO_DESK_*` environment variables, read in
`desk/config.py`. The README has the full table. For a second instance (a demo
or a test), set its own `ASO_DESK_DATA_DIR` and `ASO_DESK_PORT`, and start it
with `--no-apple-ads --no-nightly`.

## Add the MCP server

Claude Code: `claude mcp add aso -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"`

Codex: `codex mcp add aso -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"`

Other clients: `docs/mcp.json`. If you changed `ASO_DESK_DATA_DIR`, put it in
the client's `env` setting: MCP clients don't pass the shell's environment.

## HTTP API

JSON over HTTP on the web app's address. No auth: keep it on 127.0.0.1.

- `GET /api/status`, `/api/apps` (each with `stores`: `[{code, keywords, topTen}]`), `/api/stores`
- `GET /api/keywords?app=<id>[&store=us][&days=30]`: the keyword table. Rows carry `listSize` and `top10`
  (ids from the latest read); `field` maps those ids, the rivals and the app to `{name, icon, ratings}`
  from the cache
- `GET /api/keyword?app=<id>&term=<kw>&store=us`: one keyword in detail (why it's hard, who ranks)
- `GET /api/keywords/table?[app=<id>][&store=us][&source=apple,estimate][&sort=rank][&order=asc][&limit=50][&offset=0]`:
  every tracked keyword across apps, paged (`total`, `nextOffset`, `rows`). Sorts: keyword, app, store, rank,
  change, popularity, difficulty, added. Sources: apple, apple-weekly, estimate, none. Unknown values sort last.
  Rows carry `listSize` and `top` (first 5 ids); `field` maps them to `{name, icon}`
- `GET /api/ranking?app=<id>&term=<kw>[&store=us][&offset=0][&limit=50]`: every app in the keyword's latest
  read, in order, paged (max 100). Details come from the cache only; unknown apps queue one budgeted lookup
  (`lookingUp`, `lookupError`)
- `GET /api/history?[app=][&keyword=][&store=][&kind=][&source=astro]`: imported dated points
  (kinds: rank, popularity, difficulty, rating_count, rating_avg). `GET /api/groups?[kind=folder|tag|list]`
- `POST /api/import/astro` `{"action": "detect" | "preview" | "run", "path"?}`: find Astro databases on this
  Mac, count what one holds, or import it (default: the newest found). Local only, like the password routes.
- `GET /api/refresh`: today's rank refresh: unique pairs, done, remaining, ETA, budget left, next run
- `GET /api/settings`, `POST /api/settings` `{"dailyBudget": n | null, "notifyUrl": url | ""}`: App Store requests
  per 24 hours (10-10000; null = back to `ASO_DESK_BUDGET`) and where to POST "a 2FA code is waiting" (http(s);
  "" clears it, then `ASO_DESK_NOTIFY_URL` applies). GET shows only the URL's host. The 3 s spacing and the
  30-minute pause are not settings.
- `GET /api/prefs`, `POST /api/prefs` `{"pins": [appId] | null, "recent": [appId], "country": {appId: code | null}}`:
  the web app's pinned and recent apps (null pins = the first 5) and each app's chosen country (null = all)
- `GET /api/listing?app=<id>`: live listing, keyword field draft, title ideas
- `GET /api/suggestions?app=<id>`, `/api/ideas`, `/api/rivals?app=<id>`
- `GET /api/rivals/changes?app=<id>&since=YYYY-MM-DD&type=version,price`: rival change events (all optional)
- `GET /api/rivals/digest?app=<id>[&end=YYYY-MM-DD]`: the 7 days up to `end`, per app
- `GET /api/rivals/suggested?app=<id>[&store=gb]`: apps above you in the stored top 10s of your keywords,
  without tracked or dismissed ones: `{"items": [{appId, name, icon, seller, ratings, rating, above, keywords,
  store, kind, reason}], "of", "dismissed", "lookingUp"}`. kind: direct, beatable, big or adjacent (null until
  looked up), in that order. Unknown names queue one paced lookup; no other Apple request
- `POST /api/rivals/track-direct` `{"app"}`: track every direct-rival suggestion. `POST /api/rivals/auto-seen`
  `{"app", "undo"?}`: hide the daily run's auto-track notice, or undo it (those rivals are never auto-added again).
  Auto-track (setting `autoTrackRivals`, default on) adds direct rivals in the daily run, up to 3 rivals per app
- `GET /api/appsearch?q=<link | id | name>`: find an app to add (a name costs one App Store search)
- `POST /api/apps` `{"appId"}`, `/api/apps/remove` `{"appId"}`
- `POST /api/keywords` `{"app", "keywords", "store"}`, `/api/keywords/remove`, `/api/keywords/refresh` `{"keyword", "store"}`, `/api/keywords/move` `{"app", "keyword", "from", "to"}`
- `POST /api/rivals` `{"app", "rivalId"}`, `/api/rivals/remove`, `/api/rivals/dismiss` and `/api/rivals/undismiss`
  `{"app", "rivalId"}` (hide or restore a suggested rival)
- `POST /api/niches` `{"name"}`, `/api/niches/remove`, `/api/niches/rescan`
- `POST /api/suggestions/refresh` `{"app"}`
- `POST /api/ads/signin`, `/api/ads/code` `{"code"}`: Apple Ads sign-in (a person types the code)
- `POST /api/ads/connect` `{"appleId", "password"}`, `/api/ads/disconnect`: save or delete the Apple ID's
  password. Only from this machine (loopback address and Host, JSON body) unless
  `ASO_DESK_ALLOW_REMOTE_CONNECT=1`, because the API has no login. Never call these for the user.
- `POST /api/ads/org` `{"orgId"}`: pick the Apple Ads account when `asc` finds several (`adsOrgs` in status)

Writes that need Apple are queued; poll `GET /api/status` (`queue`) to see them finish.

## Rules

- **One read per keyword and country.** Ranks come from one App Store search a
  day per unique (keyword, store), stored in `reads` and shared by every app
  that tracks it (and its rivals). 100 apps on 1,500 shared keywords cost
  1,500 reads, not one per app. Keep it that way.
- **Pace Apple.** Every App Store request goes through `apple._paced_get`
  (3 s apart, a daily budget, a 30-minute pause after a 429 or 403). Never
  call Apple another way, never lower the gap, and never loop on errors.
  Apple Ads sign-ins follow the limits in `apple_ads_auth.py`; don't loosen them.
- **Never log secrets.** No password, cookie, token, 2FA session header or
  session file content in logs, errors, the database's state rows, tests or
  commits.
- **Tests never call Apple.** `tests/test_mcp.py` runs the MCP server with
  `ASO_DESK_OFFLINE=1` against a throwaway data folder. `tests/test_apple_ads.py`
  uses a fake Apple. Keep it that way.
- **Keep facts and estimates apart.** Every popularity carries its source
  (`apple`, `apple-weekly`, `estimate`) and error. Don't show a guess as a fact.
- **Stay small.** Standard library plus `requests` and `mcp`. Ask before
  adding a dependency.
- **Astro files are someone's data.** Read a real Astro database only to learn
  its schema; tests use the made-up one built in `tests/test_import_astro.py`.
  Never open the original for writing (the import copies it first). Astro is
  named for compatibility only; it's a trademark of its owner.
- **Don't commit data.** `data/`, `*.sqlite` and session files are git-ignored.
