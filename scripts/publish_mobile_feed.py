#!/usr/bin/env python3
"""Build and publish the authenticated BTTS solo feed for the Android app."""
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
        if pick.get("market") != "BTTS_FT":
            continue
        # New records are grouped by an app-owned key assigned before Telegram.
        # Legacy records keep their historical Telegram message grouping.
        mobile_key = pick.get("mobile_double_key")
        if mobile_key and pick.get("mobile_publishable"):
            groups["mobile:" + str(mobile_key)].append(pick)
        elif pick.get("delivery_status", "sent") == "sent":
            message_id = pick.get("telegram_double_message_id")
            if message_id:
                groups["telegram:" + str(message_id)].append(pick)

    doubles = []
    for message_id, legs in groups.items():
        # A published coupon must contain exactly two real fixtures.
        if len(legs) != 2:
            continue
        legs.sort(key=lambda p: str(p.get("kickoff_time") or ""))
        odds = [float(p["odds"]) for p in legs if p.get("odds") is not None]
        is_settled = all(bool(p.get("btts_double_leg_ready")) for p in legs)
        mobile_legs = []
        for p in legs:
            analysis = p.get("analysis") or {}
            leg_settled = bool(p.get("btts_double_leg_ready") or p.get("settled"))
            leg_won = p.get("btts_double_leg_won")
            if leg_won is None and p.get("settled"):
                leg_won = p.get("won")
            leg_score = p.get("btts_double_leg_score") or p.get("settled_score")
            leg_date = p.get("date") or legs[0].get("date", "")
            leg_kickoff = p.get("kickoff_time", "")
            mobile_legs.append({
                "home": p.get("home", ""),
                "away": p.get("away", ""),
                "league": p.get("league", ""),
                "date": leg_date,
                "match_date": leg_date,
                "kickoff": leg_kickoff,
                "kickoff_time": leg_kickoff,
                "odds": p.get("odds"),
                "odds_source": p.get("odds_source", ""),
                "bet_url": p.get("bet_url", ""),
                "settled": leg_settled,
                "won": leg_won,
                "result_status": ("won" if leg_won is True else "lost" if leg_won is False else "pending") if leg_settled else "pending",
                "result_label": ("WYGRANY" if leg_won is True else "PRZEGRANY" if leg_won is False else "OCZEKUJE") if leg_settled else "OCZEKUJE",
                "score": leg_score,
                "settled_at": p.get("btts_double_leg_ready_at") or p.get("settled_at") or "",
                "analysis": {
                    "score": analysis.get("score"),
                    "method": analysis.get("method"),
                    "metrics": analysis.get("metrics", {}),
                    "samples": analysis.get("samples", {}),
                },
            })
        doubles.append({
            "date": legs[0].get("date", ""),
            "match_date": legs[0].get("date", ""),
            "number": legs[0].get("mobile_double_number") or legs[0].get("telegram_double_number") or 0,
            "status": "settled" if is_settled else "pending",
            "result_status": ("won" if all(bool(p.get("btts_double_leg_won")) for p in legs) else "lost") if is_settled else "pending",
            "result_label": ("WYGRANY DUBEL" if all(bool(p.get("btts_double_leg_won")) for p in legs) else "PRZEGRANY DUBEL") if is_settled else "OCZEKUJE",
            "won": all(bool(p.get("btts_double_leg_won")) for p in legs) if is_settled else None,
            "combined_odds": round(math.prod(odds), 2) if len(odds) == 2 else None,
            "legs": mobile_legs,
        })

    doubles.sort(key=lambda d: (str(d["date"]), int(d["number"] or 0)), reverse=True)
    singles = []
    for p in state.get("picks", []):
        if not isinstance(p, dict) or p.get("market") != "BTTS_FT":
            continue
        if not p.get("mobile_solo_publishable"):
            continue
        analysis = p.get("analysis") or {}
        # App SOLO history accepts both the current individual settlement
        # fields and confirmed per-fixture results saved by the previous BTTS flow.
        leg_settled = bool(p.get("btts_double_leg_ready"))
        settled = bool(p.get("settled") or leg_settled)
        won = (p.get("won") if p.get("settled")
               else p.get("btts_double_leg_won") if leg_settled else None)
        match_date = p.get("date") or ""
        kickoff = p.get("kickoff_time") or ""
        singles.append({
            "id": str(p.get("key") or p.get("id") or ""),
            "number": p.get("pick_number") or 0,
            "home": p.get("home", ""),
            "away": p.get("away", ""),
            "league": p.get("league", ""),
            "date": match_date,
            "match_date": match_date,
            "kickoff": kickoff,
            "kickoff_time": kickoff,
            "market": p.get("market", "BTTS_FT"),
            "odds": p.get("odds"),
            "odds_source": p.get("odds_source", ""),
            "bet_url": p.get("bet_url", ""),
            "settled": settled,
            "won": won,
            "result_status": ("won" if won is True else "lost" if won is False else "pending"),
            "result_label": ("WYGRANY" if won is True else "PRZEGRANY" if won is False else "OCZEKUJE"),
            "score": p.get("settled_score") or p.get("btts_double_leg_score") or p.get("score") or "",
            "settled_at": p.get("settled_at") or p.get("btts_double_leg_ready_at") or "",
            "analysis": {
                "score": analysis.get("score"),
                "method": analysis.get("method"),
                "metrics": analysis.get("metrics", {}),
                "samples": analysis.get("samples", {}),
            },
        })
    singles.sort(key=lambda p: (str(p["date"]), str(p["kickoff_time"]), int(p["number"] or 0)), reverse=True)
    return {
        "schema_version": 1,
        "updated_at": now.isoformat(timespec="seconds"),
        "today": now.date().isoformat(),
        "doubles": doubles,
        "singles": singles,
        "picks": singles,
        "summary": {
            "total": len(singles),
            "settled": sum(p["settled"] for p in singles),
            "won": sum(p["settled"] and p["won"] is True for p in singles),
            "lost": sum(p["settled"] and p["won"] is False for p in singles),
            "pending": sum(not p["settled"] for p in singles),
        },
    }



