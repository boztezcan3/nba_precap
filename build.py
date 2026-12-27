#!/usr/bin/env python3
"""Spoiler-free "what should I watch" page for the NBA.

Pulls finished games from the last DAYS_BACK days from ESPN's public JSON feeds,
scores each one on YOUR criteria, and writes docs/index.html with the top TOP_N.
No scores, winners or box-score links ever reach the page.
"""
import argparse, html, json, os, re, sys, time, unicodedata, math
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

# ───────────────────────── YOUR SETTINGS ─────────────────────────
DAYS_BACK = 2          # window: this many ET days before today
TOP_N = 5
MONTHLY_DAYS = 30      # manual "--monthly" digest: window and list size
MONTHLY_TOP_N = 10
RATE_LIST_SIZE = 100   # Watched page: "rate another game" list = top N unrated games of the season by watch score
SHOW_REASONS = True    # tags like "Comeback" / "Clutch finish" (mild hints, no winners/scores)

FAV_PLAYERS = ["Luka Doncic", "Victor Wembanyama", "Nikola Jokic", "LeBron James", "Alperen Sengun"]
FAV_TEAMS = []         # ESPN abbreviations, e.g. ["LAL", "SA", "DEN"] (Spurs = SA, Knicks = NY)

# Weights add up to 100. Tune to taste.
WEIGHTS = {
    "clutch": 20,      # tight game in the last 5 min of regulation / OT
    "comeback": 10,    # winner overcame a big deficit
    "lead_changes": 5,
    "star": 20,        # best individual game score of anyone
    "favorites": 25,   # your players / teams played, and played well
    "team_quality": 20,  # how good the two teams are (win %, early-season shrunk toward .500)
}
# Subtracted from the total: INJURY_PENALTY * (major players who didn't play / major players on the two rosters)
# e.g. 5 qualifying players across both teams, 3 sat out -> 20 * 3/5 = -12 points
INJURY_PENALTY = 20

# All-Stars + All-NBA selections from the 2023-24, 2024-25 and 2025-26 seasons.
# Update this after each All-Star / All-NBA announcement to keep it a rolling 3 years.
MAJOR_PLAYERS = [
    "Giannis Antetokounmpo", "Tyrese Haliburton", "Damian Lillard", "Jayson Tatum", "Joel Embiid",
    "Bam Adebayo", "Paolo Banchero", "Jaylen Brown", "Jalen Brunson", "Tyrese Maxey",
    "Donovan Mitchell", "Julius Randle", "Trae Young", "Scottie Barnes", "LeBron James",
    "Kevin Durant", "Nikola Jokic", "Luka Doncic", "Shai Gilgeous-Alexander", "Stephen Curry",
    "Anthony Edwards", "Devin Booker", "Paul George", "Kawhi Leonard", "Karl-Anthony Towns",
    "Anthony Davis", "James Harden", "Jaren Jackson Jr.", "Jalen Williams", "Darius Garland",
    "Evan Mobley", "Cade Cunningham", "Tyler Herro", "Victor Wembanyama", "Pascal Siakam",
    "Alperen Sengun", "Kyrie Irving", "Domantas Sabonis", "Jamal Murray", "Jalen Johnson",
    "Jalen Duren", "Chet Holmgren", "Deni Avdija", "Norman Powell", "De'Aaron Fox", "Brandon Ingram",
]
# ─────────────────────────────────────────────────────────────────

REPO = os.environ.get("GITHUB_REPOSITORY", "boztezcan3/nba_precap")
DATA = Path("data")                      # every scored game + your ratings (committed by the workflow)
ET = ZoneInfo("America/New_York")
# ESPN's public JSON (NBA.com blocks GitHub's servers, ESPN doesn't)
BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
HEADERS = {"User-Agent": "Mozilla/5.0 (nba-watchlist)"}


