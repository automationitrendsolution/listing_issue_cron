# Listing issue cron

Reads every open issue on Amazon's **Account Health > Product Policies** page
and saves them to the MySQL table `account_health_issues`. It never changes
anything on Amazon.

**Status:** reading and saving both work (first save: 21 Dec 2026, 32 issues).
Not yet done: the daily schedule, which depends on how long the sign-in lasts.

## Commands

| Command | What it does |
|---|---|
| `uv sync` then `uv run playwright install chromium` | Install (first time only) |
| `uv run python run.py --login` | Sign in by hand; the session is saved in `data/session/` |
| `uv run python run.py --dry-run` | Read and show the issues, and write a CSV to `data/preview/`. Never opens the database |
| `uv run python run.py` | Read the issues and **save them** |
| `uv run python run.py --check-session` | Open the page unattended; result is added to `logs/session_checks.log` |
| `uv run python run.py --inspect-page` | Record the page to `data/inspect/`, for when Amazon changes it |
| `uv run pytest` | Run the tests (no Amazon or MySQL access) |

Add `--headed` to watch the browser.

## How the table is kept

One row per issue; rows are never deleted. All `*_at` times are UTC.

| `tracking_status` | Meaning |
|---|---|
| `open` | On Amazon's list in the last run |
| `resolved` | Left the list; `resolved_at` is when that was noticed |
| `expired` | Left the list only because it is older than the 180 days Amazon shows |

Nothing is saved unless the number of issues read matches Amazon's own count in
every category. A save either completes fully or changes nothing.

## When it fails

| Exit code | Meaning | What to do |
|---|---|---|
| 2 | A setting is wrong or missing | Read the message, fix `.env` |
| 3 | Amazon wants a person to sign in | Run `--login` |
| 4 | The page is not as expected | Look in `data/screenshots/`; run `--inspect-page` |
| 6 | Issues read do not match Amazon's count | Run again; nothing was saved |
| 7 | An issue has no ID, category or date | Amazon changed its data; the code needs updating |
| 9 | Database problem | Nothing was changed; check the server and `.env` |
| 11 | Another run is in progress | Wait for it |

Settings are in `.env` (see `.env.example`). `.env`, `data/session/`,
`data/inspect/` and `data/preview/` are private: do not share or commit them.
