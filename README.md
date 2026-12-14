<p align="center"><img src="desk/static/logo.svg" alt="" width="72"></p>
<h1 align="center">ASO desk</h1>

<p align="center"><b>Free, AI-native App Store Optimization that runs on your machine.</b><br>
Your agent does the keyword work you would otherwise pay ASO software for.</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/standings-light.png">
    <img alt="Standings: each keyword as a lane from #1 to out, showing the real top 10 apps, your app and your rivals" src="docs/screenshots/standings-dark.png">
  </picture>
</p>

- **Full rankings.** Every keyword lane shows the real top 10, and one click opens all ~250 apps ranking for it.
- **Labelled rivals.** Apps beating you are sorted into direct rival, beatable, big player and adjacent, with the reason; direct rivals are tracked automatically (up to 3 per app, with Undo).
- **Countries.** A picker per app; track a keyword in any App Store country.
- **Links.** Every app has ⋯ → copy its App Store link, open it in the App Store or in Sensor Tower.
- **Change tracker.** Rivals' titles, subtitles, screenshots, prices, versions, ratings and rank jumps, day by day.
- **Import from Astro.** Bring your apps, keywords and history across in one step.
- **15 MCP tools** for Claude Code, Codex and other agents, plus a plain JSON API.

| | |
|:-:|:-:|
| <img src="docs/screenshots/ranking-sheet.png" alt="The full ranking for a keyword, opened from an app icon in its lane" width="420"> | <img src="docs/screenshots/keyword-detail.png" alt="An expanded keyword: popularity, difficulty and why, who ranks" width="420"> |
| **Every app ranking**, from any lane icon | **Why it's hard**, and who ranks |
| <img src="docs/screenshots/table.png" alt="Table view with the apps in each ranking" width="420"> | <img src="docs/screenshots/country-picker.png" alt="Country picker" width="420"> |
| **Table view** with apps in ranking | **Country picker** |
| <img src="docs/screenshots/suggested-rivals.png" alt="Suggested rivals grouped as direct rival, beatable, big player and adjacent" width="420"> | <img src="docs/screenshots/auto-track.png" alt="Notice after direct rivals were tracked automatically, with Undo" width="420"> |
| **Suggested rivals**, labelled with the reason | **Auto-track** direct rivals, with Undo |
| <img src="docs/screenshots/links-menu.png" alt="The links menu: copy link, open in App Store, open in Sensor Tower" width="420"> | <img src="docs/screenshots/head-to-head.png" alt="Head to head scoreboards against each rival" width="420"> |
| **⋯ links** on every app | **Head to head** |
| <img src="docs/screenshots/change-log.png" alt="Change log of rivals' App Store changes" width="420"> | <img src="docs/screenshots/rival.png" alt="One rival: scoreboard and shared keywords" width="420"> |
| **Change log** (fills from the second day) | **One rival**, keyword by keyword |
| <img src="docs/screenshots/listing.png" alt="Listing: a keyword field draft" width="420"> | <img src="docs/screenshots/ideas.png" alt="New app ideas: a niche scan" width="420"> |
| **Listing** drafts | **New app ideas** |
| <img src="docs/screenshots/library.png" alt="App library" width="420"> | <img src="docs/screenshots/quick-switch.png" alt="Jump to any app with Cmd-K" width="420"> |
| **Library** | **⌘K** to jump to any app |
| <img src="docs/screenshots/settings.png" alt="Settings: connect Apple Ads, daily budget, Import from Astro" width="420"> | <img src="docs/images/feature-agent.svg" alt="An agent calling ASO desk's MCP tools" width="420"> |
| **Settings**: Apple Ads, budget, Import from Astro | **Your agent** calls the same data |

Screenshots: a demo desk on 2026-12-13 tracking Duolingo, Strava and Headspace in the US store, with
real, paced App Store reads. It isn't signed in to Apple Ads, so popularity is the desk's own estimate
(the **est ±8** label). The change log is empty because it starts on a desk's second day.

<details>
<summary><b>How it works</b></summary>

```mermaid
flowchart LR
  A["App Store<br>search, autocomplete, lookup"] --> D
  B["Apple Ads<br>your own sign-in"] --> D
  D[("ASO desk<br>one SQLite file")] --> W["Web app<br>127.0.0.1:9090"]
  D --> M["MCP server + HTTP API"]
  M --> G["Your agent<br>Claude Code, Codex, …"]
```

Requests to Apple are paced (3 s apart, daily budget). Everything stays on your machine.
</details>

## Quick start

```sh
git clone <this repo> aso-desk && cd aso-desk
make setup
make run        # then open http://127.0.0.1:9090
```

