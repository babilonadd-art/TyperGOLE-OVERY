"""Build and read the BTTS team's persistent, zero-cost SQLite match history."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
import sys

# When executed as `python scripts/btts_history_db.py`, Python puts only
# the scripts directory on sys.path. Add the repository root for `import bot`.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bot

DB_PATH = Path("data/btts_history.sqlite3")


def _int_value(row, *keys):
    for key in keys:
        value = row.get(key)
        try:
            if value not in (None, ""):
                return int(float(value))
        except (TypeError, ValueError):
            continue
    return None


def _normalise(row, source):
    if not isinstance(row, dict):
        return None
    home = str(row.get("home") or row.get("home_team") or "").strip()
    away = str(row.get("away") or row.get("away_team") or "").strip()
    date = str(row.get("date") or row.get("match_date") or row.get("kickoff") or "")[:10]
    home_goals = _int_value(row, "ft_home", "home_score", "score_home", "home_goals", "goals_home")
    away_goals = _int_value(row, "ft_away", "away_score", "score_away", "away_goals", "goals_away")
    if not home or not away or len(date) != 10 or home_goals is None or away_goals is None:
        return None
    league = str(row.get("_league") or row.get("league") or row.get("competition") or "").strip()
    folder = str(row.get("_folder") or row.get("league_id") or "").strip()
    identity = "|".join((date, league.casefold(), home.casefold(), away.casefold()))
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return (key, date, league, folder, home, away, home_goals, away_goals, source)


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS matches (
            match_key TEXT PRIMARY KEY,
            match_date TEXT NOT NULL,
            league TEXT NOT NULL DEFAULT '',
            league_id TEXT NOT NULL DEFAULT '',
            home TEXT NOT NULL,
            away TEXT NOT NULL,
            ft_home INTEGER NOT NULL,
            ft_away INTEGER NOT NULL,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_matches_home_date ON matches(home, match_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_matches_away_date ON matches(away, match_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_matches_league_date ON matches(league, match_date)")
    return conn


def load_rows():
    if not DB_PATH.exists():
        return []
    with connect() as conn:
        rows = conn.execute("""
            SELECT match_date, league, league_id, home, away, ft_home, ft_away, source
            FROM matches ORDER BY match_date
        """).fetchall()
    return [{
        "date": r[0], "_league": r[1], "_folder": r[2], "home": r[3], "away": r[4],
        "ft_home": r[5], "ft_away": r[6], "_source": "SQLite/" + r[7],
    } for r in rows]


def refresh():
    sources = []
    failures = []
    loaders = (
        ("Open Matchday", lambda: bot.open_matchday_data(force_refresh=True).get("results", [])),
        ("OpenFootball JSON", bot.openfootball_btts_results),
        ("OpenFootball text", lambda: bot.openfootball_text_results(bot.openfootball_season_key())),
        ("Asia local JSON", bot.load_asia_results_database),
    )
    for source, loader in loaders:
        try:
            rows = loader()
            if isinstance(rows, list):
                sources.extend((row, source) for row in rows)
                print(f"SQLite BTTS: {source}: {len(rows)} rekordów wejściowych", flush=True)
        except Exception as exc:
            failures.append(f"{source}: {type(exc).__name__}: {exc}")
            print(f"SQLite BTTS: źródło {source} niedostępne: {type(exc).__name__}: {exc}", flush=True)

    normalised = []
    for row, source in sources:
        item = _normalise(row, source)
        if item:
            normalised.append(item)
    if not normalised:
        raise RuntimeError("Nie pobrano żadnych prawidłowych zakończonych meczów; baza nie zostanie wyczyszczona.")

    now = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        conn.executemany("""
            INSERT INTO matches
              (match_key, match_date, league, league_id, home, away, ft_home, ft_away, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(match_key) DO UPDATE SET
              league=CASE WHEN excluded.league<>'' THEN excluded.league ELSE matches.league END,
              league_id=CASE WHEN excluded.league_id<>'' THEN excluded.league_id ELSE matches.league_id END,
              ft_home=excluded.ft_home, ft_away=excluded.ft_away,
              source=excluded.source, updated_at=excluded.updated_at
        """, [(*item, now) for item in normalised])
        count = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        latest = conn.execute("SELECT MAX(match_date) FROM matches").fetchone()[0]
    print(f"SQLite BTTS: zapisano/odświeżono {len(normalised)} rekordów; razem {count}; najnowsza data {latest}.", flush=True)
    if failures:
        print("SQLite BTTS: część źródeł niedostępna, zachowano poprzednią bazę: " + " | ".join(failures), flush=True)
    return count


def install():
    """Make persistent history available without rebuilding the 28k-row merge per fixture."""
    original = bot.open_matchday_data
    cached_data = None

    def with_sqlite_history(force_refresh=False):
        nonlocal cached_data
        if cached_data is not None and not force_refresh:
            return cached_data
        try:
            data = original(force_refresh=force_refresh)
        except Exception as exc:
            print(f"Open Matchday offline; używam lokalnej bazy SQLite: {type(exc).__name__}: {exc}", flush=True)
            data = {"fixtures": [], "results": []}
        local_rows = load_rows()
        if local_rows:
            data = dict(data)
            data["results"] = bot.merge_openfootball_history(data.get("results", []), local_rows)
            print(f"BTTS: dołączono {len(local_rows)} wyników z trwałej bazy SQLite.", flush=True)
        cached_data = data
        return cached_data

    bot.open_matchday_data = with_sqlite_history

if __name__ == "__main__":
    refresh()
