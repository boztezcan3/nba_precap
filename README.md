# Worth Watching (spoiler-free NBA picks)

1. Create a GitHub repo and upload these files (keep the `.github/workflows` folder).
2. Settings > Pages > Source: "Deploy from a branch", branch `main`, folder `/docs`.
3. Actions tab > "Update watchlist" > Run workflow (first run). After that it runs every 2 days.
4. Your page: https://YOUR-USER.github.io/YOUR-REPO/

Tune `FAV_PLAYERS`, `FAV_TEAMS`, `WEIGHTS`, `DAYS_BACK` at the top of build.py.
`docs/debug.json` shows every game's score breakdown (it contains spoilers; don't open it before watching).

## Past precaps
Every run also saves that day's edition to `docs/archive/YYYY-MM-DD.html` and rebuilds `docs/past.html`
(linked from the main page). Re-running on the same day replaces that day's edition.

## Major injuries
`MAJOR_PLAYERS` in build.py = All-Stars + All-NBA from the last 3 seasons. Penalty =
`INJURY_PENALTY * (listed players who didn't play / listed players on both rosters)`. Update the list after each
All-Star/All-NBA announcement.

## Monthly digest (manual)
Actions tab > Update watchlist > Run workflow > mode: `monthly`. Scores the last 30 days, keeps the top 10, saves it
under Past precaps with a "Monthly" tag. It does not replace the main page. Takes a few minutes.

## One workflow
Settings > Pages > Source must be **GitHub Actions** (not "Deploy from a branch"); the workflow deploys the page itself.

## Watched page + ratings
- Every scored game's breakdown is saved to `data/games.json`; your ratings to `data/ratings.json`.
- On any precap card tap "Watched it? Rate it" and a number. GitHub opens a prefilled issue; press **Submit new issue**
  (you must be logged in). The workflow saves the rating, rebuilds `docs/watched.html`, closes the issue and redeploys.
- Only issues opened by the repo owner with a title starting `RATE ` are accepted.
- Actions > Update watchlist > Run workflow > mode `watched` rebuilds the page from `data/ratings.json` (e.g. after editing it by hand).
- Highlights are calculated per game and shown on the Watched page, but they are not part of the watch score.

## Season backfill
Run mode `season` once to score every regular-season game since Oct 1 that isn't saved yet (skips known games). The Watched
page's "rate another game" list then shows the top 100 unrated games of the season by watch score.