def get(url, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return s.replace(".", "").replace("'", "").replace("\u2019", "").strip()


def clock_seconds(c):
    """ESPN clocks look like '5:30' or '34.5'."""
    try:
        c = str(c)
        if ":" in c:
            m, sec = c.split(":")
            return int(m) * 60 + float(sec)
        return float(c)
    except (ValueError, TypeError):
        return 0.0


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def num(x):
    try:
        return float(x)
    except (ValueError, TypeError):
        return 0.0


def made_att(x):
    try:
        a, b = str(x).split("-")
        return float(a), float(b)
    except ValueError:
        return 0.0, 0.0


def game_score(st):
    fgm, fga = made_att(st.get("FG"))
    ftm, fta = made_att(st.get("FT"))
    return (num(st.get("PTS")) + 0.4 * fgm - 0.7 * fga - 0.4 * (fta - ftm)
            + 0.7 * num(st.get("OREB")) + 0.3 * num(st.get("DREB"))
            + num(st.get("STL")) + 0.7 * num(st.get("AST")) + 0.7 * num(st.get("BLK"))
            - 0.4 * num(st.get("PF")) - num(st.get("TO")))


def analyze_pbp(plays, home_won):
    """Clutch, comeback, lead changes, final margin from ESPN play-by-play."""
    timeline = []
    for pl in plays:
        if pl.get("homeScore") is None or pl.get("awayScore") is None:
            continue
        timeline.append((int(pl["period"]["number"]), clock_seconds(pl["clock"]["displayValue"]),
                         int(pl["homeScore"]), int(pl["awayScore"])))
    if not timeline:
        return None
    periods = max(t[0] for t in timeline)
    clutch_sec, lead_changes, worst, last_sign = 0.0, 0, 0, 0
    for i, (p, t, hh, aa) in enumerate(timeline):
        m = hh - aa
        sign = (m > 0) - (m < 0)
        if sign and last_sign and sign != last_sign:
            lead_changes += 1
        if sign:
            last_sign = sign
        worst = max(worst, -(m if home_won else -m))  # winner's deficit
        if i + 1 < len(timeline) and p >= 4 and t <= 300 and abs(m) <= 5:
            nxt = timeline[i + 1]
            if nxt[0] == p:
                clutch_sec += max(0, t - nxt[1])
    ot_windows = max(1, periods - 3)  # last 5 of Q4 + each OT
    h, a = timeline[-1][2], timeline[-1][3]
    return {
        "clutch": clamp(clutch_sec / (300 * ot_windows)),
        "comeback": clamp(worst / 20),
        "lead_changes": clamp(lead_changes / 15),
        "margin": abs(h - a),
        "periods": periods,
    }


HIGHLIGHT_CAP = 12  # highlight points that earn the full factor


def analyze_highlights(plays):
    """Estimate highlight-worthiness from ESPN play text. Returns (0-1 score, raw points).

    Weights (tune freely): dunk 1, alley-oop +1, block 1, three from 28+ ft 1.5, clutch three 2,
    go-ahead/tying shot in the last 10s of Q4/OT 4, unanswered run of 12+ points 1.5.
    """
    pts = 0.0
    run_team, run_pts = None, 0
    prev_h = prev_a = 0
    margin_before = 0
    for pl in plays:
        text = (pl.get("text") or "").lower()
        ptype = ((pl.get("type") or {}).get("text") or "").lower()
        p = int((pl.get("period") or {}).get("number") or 0)
        t = clock_seconds((pl.get("clock") or {}).get("displayValue"))
        h, a = pl.get("homeScore"), pl.get("awayScore")
        scoring = bool(pl.get("scoringPlay"))
        if "dunk" in text or "dunk" in ptype:
            if scoring:
                pts += 1
                if "alley" in text:
                    pts += 1
        if " blocks " in text or ptype == "block":
            pts += 1
        if scoring and ("three point" in text or "3-pt" in text or "three-point" in text):
            m = re.search(r"(\d+)-foot", text)
            if m and int(m.group(1)) >= 28:
                pts += 1.5
            if p >= 4 and t <= 120 and abs(margin_before) <= 5:
                pts += 2
        if h is not None and a is not None:
            h, a = int(h), int(a)
            if scoring and p >= 4 and t <= 10:
                # tied or took the lead with the shot
                new_margin = h - a
                if (margin_before <= 0 < new_margin) or (margin_before >= 0 > new_margin) or \
                        (new_margin == 0 and margin_before != 0):
                    pts += 4
            dh, da = h - prev_h, a - prev_a
            if dh > 0 and da == 0:
                team = "h"
            elif da > 0 and dh == 0:
                team = "a"
            else:
                team = None
            if team:
                if team == run_team:
                    run_pts += dh or da
                else:
                    run_team, run_pts = team, dh or da
                if run_pts >= 12 and (dh or da) and run_pts - (dh or da) < 12:
                    pts += 1.5  # count each run once, when it reaches 12
            elif dh or da:
                run_team, run_pts = None, 0
            prev_h, prev_a = h, a
            margin_before = h - a
    return clamp(pts / HIGHLIGHT_CAP), pts


def analyze_box(summary, fav_team_codes):
    best, fav_val, fav_names = 0.0, 0.0, []
    played = {}
    favs = {norm(n) for n in FAV_PLAYERS}
    for team in summary["boxscore"]["players"]:
        played.setdefault(team["team"].get("abbreviation"), set())
        if team["team"].get("abbreviation") in fav_team_codes:
            fav_val = max(fav_val, 0.4)
        for grp in team.get("statistics", []):
            cols = grp.get("labels") or grp.get("names") or []
            for ath in grp.get("athletes", []):
                if ath.get("didNotPlay") or not ath.get("stats"):
                    continue
                st = dict(zip(cols, ath["stats"]))
                mins = num(st.get("MIN"))
                if mins < 1:
                    continue
                gs = game_score(st)
                best = max(best, gs)
                name = ath["athlete"].get("displayName", "")
                played[team["team"].get("abbreviation")].add(norm(name))
                if norm(name) in favs and mins >= 15:
                    fav_fit = 0.4 + 0.6 * clamp((gs - 10) / 25)
                    fav_val = max(fav_val, fav_fit)
                    fav_names.append(name)
    return {"star": clamp((best - 20) / 25), "favorites": fav_val, "fav_names": fav_names, "played": played}


def team_quality(records):
    """0-1. Blends the two teams' average and weaker strength, so two good teams beat one great + one bad."""
    vals = []
    for rec in records:
        w, l = made_att(rec.replace("-", "-", 1))
        wp = (w + 5) / (w + l + 10)  # shrink toward .500 early in the season
        vals.append(clamp((wp - 0.35) / 0.40))
    return 0.6 * sum(vals) / 2 + 0.4 * min(vals)


MAJOR_SET = {norm(n) for n in MAJOR_PLAYERS}
_ROSTERS = {}


def roster_names(team_id):
    if team_id not in _ROSTERS:
        athletes = get(f"{BASE}/teams/{team_id}/roster").get("athletes", [])
        flat = []
        for a in athletes:  # NBA is a flat list; some sports group by position
            flat += a["items"] if "items" in a else [a]
        _ROSTERS[team_id] = {norm(a.get("displayName") or a.get("fullName")) for a in flat}
    return _ROSTERS[team_id]


def injury_share(competitors, played):
    """Share of major players (on either roster) who did not play. Returns (share, missing, total)."""
    if not any(played.values()):
        return 0.0, 0, 0  # no box score data: don't penalize on missing info
    missing = total = 0
    for c in competitors:
        abbr = c["team"]["abbreviation"]
        try:
            quals = roster_names(c["team"]["id"]) & MAJOR_SET
        except Exception as e:
            print(f"roster fetch failed for {abbr}: {e!r}", file=sys.stderr)
            continue
        total += len(quals)
        missing += len(quals - played.get(abbr, set()))
    return (missing / total if total else 0.0), missing, total


def score_game(ev, summary=None):
    comp = ev["competitions"][0]["competitors"]
    home = next(c for c in comp if c["homeAway"] == "home")
    away = next(c for c in comp if c["homeAway"] == "away")
    home_won = num(home.get("score")) > num(away.get("score"))
    summary = summary or get(f"{BASE}/summary?event={ev['id']}")
    codes = {home["team"]["abbreviation"], away["team"]["abbreviation"]} & set(FAV_TEAMS)
    box = analyze_box(summary, codes)
    pbp = analyze_pbp(summary.get("plays", []), home_won)
    if not pbp:
        return None
    recs = [next((r["summary"] for r in c.get("records", []) if r.get("type") == "total"), "0-0")
            for c in (home, away)]
    clutch = 0.6 * pbp["clutch"] + 0.4 * (1 - clamp(pbp["margin"] / 15))
    parts = {"clutch": clutch, "comeback": pbp["comeback"], "lead_changes": pbp["lead_changes"],
             "star": box["star"], "favorites": box["favorites"], "team_quality": team_quality(recs)}
    parts["highlights"], raw_highlights = analyze_highlights(summary.get("plays", []))  # info only, not in the score
    total = sum(WEIGHTS[k] * parts[k] for k in WEIGHTS)
    share, missing, qualifying = injury_share(comp, box["played"])
    parts["major_injuries"] = share
    parts["highlight_points"] = raw_highlights
    parts["key_out"], parts["key_total"] = missing, qualifying
    total = max(0.0, total - INJURY_PENALTY * share)
    tags = []
    if pbp["periods"] > 4: tags.append("Overtime")
    if parts["clutch"] >= 0.55: tags.append("Clutch finish")
    if parts["comeback"] >= 0.5: tags.append("Big comeback")
    if parts["lead_changes"] >= 0.6: tags.append("Back and forth")
    if parts["team_quality"] >= 0.7: tags.append("Contenders")
    if parts["star"] >= 0.6: tags.append("Monster individual night")
    if missing: tags.append(f"{missing} key player{'s' if missing > 1 else ''} out")
    for n in dict.fromkeys(box["fav_names"]): tags.append(f"{n} played")
    when = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone(ET)
    return {"id": str(ev["id"]), "iso": when.date().isoformat(), "score": round(total), "tags": tags, "parts": parts,
            "away": away["team"]["displayName"], "home": home["team"]["displayName"],
            "date": when.strftime("%a, %b %-d")}


def event_from_summary(summary, gid):
    """Minimal scoreboard-style event rebuilt from a game summary (for rating games not scored yet)."""
    hdr = summary["header"]["competitions"][0]
    comps = []
    for c in hdr["competitors"]:
        recs = c.get("records") or [{"type": "total", "summary": r.get("summary") or r.get("displayValue")}
                                    for r in c.get("record", []) if r.get("type") == "total"]
        comps.append({"homeAway": c["homeAway"], "score": c.get("score"), "team": c["team"], "records": recs})
    return {"id": str(gid), "date": hdr["date"], "competitions": [{"competitors": comps}]}


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def save_json(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")


def record_games(results):
    """Keep every scored game's full breakdown (not just the top 5) so ratings can be compared later."""
    games = load_json(DATA / "games.json", {})
    for r in results:
        games[r["id"]] = {k: r[k] for k in ("id", "iso", "date", "away", "home", "score", "tags", "parts")}
    save_json(DATA / "games.json", games)
    return games


def ensure_game(gid, games):
    if gid not in games:
        summary = get(f"{BASE}/summary?event={gid}")
        r = score_game(event_from_summary(summary, gid), summary)
        if not r:
            raise SystemExit(f"Could not score game {gid} (no play-by-play).")
        games[gid] = {k: r[k] for k in ("id", "iso", "date", "away", "home", "score", "tags", "parts")}
    return games[gid]


RATE_RE = re.compile(r"^RATE (\d{6,12}) (10|\d(?:\.5)?)$")


def rate_links(gid, label="Watched it? Rate it"):
    chips = "".join(
        f'<a href="https://github.com/{REPO}/issues/new?labels=rating&title=RATE+{gid}+{n}'
        f'&body=Press+%22Submit+new+issue%22+to+save+this+rating." target="_blank" rel="noopener">{n}</a>'
        for n in range(1, 11))
    return f'<details class="rate"><summary>{label}</summary><div class="chips">{chips}</div></details>'


def apply_rating(title):
    m = RATE_RE.match((title or "").strip())
    if not m:
        raise SystemExit(f"Not a valid rating title: {title!r} (expected 'RATE <gameId> <0-10>')")
    gid, rating = m.group(1), float(m.group(2))
    if not 0 <= rating <= 10:
        raise SystemExit("Rating must be 0-10")
    games = load_json(DATA / "games.json", {})
    ensure_game(gid, games)
    save_json(DATA / "games.json", games)
    ratings = load_json(DATA / "ratings.json", {})
    ratings[gid] = {"rating": rating, "rated_at": datetime.now(ET).isoformat(timespec="seconds")}
    save_json(DATA / "ratings.json", ratings)
    print(f"Saved rating {rating} for {games[gid]['away']} at {games[gid]['home']}")


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return None if sx == 0 or sy == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def season_start(today):
    """Oct 1 of the current NBA season (rolls over automatically each October)."""
    return today.replace(year=today.year if today.month >= 10 else today.year - 1, month=10, day=1)


def finished_games(days_back):
    today = datetime.now(ET).date()
    out = {}
    for i in range(1, days_back + 1):
        day = (today - timedelta(days=i)).strftime("%Y%m%d")
        for ev in get(f"{BASE}/scoreboard?dates={day}&limit=100").get("events", []):
            if ev["status"]["type"].get("completed") and (ev.get("season") or {}).get("type") != 1:  # skip preseason
                out[ev["id"]] = ev
    return list(out.values())


CSS = """
:root{--bg:#0e1a2b;--panel:#16263c;--ink:#e9eef5;--mute:#8fa3bd;--accent:#ffb703;--line:#25395a}
@media(prefers-color-scheme:light){:root{--bg:#eef2f7;--panel:#fff;--ink:#0e1a2b;--mute:#566b87;--accent:#c47a00;--line:#d3dbe6}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Barlow,system-ui,sans-serif}
main{max-width:680px;margin:0 auto;padding:48px 20px 64px}
h1{font:700 44px/1 'Barlow Condensed',sans-serif;margin:0 0 6px}
.sub{color:var(--mute);margin:0 0 20px}
nav{display:flex;gap:18px;margin:0 0 28px;font-size:15px}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
article{display:grid;grid-template-columns:44px 1fr auto;gap:16px;align-items:center;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:18px 20px;margin-bottom:12px}
.rank{font:700 34px 'Barlow Condensed',sans-serif;color:var(--mute)}
article:first-of-type .rank{color:var(--accent)}
h2{font:700 28px/1.1 'Barlow Condensed',sans-serif;margin:0}h2 span{color:var(--mute);font-weight:600}
.date{margin:2px 0 8px;color:var(--mute);font-size:14px}
ul{display:flex;flex-wrap:wrap;gap:6px;list-style:none;margin:0;padding:0}
li{font-size:13px;border:1px solid var(--line);border-radius:99px;padding:1px 10px}
.score{text-align:center}.score b{display:block;font:700 40px/1 'Barlow Condensed',sans-serif;color:var(--accent)}
.score small{color:var(--mute);font-size:12px}
.empty{color:var(--mute)}
.past{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px 20px;margin-bottom:12px}
.tag{display:inline-block;font:600 12px Barlow,sans-serif;letter-spacing:.06em;text-transform:uppercase;color:var(--bg);background:var(--accent);border-radius:4px;padding:1px 7px;margin-left:8px;vertical-align:middle}
.rate{margin-top:10px;font-size:14px}.rate summary{cursor:pointer;color:var(--accent)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.chips a{display:inline-block;min-width:34px;text-align:center;border:1px solid var(--line);border-radius:6px;padding:3px 0}
.stats{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 20px;margin-bottom:16px;font-size:15px}
.stats b{color:var(--accent)}
.mine b{display:block;font:700 40px/1 'Barlow Condensed',sans-serif}.mine small{color:var(--mute);font-size:12px}
table.brk{border-collapse:collapse;font-size:13px;margin-top:6px;width:100%}
.brk th,.brk td{text-align:right;padding:2px 8px;border-bottom:1px solid var(--line)}.brk th:first-child,.brk td:first-child{text-align:left}
.brk .info td{color:var(--mute);font-style:italic}
.past h3{font:700 24px/1.1 'Barlow Condensed',sans-serif;margin:0}.past p{margin:4px 0 8px;color:var(--mute);font-size:14px}
.past ol{margin:0 0 10px;padding-left:20px;font-size:15px}
@media(max-width:480px){article{grid-template-columns:32px 1fr;}.score{grid-column:2;text-align:left}.score b{display:inline;font-size:28px}}
"""


def page(title, heading, sub, nav, body):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<link href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@600;700&family=Barlow:wght@400;500&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body><main>
<h1>{html.escape(heading)}</h1>
<p class="sub">{sub}</p>
<nav>{nav}</nav>
{body}
</main></body></html>"""


def render(items, window, run_date, nav, heading="Worth watching", days=None):
    cards = []
    for i, it in enumerate(items, 1):
        tags = "".join(f"<li>{html.escape(t)}</li>" for t in it["tags"]) if SHOW_REASONS else ""
        cards.append(f"""<article><div class="rank">{i}</div><div class="body">
<h2>{html.escape(it['away'])} <span>at</span> {html.escape(it['home'])}</h2>
<p class="date">{html.escape(it['date'])}</p><ul>{tags}</ul>{rate_links(it['id']) if it.get('id') else ''}</div>
<div class="score" aria-label="Watch score {it['score']} out of 100"><b>{it['score']}</b><small>watch score</small></div></article>""")
    body = "\n".join(cards) or "<p class='empty'>No finished games in this window yet.</p>"
    span = f"the last {days} days ({html.escape(window)})" if days else html.escape(window)
    sub = f"Top {len(items)} games from {span}. No scores, no winners. Updated {run_date.strftime('%b %-d, %Y')}."
    return page("Worth Watching", heading, sub, nav, body)


def render_past(entries):
    blocks = []
    for e in entries:  # newest first
        games = "".join(f"<li>{html.escape(g['away'])} at {html.escape(g['home'])}</li>" for g in e["items"])
        badge = '<span class="tag">Monthly</span>' if e.get("kind") == "monthly" else ""
        blocks.append(f"""<div class="past"><h3><a href="archive/{e.get('file', e['run_date'])}.html">{html.escape(e['label'])}</a>{badge}</h3>
<p>Games from {html.escape(e['window'])}</p><ol>{games}</ol></div>""")
    body = "\n".join(blocks) or "<p class='empty'>Nothing archived yet. The first one appears after the next run.</p>"
    return page("Past precaps", "Past precaps", "Every earlier edition, newest first. Still spoiler-free.",
                '<a href="index.html">&larr; Latest</a><a href="watched.html">Watched</a>', body)


def save_archive(top, window, today, kind="precap"):
    """Write this edition to docs/archive/ and rebuild docs/past.html from every saved edition."""
    arch = Path("docs/archive")
    arch.mkdir(parents=True, exist_ok=True)
    day = today.strftime("%Y-%m-%d")
    monthly = kind == "monthly"
    stem = f"monthly-{day}" if monthly else day
    nav = '<a href="../index.html">&larr; Latest</a><a href="../past.html">All past precaps</a><a href="../watched.html">Watched</a>'
    heading = f"Monthly digest, {today.strftime('%b %-d')}" if monthly else f"Precap, {today.strftime('%b %-d')}"
    (arch / f"{stem}.html").write_text(
        render(top, window, today, nav, heading=heading, days=MONTHLY_DAYS if monthly else None), encoding="utf-8")
    label = today.strftime("%A, %b %-d, %Y")
    meta = {"run_date": day, "file": stem, "kind": kind, "label": ("Monthly digest: " if monthly else "") + label,
            "window": window,
            "items": [{k: g[k] for k in ("id", "away", "home", "date", "score", "tags")} for g in top]}
    (arch / f"{stem}.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    entries = [json.loads(p.read_text(encoding="utf-8")) for p in arch.glob("*.json")]
    entries.sort(key=lambda e: (e["run_date"], e.get("kind") == "monthly"), reverse=True)
    Path("docs/past.html").write_text(render_past(entries), encoding="utf-8")


def backfill_season():
    """Score every finished game since the season started that isn't saved yet (skips known games)."""
    today = datetime.now(ET).date()
    games = finished_games((today - season_start(today)).days)
    known = load_json(DATA / "games.json", {})
    todo = [ev for ev in games if str(ev["id"]) not in known]
    print(f"{len(games)} games this season, {len(todo)} not scored yet")
    batch, done = [], 0
    for ev in todo:
        try:
            r = score_game(ev)
        except Exception as e:
            print(f"skip {ev.get('id')}: {e!r}", file=sys.stderr)
            continue
        if r:
            batch.append(r)
        if len(batch) >= 40:  # save as we go so a timeout doesn't lose everything
            record_games(batch); done += len(batch); batch = []
    if batch:
        record_games(batch); done += len(batch)
    print(f"scored and saved {done} games")


def build_watched():
    games = load_json(DATA / "games.json", {})
    ratings = load_json(DATA / "ratings.json", {})
    rows = []
    for gid, rt in ratings.items():
        try:
            g = ensure_game(gid, games)
        except Exception as e:
            print(f"skip rated game {gid}: {e!r}", file=sys.stderr)
            continue
        rows.append((g, rt["rating"]))
    save_json(DATA / "games.json", games)
    rows.sort(key=lambda r: r[0]["iso"], reverse=True)

    stats = "No ratings yet. Open a precap, tap &ldquo;Watched it? Rate it&rdquo; on a game, then submit the issue."
    if rows:
        rs, ss = [r for _, r in rows], [g["score"] for g, _ in rows]
        corr = pearson(rs, ss)
        gaps = sorted(rows, key=lambda r: abs(r[1] * 10 - r[0]["score"]), reverse=True)[:2]
        stats = (f"<b>{len(rows)}</b> games rated, average <b>{sum(rs) / len(rs):.1f}</b>/10. "
                 + (f"Correlation between your rating and the watch score: <b>{corr:+.2f}</b> (1 = they agree perfectly). "
                    if corr is not None else "Rate at least 3 games to see how well the scores agree. ")
                 + "Biggest disagreements: " + "; ".join(
                     f"{html.escape(g['away'])} at {html.escape(g['home'])} (you {r:g}/10, score {g['score']})"
                     for g, r in gaps) + ".")
    labels = {"clutch": "Clutch finish", "comeback": "Comeback", "lead_changes": "Lead changes", "star": "Star performance",
              "favorites": "Your favorites", "team_quality": "Team quality"}
    cards = []
    for g, rating in rows:
        p = g["parts"]
        trs = "".join(f"<tr><td>{labels[k]}</td><td>{WEIGHTS[k]}</td><td>{p[k]:.2f}</td><td>{WEIGHTS[k] * p[k]:+.1f}</td></tr>"
                      for k in WEIGHTS)
        pen = INJURY_PENALTY * p.get("major_injuries", 0)
        trs += (f"<tr><td>Major injuries ({p.get('key_out', 0)} of {p.get('key_total', 0)} out)</td><td>&minus;{INJURY_PENALTY}</td>"
                f"<td>{p.get('major_injuries', 0):.2f}</td><td>{-pen:+.1f}</td></tr>")
        trs += (f"<tr class='info'><td>Highlights (not in score)</td><td>&ndash;</td><td>{p.get('highlights', 0):.2f}</td>"
                f"<td>{p.get('highlight_points', 0):g} pts</td></tr>")
        cards.append(f"""<article><div class="mine score"><b>{rating:g}</b><small>your rating</small></div><div class="body">
<h2>{html.escape(g['away'])} <span>at</span> {html.escape(g['home'])}</h2><p class="date">{html.escape(g['date'])}</p>
<details><summary>Score breakdown</summary><table class="brk"><tr><th>Factor</th><th>Weight</th><th>Raw</th><th>Points</th></tr>{trs}</table></details>
{rate_links(g['id'], 'Change rating')}</div>
<div class="score" aria-label="Watch score {g['score']}"><b>{g['score']}</b><small>watch score</small></div></article>""")
    rated = set(ratings)
    start = season_start(datetime.now(ET).date()).isoformat()
    recent = sorted((g for g in games.values() if g["id"] not in rated and g["iso"] >= start),
                    key=lambda g: g["score"], reverse=True)[:RATE_LIST_SIZE]
    more = "".join(f"<p><b>{g['score']}</b> &middot; {html.escape(g['date'])}: {html.escape(g['away'])} at "
                   f"{html.escape(g['home'])}{rate_links(g['id'], 'Rate')}</p>" for g in recent)
    extra = (f"<details class='rate'><summary>Rate another game I watched (top {len(recent)} unrated games this season, "
             f"by watch score)</summary>{more}</details>" if recent else "")
    body = f"<div class='stats'>{stats}</div>" + "\n".join(cards) + extra
    nav = '<a href="index.html">&larr; Latest</a><a href="past.html">Past precaps</a>'
    Path("docs/watched.html").write_text(
        page("Watched games", "Watched", "Games you rated, next to the score the precap gave them.", nav, body),
        encoding="utf-8")
    print(f"watched page: {len(rows)} rated games")


def main(monthly=False):
    days = MONTHLY_DAYS if monthly else DAYS_BACK
    top_n = MONTHLY_TOP_N if monthly else TOP_N
    games = finished_games(days)
    results = []
    for ev in games:
        try:
            r = score_game(ev)
        except Exception as e:
            print(f"skip {ev.get('id')}: {e!r}", file=sys.stderr)
            continue
        if r:
            results.append(r)
    if games and not results:
        sys.exit("Found games but could not score any; leaving the existing page untouched.")
    record_games(results)
    results.sort(key=lambda r: r["score"], reverse=True)
    top = results[:top_n]
    today = datetime.now(ET).date()
    window = f"{(today - timedelta(days=days)).strftime('%b %-d')} to {(today - timedelta(days=1)).strftime('%b %-d')}"
    os.makedirs("docs", exist_ok=True)
    if monthly:  # digest goes to the archive only; the main page stays as the latest 2-day precap
        save_archive(top, window, today, kind="monthly")
    else:
        Path("docs/index.html").write_text(
            render(top, window, today, '<a href="past.html">Past precaps &rarr;</a><a href="watched.html">Watched</a>'), encoding="utf-8")
        save_archive(top, window, today)
        json.dump(results, open("docs/debug.json", "w"), indent=1)  # for tuning; contains spoilers
    print(f"{len(games)} games found, {len(results)} scored, wrote top {len(top)} ({'monthly' if monthly else 'precap'})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--monthly", action="store_true", help="30-day digest, top 10, saved to the archive only")
    ap.add_argument("--season", action="store_true", help="backfill: score every game since Oct 1 not saved yet")
    ap.add_argument("--watched", action="store_true", help="rebuild the Watched page from data/ratings.json")
    ap.add_argument("--rate-from-title", metavar="TITLE", help="apply 'RATE <gameId> <0-10>' and rebuild Watched")
    args = ap.parse_args()
    if args.rate_from_title is not None:
        apply_rating(args.rate_from_title)
        build_watched()
    elif args.season:
        backfill_season()
        build_watched()
    elif args.watched:
        build_watched()
    else:
        main(monthly=args.monthly)
