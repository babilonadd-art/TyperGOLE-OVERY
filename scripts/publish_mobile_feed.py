#!/usr/bin/env python3
"""Publish a minimal, privacy-safe BTTS feed for the companion mobile app."""
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

STATE = Path("data/state.json")
OUT = Path("mobile_app/public/btts.json")
TZ = ZoneInfo("Europe/Warsaw")


def main():
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    picks = state.get("picks", [])
    today = datetime.now(TZ).date().isoformat()
    sent = [
        p for p in picks
        if p.get("market") == "BTTS_FT"
        and p.get("delivery_status", "sent") == "sent"
        and p.get("telegram_double_number") is not None
    ]
    groups = {}
    for p in sent:
        day = p.get("date") or ""
        key = (day, str(p.get("telegram_double_number")))
        groups.setdefault(key, []).append(p)

    doubles = []
    for (day, number), legs in groups.items():
        legs.sort(key=lambda p: p.get("kickoff_time", ""))
        odds = [float(p["odds"]) for p in legs if p.get("odds") is not None]
        if len(legs) < 2:
            continue
        doubles.append({
            "date": day,
            "number": int(number) if number.isdigit() else number,
            "status": "settled" if all(p.get("settled") for p in legs) else "pending",
            "combined_odds": round(__import__("math").prod(odds), 2) if len(odds) == len(legs) else None,
            "legs": [{
                "home": p.get("home", ""),
                "away": p.get("away", ""),
                "league": p.get("league", ""),
                "kickoff": p.get("kickoff_time", ""),
                "odds": p.get("odds"),
                "odds_source": p.get("odds_source", ""),
                "bet_url": p.get("bet_url", ""),
                "settled": bool(p.get("settled")),
                "won": p.get("btts_double_leg_won"),
                "score": p.get("btts_double_leg_score"),
                "analysis": {
                    "score": (p.get("analysis") or {}).get("score"),
                    "method": (p.get("analysis") or {}).get("method"),
                    "metrics": (p.get("analysis") or {}).get("metrics", {}),
                    "samples": (p.get("analysis") or {}).get("samples", {}),
                },
            } for p in legs],
        })
    doubles.sort(key=lambda d: (d["date"], d["number"]), reverse=True)
    payload = {
        "schema_version": 1,
        "updated_at": datetime.now(TZ).isoformat(),
        "today": today,
        "doubles": doubles,
        "summary": {
            "total": len(doubles),
            "settled": sum(d["status"] == "settled" for d in doubles),
            "pending": sum(d["status"] == "pending" for d in doubles),
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"BTTS mobile feed: {len(doubles)} doubles; today={today}")


if __name__ == "__main__":
    main()
