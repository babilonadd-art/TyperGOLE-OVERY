#!/usr/bin/env python3
"""Publish individual BTTS FT fixtures and their confirmed settlement to the private mobile feed."""
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

STATE = Path("data/state.json")
TZ = ZoneInfo("Europe/Warsaw")


def build_feed(state, now=None):
    now = now or datetime.now(TZ)
    singles = []
    for pick in state.get("picks", []):
        if not isinstance(pick, dict):
            continue
        if (pick.get("market") != "BTTS_FT"
                or pick.get("delivery_status") != "sent"
                or not pick.get("mobile_solo_publishable")):
            continue

        # FT doubles are stored as two fixture records. The mobile app is SOLO:
        # expose each published fixture separately and use the per-leg result.
        leg_settled = bool(pick.get("btts_double_leg_ready"))
        legacy_settled = bool(pick.get("settled"))
        settled = leg_settled or legacy_settled
        won = (pick.get("btts_double_leg_won") if leg_settled
               else pick.get("won") if legacy_settled else None)
        score = (pick.get("btts_double_leg_score") if leg_settled
                 else pick.get("settled_score") if legacy_settled else None)
        kickoff = str(pick.get("kickoff_time") or pick.get("kickoff") or "")
        date = str(pick.get("date") or pick.get("match_date") or kickoff[:10])[:10]
        analysis = pick.get("analysis") or {}
        singles.append({
            "number": pick.get("pick_number") or 0,
            "date": date,
            "home": pick.get("home", ""),
            "away": pick.get("away", ""),
            "league": pick.get("league", ""),
            "kickoff_time": kickoff,
            "odds": pick.get("odds"),
            "odds_source": pick.get("odds_source", ""),
            "bet_url": pick.get("bet_url", ""),
            "settled": settled,
            "won": won,
            "score": score,
            "settlement_outcome": pick.get("settlement_outcome"),
            "settled_at": pick.get("settled_at") or pick.get("btts_double_leg_ready_at"),
            "analysis": {
                "score": analysis.get("score"),
                "method": analysis.get("method"),
                "metrics": analysis.get("metrics", {}),
                "samples": analysis.get("samples", {}),
            },
        })

    singles.sort(key=lambda p: (p["date"], str(p["kickoff_time"]), int(p["number"] or 0)), reverse=True)
    return {
        "schema_version": 2,
        "updated_at": now.isoformat(timespec="seconds"),
        "today": now.date().isoformat(),
        "singles": singles,
        "summary": {
            "total": len(singles),
            "settled": sum(p["settled"] for p in singles),
            "won": sum(p["settled"] and p["won"] is True for p in singles),
            "lost": sum(p["settled"] and p["won"] is False for p in singles),
            "pending": sum(not p["settled"] for p in singles),
        },
    }


def publish(payload):
    base = os.getenv("CLOUDFLARE_API_URL", "").strip().rstrip("/")
    token = os.getenv("CLOUDFLARE_FEED_PUBLISH_TOKEN", "").strip()
    if not base or not token:
        print("Mobile feed: Cloudflare nie skonfigurowany; pomijam publikację.")
        return False
    data = json.dumps({"payload": payload}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(
        base + "/internal/publish",
        data=data,
        headers={
            "content-type": "application/json",
            "authorization": "Bearer " + token,
        },
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError("Cloudflare nie potwierdził publikacji feedu.")
    print("Mobile feed: opublikowano %d typów SOLO (%s bajtów)." % (len(payload["singles"]), result.get("bytes")))
    return True


def main():
    if not STATE.exists():
        raise SystemExit("Brak data/state.json — nie publikuję pustego feedu.")
    state = json.loads(STATE.read_text(encoding="utf-8"))
    publish(build_feed(state))


if __name__ == "__main__":
    main()
