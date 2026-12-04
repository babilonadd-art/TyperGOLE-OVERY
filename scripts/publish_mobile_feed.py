#!/usr/bin/env python3
"""Prepare a minimal BTTS feed for the authenticated Cloudflare mobile API."""
import json
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

STATE = Path("data/state.json")
OUT = Path("data/mobile_feed_row.json")
TZ = ZoneInfo("Europe/Warsaw")


def main():
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    today = datetime.now(TZ).date().isoformat()
    groups = {}
    for pick in state.get("picks", []):
        if (pick.get("market") != "BTTS_FT"
                or pick.get("delivery_status", "sent") != "sent"
                or pick.get("telegram_double_number") is None):
            continue
        key = (pick.get("date") or "", str(pick.get("telegram_double_number")))
        groups.setdefault(key, []).append(pick)

    doubles = []
    for (day, number), legs in groups.items():
        legs.sort(key=lambda p: p.get("kickoff_time", ""))
        if len(legs) < 2:
            continue
        odds = [float(p["odds"]) for p in legs if p.get("odds") is not None]
        doubles.append({
            "date": day,
            "number": int(number) if number.isdigit() else number,
            "status": "settled" if all(p.get("settled") for p in legs) else "pending",
            "combined_odds": round(math.prod(odds), 2) if len(odds) == len(legs) else None,
            "legs": [{
                "home": p.get("home", ""), "away": p.get("away", ""),
                "league": p.get("league", ""), "kickoff": p.get("kickoff_time", ""),
                "odds": p.get("odds"), "odds_source": p.get("odds_source", ""),
                "bet_url": p.get("bet_url", ""), "settled": bool(p.get("settled")),
                "won": p.get("btts_double_leg_won"), "score": p.get("btts_double_leg_score"),
                "analysis": {
                    "score": (p.get("analysis") or {}).get("score"),
                    "method": (p.get("analysis") or {}).get("method"),
                    "metrics": (p.get("analysis") or {}).get("metrics", {}),
                    "samples": (p.get("analysis") or {}).get("samples", {}),
                },
            } for p in legs],
        })
    doubles.sort(key=lambda d: (d["date"], str(d["number"])), reverse=True)
    payload = {
        "schema_version": 1, "updated_at": datetime.now(TZ).isoformat(),
        "today": today, "doubles": doubles,
        "summary": {
            "total": len(doubles),
            "settled": sum(d["status"] == "settled" for d in doubles),
            "pending": sum(d["status"] == "pending" for d in doubles),
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # Row wrapper for the protected Cloudflare Worker publishing endpoint; never commit this private feed.
    row = {"id": 1, "payload": payload}
    OUT.write_text(json.dumps(row, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Private BTTS mobile feed prepared: {len(doubles)} doubles; today={today}")


if __name__ == "__main__":
    main()