Python 3.10+. `make test` runs the offline tests.

## Switching from Astro

```mermaid
flowchart LR
  A["Astro's database<br>(found on this Mac, or a file you pick)"] -- "copied, read-only" --> I["Import"]
  I --> D[("ASO desk")]
  D --- X["apps, keywords per country,<br>rank, popularity, difficulty and<br>ratings history, folders, tags"]
```

```sh
make import-astro                      # the Astro database found on this Mac
make import-astro FILE=~/Downloads/backup.sqlite
```

Or `POST /api/import/astro` with `{"action": "detect" | "preview" | "run", "path"}`. The import reads
a copy and never writes to Astro's file. Running it again adds only what's new. Imported points are
labelled **astro**. Astro has no "my app" flag, so every app arrives as yours; turn some into rivals
afterwards. Astro "apps" without an App Store id (keyword lists) are kept as lists, not tracked
daily. Astro keeps only the latest popularity and difficulty, so those arrive as one point each.

Astro is a trademark of its owner. ASO desk isn't affiliated with it; it reads the file format only
so you can bring your own data.

## Use it with an agent

```sh
claude mcp add aso -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"   # or: codex mcp add aso -- …
```

| You ask | Tools it calls |
|---|---|
| "Find low-difficulty keywords for my meditation app and draft a subtitle." | `keyword_suggestions` `keyword_difficulty` `app_plan` |
| "Track 'sleep sounds' in the US and UK. Which rivals passed me this week?" | `add_keywords` `get_rival_report` `get_keyword_history` |
| "Is 'plant care' worth building an app for?" | `idea_scan` `keyword_popularity` `keyword_difficulty` |
| "Write me a new 100-character keyword field." | `app_plan` |

**Automated:** research, measuring, daily ranks, rival comparison, idea scans, keyword field and title drafts.
**Not automated:** publishing (the desk never writes to App Store Connect), the Apple Ads sign-in and its 2FA code, screenshots, descriptions, localization, A/B tests.

<details>
<summary><b>All 15 MCP tools, other clients, HTTP API</b></summary>

| Tool | What it does |
|---|---|
| `list_apps` | Tracked apps with keyword and rival counts |
| `add_app` | Track an app by id or App Store link |
| `get_app_keywords` | Rank, popularity (with source), difficulty per keyword |
| `add_keywords` / `remove_keywords` | Track or stop tracking keywords in a country |
| `get_keyword_history` | Daily rank for one keyword |
| `get_rival_report` | Your rank and each rival's from the same read |
| `suggest_rivals` | Apps beating you on your keywords, each labeled direct rival, beatable, big player or adjacent, with the reason |
| `set_rivals` | Replace an app's rival list |
| `get_rival_changes` | What rivals changed (title, version, notes, price, ratings, screenshots, icon, rank jumps), or a weekly digest |
| `keyword_popularity` | Popularity, with its source and error |
| `keyword_difficulty` | Difficulty, its reason and the top 10 apps |
| `keyword_suggestions` | Checked keyword ideas, scored |
| `idea_scan` | Searches, popularity, difficulty and the gap for a niche |
| `app_plan` | Everything for one app, plus a keyword field and title ideas |

Other clients: copy [docs/mcp.json](docs/mcp.json) and fix the paths. MCP clients don't pass your
shell's environment, so put any `ASO_DESK_*` setting in the client's `env`.

HTTP: the web app's JSON API, e.g. `GET /api/keywords?app=<id>`. [AGENTS.md](AGENTS.md) lists every route.
</details>

## Where the numbers come from

| Number | Source | Label |
|---|---|---|
| Rank | The App Store app's own search order, read daily | `#3`, "not ranked" |
| Popularity | Apple Ads' own number, via your sign-in | **Apple** |
| Popularity | Apple's weekly top searches (optional `asc` CLI) | **Apple ±2** |
| Popularity | Our estimate from App Store autocomplete | **est ±8** |
| Difficulty | Top apps' ratings and names, with the reason | score + reason |

These are **unofficial endpoints** of the App Store and Apple Ads web apps. They can break without
notice. You use your own Apple account. Requests are rate-limited on purpose.

<details>
<summary><b>More on accuracy</b></summary>

The estimate's held-out check on 60 US terms: median miss 4, mean 7.5 (guessing the median every
time: 14). It tells 5 from ~25 from 50+, not 20 from 30. Outside the US its error is unmeasured.
See [docs/comparison.md](docs/comparison.md) for a small one-day test against other tools.
</details>

<details>
<summary><b>Apple Ads sign-in (optional, for exact popularity)</b></summary>

