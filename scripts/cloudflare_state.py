#!/usr/bin/env python3
"""Read/write the full BTTS state document in private Cloudflare D1."""
import json
import os
from pathlib import Path
import sys
import requests

STATE_PATH = Path("data/state.json")


def config():
    base = os.getenv("CLOUDFLARE_API_URL", "").strip().rstrip("/")
    token = os.getenv("CLOUDFLARE_FEED_PUBLISH_TOKEN", "").strip()
    if not base or not token:
        return None
    return base, token


def get_state():
    cfg = config()
    if not cfg:
        return None
    base, token = cfg
    response = requests.get(
        base + "/internal/state",
        headers={"Authorization": "Bearer " + token},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if isinstance(payload, dict) and payload.get("found") is False:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("picks"), list):
        raise RuntimeError("Cloudflare zwrócił nieprawidłowy stan BTTS.")
    return payload


def put_state(state):
    cfg = config()
    if not cfg:
        raise RuntimeError("Brak CLOUDFLARE_API_URL lub CLOUDFLARE_FEED_PUBLISH_TOKEN.")
    if not isinstance(state, dict) or not isinstance(state.get("picks"), list):
        raise RuntimeError("Nieprawidłowy lokalny stan BTTS.")
    base, token = cfg
    raw = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    response = requests.put(
        base + "/internal/state",
        data=raw.encode("utf-8"),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        timeout=60,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError("Cloudflare nie potwierdził zapisu stanu BTTS.")
    print(f"Cloudflare D1: zapisano pełny stan BTTS ({result.get('bytes')} bajtów).", flush=True)
    return result


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"pull", "push"}:
        raise SystemExit("Użycie: python scripts/sync_cloudflare_state.py pull|push")
    if sys.argv[1] == "pull":
        state = get_state()
        if state is None:
            raise SystemExit("W Cloudflare nie ma jeszcze stanu BTTS; baza nie została zmieniona.")
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Pobrano stan BTTS z Cloudflare: {len(state.get('picks', []))} typów.", flush=True)
    else:
        if not STATE_PATH.exists():
            raise SystemExit("Brak data/state.json do migracji.")
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        result = put_state(state)
        verify = get_state()
        if verify is None or len(verify.get("picks", [])) != len(state.get("picks", [])):
            raise SystemExit("Weryfikacja po zapisie do Cloudflare nie powiodła się.")
        print(f"Migracja zweryfikowana: {len(state.get('picks', []))} typów; {result.get('bytes')} bajtów.", flush=True)


if __name__ == "__main__":
    main()
