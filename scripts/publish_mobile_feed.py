#!/usr/bin/env python3
"""Publish a compact, read-only BTTS doubles feed to the authenticated Cloudflare API."""
import json
import math
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

STATE = Path("data/state.json")
TZ = ZoneInfo("Europe/Warsaw")


def build_feed(state, now=None):
    now = now or datetime.now(TZ)
    groups = defaultdict(list)
    for pick in state.get("picks", []):
        if not isinstance(pick, dict):
            continue
        if (pick.get("market") != "BTTS_FT"
                or pick.get("delivery_status") != "sent"
                or not pick.get("telegram_double_message_id")):
            continue
        groups[str(pick["telegram_double_message_id"])].append(pick)

    doubles = []
    for legs in groups.values():
        # A coupon is exactly two fixtures; never publish partial or merged coupons.
        if len(legs) != 2:
            continue
        legs.sort(key=lambda p: (str(p.get("kickoff_time") or ""), int(p.get("pick_number") or 0)))
        odds = [float(p["odds"]) for p in legs if p.get("odds") is not None]
        settled = all(bool(p.get("settled")) for p in legs)
        mobile_legs = []
        for p in legs:
            analysis = p.get("analysis") or {}
            mobile_legs.append({
                "home": p.get("home", ""),
                "away": p.get("away", ""),
                "league": p.get("league", ""),
                "kickoff": p.get("kickoff_time", ""),
                "odds": p.get("odds"),
                "odds_source": p.get("odds_source", ""),
                "bet_url": p.get("bet_url", ""),
                "settled": bool(p.get("btts_double_leg_ready")),
                "won": p.get("btts_double_leg_won"),
                "score": p.get("btts_double_leg_score") or p.get("settled_score"),
                "analysis": {
                    "score": analysis.get("score"),
                    "method": analysis.get("method"),
                    "metrics": analysis.get("metrics", {}),
                    "samples": analysis.get("samples", {}),
                },
            })
        doubles.append({
            "date": legs[0].get("date", ""),
            "number": legs[0].get("telegram_double_number") or 0,
            "status": "settled" if settled else "pending",
            "won": all(bool(p.get("won")) for p in mobile_legs) if settled else None,
            "combined_odds": round(math.prod(odds), 2) if len(odds) == 2 else None,
            "legs": mobile_legs,
        })

    doubles.sort(key=lambda d: (d["date"], int(d["number"] or 0)), reverse=True)
    return {
        "schema_version": 1,
        "updated_at": now.isoformat(timespec="seconds"),
        "today": now.date().isoformat(),
        "doubles": doubles,
        "summary": {
            "total": len(doubles),
            "settled": sum(d["status"] == "settled" for d in doubles),
            "pending": sum(d["status"] == "pending" for d in doubles),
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
    print("Mobile feed: opublikowano %d dubli (%s bajtów)." % (len(payload["doubles"]), result.get("bytes")))
    return True


def main():
    if not STATE.exists():
        raise SystemExit("Brak data/state.json — nie publikuję pustego feedu.")
    state = json.loads(STATE.read_text(encoding="utf-8"))
    publish(build_feed(state))


if __name__ == "__main__":
    main()