1. Create a separate Apple ID. In Apple Ads, invite it with the **Account Read Only** role.
2. In the desk, open **Settings** (the gear), type the Apple ID and password under Apple Ads and
   click **Save and sign in**. On macOS the password goes into the Keychain (`aso-desk-apple-ads`); elsewhere into
   `data/.apple_ads_password` (`chmod 600`). This works only from the machine the desk runs on.
3. Type the 2FA code into the boxes it shows. When a code is waiting later, every page shows a
   banner, macOS shows a notification, and the desk posts to the notification URL (e.g. an ntfy
   topic) if you set one in Settings or `ASO_DESK_NOTIFY_URL`.

Or by hand: `security add-generic-password -s aso-desk-apple-ads -a you@example.com -w`, or a
`chmod 600` file with `ASO_DESK_APPLE_ID` and `ASO_DESK_APPLE_PASSWORD_FILE`.

It signs in again by itself at most once per 6 hours and 3 times a day, waits 24 hours after a
rate limit, and only reads popularity. To revoke: remove the user in Apple Ads and click
**Disconnect** (it deletes the saved password and the session).
</details>

<details>
<summary><b>Configuration</b></summary>

All optional environment variables.

| Variable | Default | What it does |
|---|---|---|
| `ASO_DESK_DATA_DIR` | `./data` | Database and Apple Ads session |
| `ASO_DESK_HOST` / `ASO_DESK_PORT` | `127.0.0.1` / `9090` | Where the web app listens (no login: keep it local) |
| `ASO_DESK_BUDGET` | `1000` | App Store requests per rolling 24 hours (also settable in the app: `POST /api/settings`). The daily rank refresh needs about one per unique keyword and country, so raise it past that number for big lists |
| `ASO_DESK_DAILY_HOUR` | `6` | Hour of the daily refresh |
| `ASO_DESK_APPLE_ID` | – | Apple ID email for Apple Ads |
| `ASO_DESK_KEYCHAIN_SERVICE` | `aso-desk-apple-ads` | macOS Keychain item with its password |
| `ASO_DESK_APPLE_PASSWORD_FILE` | – | Or: a `chmod 600` file with the password |
| `ASO_DESK_ADS_APP_ID` | your first app, else a rival | App id sent with popularity reads |
| `ASO_DESK_USE_ASC` | `auto` | Use the optional [`asc`](https://asccli.sh) CLI if on PATH; `0` = never |
| `ASO_DESK_ADS_ORG_ID` | found with `asc` | Apple Ads account id, for `asc ads`; with several, pick one in the app |
| `ASO_DESK_NOTIFY_URL` | – | Also POST "a 2FA code is waiting" here (ntfy or any webhook). A URL set in Settings wins |
| `ASO_DESK_ALLOW_REMOTE_CONNECT` | – | `1` = allow "Connect Apple Ads" from other machines (sends the password over plain HTTP) |

Server flags: `--no-apple-ads`, `--no-nightly`. Keep it running on a Mac with
[docs/launchd/aso-desk.plist](docs/launchd/aso-desk.plist).
</details>

<details>
<summary><b>Privacy and limitations</b></summary>

- Everything stays on your machine. No telemetry. The desk talks only to Apple.
  The session file is `chmod 600`; nothing logs passwords, cookies or tokens.
- iOS App Store only. Suggestions and idea scans use the US store.
- Without an Apple Ads sign-in, popularity is an estimate (±8), and a new one takes ~20 s.
- Live listing text needs the optional `asc` CLI.
- The Keychain option is macOS only. Linux is untested.
</details>

## How it compares

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/rank-accuracy-dark.svg">
  <img alt="Correct ranks on 6 disputed keywords: ASO desk 6 of 6, Astro 5 of 6, AsoBeast 0 of 6" src="docs/images/rank-accuracy-light.svg" width="560">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/popularity-vs-astro-dark.svg">
  <img alt="Popularity for 27 US keywords, ASO desk (Apple Ads) vs Astro: 21 of 27 within 4 points" src="docs/images/popularity-vs-astro-light.svg" width="560">
</picture>

A small one-day test (2026-12-13, US). The desk's popularity there is Apple Ads' own number, read
through a sign-in. Feature matrix, prices and side-by-side screenshots: [docs/comparison.md](docs/comparison.md).

## Contributing

Issues and PRs welcome. Keep it small (plain Python plus `requests` and `mcp`), run `make test`
(tests never call Apple), keep Apple requests paced, never commit secrets. See [AGENTS.md](AGENTS.md).

MIT licensed. See [LICENSE](LICENSE).