def publish_via_d1_api(payload):
    """Publish through Cloudflare D1 API first; this avoids Worker-edge 1010 blocks on GitHub runners."""
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not account_id or not api_token:
        return False
    database_id = "25106be2-635f-447e-857d-95cf4d4aceae"
    endpoint = (
        "https://api.cloudflare.com/client/v4/accounts/"
        + account_id + "/d1/database/" + database_id + "/query"
    )
    now = datetime.now(TZ).isoformat(timespec="seconds")
    safe = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    data = json.dumps({
        "sql": "INSERT INTO mobile_feed (id,payload,updated_at) VALUES (1,?,?) "
               "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at",
        "params": [safe, now],
    }, ensure_ascii=False).encode("utf-8")
    request = Request(endpoint, data=data, headers={
        "content-type": "application/json",
        "authorization": "Bearer " + api_token,
    }, method="POST")
    with urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("success"):
        errors = result.get("errors") or []
        raise RuntimeError("Cloudflare D1 API odrzuciło zapis feedu: " + json.dumps(errors[:3], ensure_ascii=False))
    print("BTTS mobile feed: opublikowano %d pojedynczych typów bezpośrednio w D1 przez Cloudflare API." % len(payload.get("singles", [])), flush=True)
    return True


def publish(payload):
    if publish_via_d1_api(payload):
        return
    base = os.getenv("CLOUDFLARE_API_URL", "").strip().rstrip("/")
    token = os.getenv("CLOUDFLARE_FEED_PUBLISH_TOKEN", "").strip()
    if not base or not token:
        raise RuntimeError("Brak CLOUDFLARE_API_URL lub CLOUDFLARE_FEED_PUBLISH_TOKEN — feed nie został opublikowany.")
    data = json.dumps({"payload": payload}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(
        base + "/internal/publish",
        data=data,
        headers={"content-type": "application/json", "authorization": "Bearer " + token},
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        # Keep the actual Worker/Cloudflare response in Actions logs; never print secrets.
        from urllib.error import HTTPError
        if isinstance(exc, HTTPError):
            detail = exc.read().decode("utf-8", errors="replace")[:2000]
            print("Cloudflare publish HTTP %s; server response: %s" % (exc.code, detail), flush=True)
        raise
    if not result.get("ok"):
        raise RuntimeError("Cloudflare nie potwierdził publikacji feedu.")
    print("BTTS mobile feed: opublikowano %d pojedynczych typów (%s bajtów)." % (len(payload.get("singles", [])), result.get("bytes")), flush=True)


def main():
    if not STATE.exists():
        raise SystemExit("Brak data/state.json — nie publikuję pustego feedu.")
    state = json.loads(STATE.read_text(encoding="utf-8"))
    payload = build_feed(state)
    if not payload.get("singles"):
        print("Brak nowych pojedynczych typów BTTS — feed aplikacji pozostaje bez zmian.", flush=True)
        return
    publish(payload)


if __name__ == "__main__":
    main()
