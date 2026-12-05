from concurrent.futures import ThreadPoolExecutor, as_completed
import base64
import csv
import difflib
import io
import html
from html.parser import HTMLParser
import json
import math
import os
import subprocess
import re
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import zipfile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import requests

TZ = ZoneInfo("Europe/Warsaw")
API = "https://sportscore.com"  # legacy fallback for older pick types
OPEN_MATCHDAY_ZIP = "https://github.com/oladeeayo/open-matchday/archive/refs/heads/master.zip"
OPEN_MATCHDAY_SEASON = "2627"
OPENFOOTBALL_BASE = "https://raw.githubusercontent.com/openfootball/football.json/master"
OPENFOOTBALL_FILES = ("de.1.json", "en.1.json", "en.2.json", "es.1.json", "fr.1.json", "it.1.json", "nl.1.json", "pt.1.json")
OPENFOOTBALL_REPOS = ("europe", "england", "espana", "italy", "deutschland", "austria", "belgium", "south-america", "world", "champions-league")
_OPENFOOTBALL_CACHE = None
_OPENFOOTBALL_TEXT_CACHE = None
_OPEN_MATCHDAY_CACHE = None
_SPORTSCORE_SETTLEMENT_CACHE = {}
BSD_API = "https://sports.bzzoiro.com"
BSD_API_TOKEN = os.getenv("BSD_API_TOKEN", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
STATE_PATH = Path("data/state.json")
STAKE = 10.0
BET_TAX_RATE = 0.12
# Maksymalnie 10 typów BTTS FT dziennie.

def calculate_bet_result(stake, odds):
    """Calculate Polish 12% stake tax, payout and net profit."""
    stake = float(stake)
    odds = float(odds)
    tax = round(stake * BET_TAX_RATE, 2)
    effective_stake = round(stake - tax, 2)
    payout = round(effective_stake * odds, 2)
    profit = round(payout - stake, 2)
    return {
        "stake": stake,
        "tax": tax,
        "effective_stake": effective_stake,
        "payout": payout,
        "profit": profit,
    }
HEADERS = {"User-Agent": "TyperGOLE-OVERY/1.0", "Accept": "application/json"}
ATTRIBUTION = "Dane meczowe: Open Matchday (https://github.com/oladeeayo/open-matchday)"


def now_local():
    return datetime.now(TZ)


# Publikujemy wyłącznie duble BTTS FT: maksymalnie 4 pary (8 meczów) dziennie.
# Nie wysyłamy osobnej listy pojedynczych typów ani dodatkowej listy okazji.
MAX_DAILY_BTTS_FT_PICKS = 8
MAX_DAILY_BTTS_DOUBLES = 4


def daily_sent_match_count(state, day):
    """Count distinct BTTS FT fixtures that count toward the daily cap."""
    fixtures = set()
    for pick in state.get("picks", []):
        if pick.get("date") != day or pick.get("delivery_status", "sent") != "sent":
            continue
        if pick.get("market") != BTTS_FT_MARKET or pick.get("counts_toward_daily_limit") is False:
            continue
        fixture_id = pick.get("id") or pick.get("slug") or pick.get("key")
        if fixture_id:
            fixtures.add(str(fixture_id))
    return len(fixtures)


def _cloudflare_state_enabled():
    return bool(os.getenv("CLOUDFLARE_API_URL", "").strip()
                and os.getenv("CLOUDFLARE_FEED_PUBLISH_TOKEN", "").strip())


def load_state():
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if _cloudflare_state_enabled():
        from scripts.cloudflare_state import get_state
        remote = get_state()
        if remote is not None:
            data = remote
            STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"BTTS: pobrano prywatny stan z Cloudflare D1 ({len(data.get('picks', []))} typów).", flush=True)
        else:
            print("BTTS: Cloudflare D1 jest puste; używam lokalnego stanu tylko do pierwszej migracji.", flush=True)
            data = None
    else:
        data = None
    if data is None and STATE_PATH.exists():
        try:
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            data = None
    if isinstance(data, dict):
        data.setdefault("picks", [])
        data.setdefault("reports_sent", [])
        if not isinstance(data.get("duplicate_guard"), list):
            data["duplicate_guard"] = []
        return data
    return {"picks": [], "reports_sent": [], "duplicate_guard": []}


def save_state(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def persist_state_checkpoint(state, reason):
    """Durably persist BTTS notification locks before sending Telegram messages."""
    save_state(state)
    if _cloudflare_state_enabled():
        from scripts.cloudflare_state import put_state
        put_state(state)
        return
    if os.getenv("GITHUB_ACTIONS", "").lower() != "true":
        return
    subprocess.run(["git", "config", "user.name", "github-actions[bot]"], check=True)
    subprocess.run(["git", "config", "user.email", "41898282+users.noreply.github.com"], check=True)
    subprocess.run(["git", "add", str(STATE_PATH)], check=True)
    staged = subprocess.run(["git", "diff", "--cached", "--quiet"])
    if staged.returncode == 0:
        return
    if staged.returncode != 1:
        raise RuntimeError("Nie udało się sprawdzić zmian stanu BTTS.")
    subprocess.run(["git", "commit", "-m", f"Persist BTTS notification lock: {reason}"], check=True)
    subprocess.run(["git", "pull", "--rebase", "--autostash", "origin", "main"], check=True)
    subprocess.run(["git", "push", "origin", "HEAD:main"], check=True)



def open_matchday_data(force_refresh=False):
    """Load public Open Matchday CSV data; no API key or signup required."""
    global _OPEN_MATCHDAY_CACHE
    if _OPEN_MATCHDAY_CACHE is not None and not force_refresh:
        return _OPEN_MATCHDAY_CACHE
    response = requests.get(OPEN_MATCHDAY_ZIP, headers=HEADERS, timeout=25)
    response.raise_for_status()
    fixtures, results, league_names = [], [], {}
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        try:
            index_text = archive.read("open-matchday-master/LEAGUE_INDEX.md").decode("utf-8-sig")
            for line in index_text.splitlines():
                match = re.match(r"\| `([^ `]+)` \| ([^|]+) \|", line)
                if match:
                    league_names[match.group(1)] = match.group(2).strip()
        except KeyError:
            pass
        for filename in archive.namelist():
            if not filename.endswith((f"fixtures_{OPEN_MATCHDAY_SEASON}.csv",
                                      f"results_{OPEN_MATCHDAY_SEASON}.csv")):
                continue
            folder = filename.split("/")[-2] if "/" in filename else ""
            league = league_names.get(folder, folder.replace("_", " ").strip())
            raw = archive.read(filename).decode("utf-8-sig")
            target = fixtures if "/fixtures_" in filename else results
            for row in csv.DictReader(io.StringIO(raw)):
                row["_league"] = league
                row["_folder"] = folder
                target.append(row)
    if not fixtures and not results:
        raise RuntimeError("Open Matchday ZIP nie zawiera CSV sezonu 2627")
    _OPEN_MATCHDAY_CACHE = {"fixtures": fixtures, "results": results}
    print(f"Open Matchday: {len(fixtures)} terminarzowych, {len(results)} wyników; CSV 2627, bez klucza API.", flush=True)
    return _OPEN_MATCHDAY_CACHE


def open_matchday_kickoff(row):
    """CSV date/time uses fixed CET (UTC+1) convention."""
    day, clock = str(row.get("date") or "").strip(), str(row.get("time") or "").strip()
    try:
        if not day:
            return None
        naive = datetime.fromisoformat(f"{day}T{clock or '12:00'}")
        return naive.replace(tzinfo=timezone(timedelta(hours=1))).astimezone(TZ)
    except (TypeError, ValueError, OverflowError):
        return None


def open_matchday_fixture(row):
    home, away = str(row.get("home") or "").strip(), str(row.get("away") or "").strip()
    kickoff = open_matchday_kickoff(row)
    if not home or not away or not kickoff:
        return None
    def slugify(value):
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
        return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value)).strip("-")
    slug = f"{slugify(home)}-vs-{slugify(away)}"
    identity = f"openmatchday:{row.get('_folder','')}:{row.get('date')}:{slug}"
    return {
        "id": identity, "slug": slug, "_bot_slug": slug, "home": home, "away": away,
        "time": kickoff.isoformat(), "date": row.get("date"),
        "competition_name": row.get("_league", "Liga nieznana"),
        "_bot_kickoff": kickoff.isoformat(), "_source": "Open Matchday",
    }


def open_matchday_result_for_pick(pick):
    """Find a completed result by both teams, allowing timezone/date drift in public CSV."""
    try:
        expected = datetime.fromisoformat(
            str(pick.get("kickoff_time") or pick.get("date")).replace("Z", "+00:00")
        )
        if expected.tzinfo is None:
            expected = expected.replace(tzinfo=TZ)
        expected = expected.astimezone(TZ)
    except (TypeError, ValueError):
        return None

    candidates = []
    for row in open_matchday_data()["results"]:
        home = str(row.get("home") or "").strip()
        away = str(row.get("away") or "").strip()
        if not home or not away:
            continue
        if not fixture_categories_compatible(
            home, away, row.get("_league", ""),
            pick.get("home"), pick.get("away"),
            pick.get("league") or pick.get("competition") or "",
        ):
            continue

        direct = (
            team_name_similarity(home, pick.get("home")) >= 0.88
            and team_name_similarity(away, pick.get("away")) >= 0.88
        )
        reverse = (
            team_name_similarity(home, pick.get("away")) >= 0.88
            and team_name_similarity(away, pick.get("home")) >= 0.88
        )
        if not (direct or reverse):
            continue

        kickoff = open_matchday_kickoff(row)
        if not kickoff:
            continue
        kickoff = kickoff.astimezone(TZ)

        # Public football feeds sometimes store the UTC match date while the
        # pick stores Warsaw-local date. Accept an adjacent calendar date only
        # when both teams match and the kickoff is still close to the pick.
        if abs((kickoff.date() - expected.date()).days) > 1:
            continue
        time_delta = abs((kickoff - expected).total_seconds())
        if time_delta > 8 * 60 * 60:
            continue

        fh, fa = as_int(row.get("ft_home")), as_int(row.get("ft_away"))
        if fh is None or fa is None:
            continue
        candidates.append((time_delta, {
            "home": home, "away": away, "time": kickoff.isoformat(),
            "status": "finished", "home_score": fh, "away_score": fa,
            "ft_home": fh, "ft_away": fa,
            "ht_home": as_int(row.get("ht_home")),
            "ht_away": as_int(row.get("ht_away")),
            "half_time_score": {
                "home": as_int(row.get("ht_home")),
                "away": as_int(row.get("ht_away")),
            },
            "competition_name": row.get("_league", "Liga nieznana"),
            "_source": "Open Matchday",
        }))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0])
    # If the two closest records are effectively tied, fail closed rather than
    # risk settling against a different meeting of the same clubs.
    if len(candidates) > 1 and candidates[1][0] - candidates[0][0] < 30 * 60:
        print(
            f"Open Matchday: niejednoznaczne wyniki dla {pick.get('home')} - "
            f"{pick.get('away')}; nie rozliczam automatycznie.",
            flush=True,
        )
        return None
    return candidates[0][1]


def api_get(path, params=None, timeout=20):
    response = requests.get(
        f"{API}/{path.lstrip('/')}",
        params=params,
        headers=HEADERS,
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    return payload if isinstance(payload, dict) else {"data": payload}


def moviodds_live_matches():
    """Fetch Bet365's current in-play soccer board. No API key is required."""
    response = requests.get(
        f"{MOVIODDS_API}/odds",
        params={"sport": "soccer", "in_play": 1},
        headers={**HEADERS, "Accept-Encoding": "gzip"},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    matches = payload.get("matches", []) if isinstance(payload, dict) else []
    if not isinstance(matches, list):
        raise RuntimeError("MoviOdds returned an unexpected matches payload")
    live = [item for item in matches if isinstance(item, dict) and item.get("in_play") is True]
    print(f"MoviOdds/Bet365: {len(live)} meczów live z kursami", flush=True)
    quote_count = sum(len(item.get("quotes", [])) for item in live if isinstance(item.get("quotes"), list))
    print(f"MoviOdds: {quote_count} ofert na tablicy live", flush=True)
    if live:
        sample_quotes = live[0].get("quotes", [])
        if isinstance(sample_quotes, list):
            relevant = [
                {
                    "group_name": q.get("group_name"), "group_id": q.get("group_id"),
                    "phase": q.get("phase"), "side": q.get("side"),
                    "line": q.get("line"), "odds_dec": q.get("odds_dec"),
                    "suspended": q.get("suspended"),
                }
                for q in sample_quotes[:120] if isinstance(q, dict)
            ]
            print("Przykładowe pola kursów MoviOdds: " + json.dumps(relevant, ensure_ascii=False)[:3500], flush=True)
    return live


def normalized_team_name(value):
    """Normalize names without erasing women's or U16-U23 identity."""
    raw = str(value or "").strip()
    is_womens = is_womens_team_name(raw) if "is_womens_team_name" in globals() else bool(
        re.search(r"\(\s*[kw]\s*\)|\b(?:women|woman|female|feminine|femenil|feminino|femenino)\b", raw, re.I)
    )
    age_groups = sorted({
        next(group for group in match.groups() if group)
        for match in re.finditer(
            r"\b(?:u\s*[- ]?\s*(1[6-9]|2[0-3])|under\s*(1[6-9]|2[0-3]))\b",
            raw, re.I
        )
    })
    raw = re.sub(r"\(\s*[kw]\s*\)", " ", raw, flags=re.I)
    raw = re.sub(r"\b(?:u\s*[- ]?\s*(1[6-9]|2[0-3])|under\s*(1[6-9]|2[0-3]))\b", " ", raw, flags=re.I)
    value = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode().lower()
    tokens = re.findall(r"[a-z0-9]+", value)
    ignored = {"fc", "cf", "sc", "afc", "club", "the", "football", "women", "woman", "female", "feminine", "femenil", "w", "k", "feminino", "femenino"}
    tokens = [token for token in tokens if token not in ignored]
    tokens.extend(f"u{age}" for age in age_groups)
    if is_womens:
        tokens.append("women")
    return " ".join(tokens)


def team_name_aliases(value):
    """Safe aliases; final event selection still requires one unique oriented fixture."""
    raw = str(value or "").strip()
    base = normalized_team_name(raw)
    aliases = {base} if base else set()

    # Regional suffixes (Brazilian state abbreviations) are optional.
    shortened_raw = re.sub(r"(?:\s+-\s+|\s+)[A-Z]{2,3}\s*$", "", raw)
    shortened = normalized_team_name(shortened_raw)
    if shortened and shortened != base:
        aliases.add(shortened)

    # Some feeds abbreviate International as Inter, and vice versa.
    for name in list(aliases):
        if re.search(r"\binternational\b", name):
            aliases.add(re.sub(r"\binternational\b", "inter", name))
        if re.search(r"\binter\b", name):
            aliases.add(re.sub(r"\binter\b", "international", name))

    # Known provider naming variants. These remain aliases only; both teams
    # must still match in the correct home/away order.
    for name in list(aliases):
        if name == "san lorenzo almagro":
            aliases.add("san lorenzo")
        elif name == "san lorenzo":
            aliases.add("san lorenzo almagro")
        if name == "operario ferroviario pr":
            aliases.add("operario pr")
        elif name == "operario pr":
            aliases.add("operario ferroviario pr")

    # Remove common club/legal prefixes without changing the core name.
    prefix_patterns = (
        r"^(?:club\s+social\s+y\s+deportivo|club\s+social\s+deportivo|club\s+atletico|club\s+deportivo)\s+",
        r"^(?:csd|cs|ca|cd|uanl)\s+",
        r"^deportes\s+",
    )
    pending = list(aliases)
    for _ in range(4):
        additions = set()
        for name in pending:
            for pattern in prefix_patterns:
                stripped = re.sub(pattern, "", name).strip()
                if stripped and stripped != name:
                    additions.add(stripped)
        additions -= aliases
        if not additions:
            break
        aliases.update(additions)
        pending = list(additions)
    return aliases

def team_name_similarity(left, right):
    a = normalized_team_name(left)
    b = normalized_team_name(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.92
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    at, bt = set(a.split()), set(b.split())
    token_ratio = len(at & bt) / max(1, len(at | bt))
    return max(ratio, token_ratio)


class SuperbetEventParser(HTMLParser):
    """Collect official Superbet event links and their visible anchor text."""
    def __init__(self):
        super().__init__()
        self.events = []
        self.current_href = None
        self.current_text = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.current_href = dict(attrs).get("href")
            self.current_text = []

    def handle_data(self, data):
        if self.current_href:
            self.current_text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self.current_href:
            self.events.append({
                "url": self.current_href,
                "text": " ".join(self.current_text).strip(),
            })
            self.current_href = None
            self.current_text = []


def superbet_event_kickoff(event):
    """Return the event's exact Warsaw-local kickoff from Superbet metadata."""
    fixture = event.get("fixture") or {}
    millis = first(fixture, "unix_date_millis", default=first(event, "unix_date_millis"))
    if millis not in (None, ""):
        try:
            return datetime.fromtimestamp(float(millis) / 1000, timezone.utc).astimezone(TZ)
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    raw = first(
        fixture, "utc_date", "event_date", "eventDate", "start_time",
        "startTime", "start_date", "startDate",
        default=first(event, "utc_date", "event_date", "eventDate", "start_time", "startTime"),
    )
    if raw in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(TZ)
    except (TypeError, ValueError, OverflowError):
        return None


def superbet_event_local_date(event):
    """Return the event's Warsaw-local calendar date, or None when missing."""
    kickoff = superbet_event_kickoff(event)
    return kickoff.date() if kickoff else None


# Pula prawdziwych fotografii piłkarskich z Wikimedia Commons.
# Nie generujemy ilustracji: jeśli pobranie zdjęcia się nie powiedzie, wysyłka
# grafiki jest pomijana (telegram_btts_ft zgłosi błąd zamiast wysłać rysunek).
BTTS_IMAGE_POOL = tuple(range(50))
_BTTS_PHOTO_CACHE = {}

def make_btts_graphic(image_index):
    """Fetch a real editorial-style football photograph; never draw synthetic art."""
    from PIL import Image
    import random

    index = int(image_index) % len(BTTS_IMAGE_POOL)
    if index in _BTTS_PHOTO_CACHE:
        cached = _BTTS_PHOTO_CACHE[index]
        cached.seek(0)
        return cached

    api = "https://commons.wikimedia.org/w/api.php"
    headers = {
        **HEADERS,
        "User-Agent": "TyperGOLE-OVERY/1.0 (football photo preview; contact: bot operator)",
    }
    search_terms = (
        "association football match player action",
        "footballer celebrating goal match",
        "professional football match action",
        "soccer player kicking ball stadium",
    )
    rng = random.Random(index + 20261107)
    query = search_terms[index % len(search_terms)]
    response = requests.get(
        api,
        params={
            "action": "query", "format": "json",
            "generator": "search", "gsrsearch": query,
            "gsrnamespace": 6, "gsrlimit": 50,
            "prop": "imageinfo", "iiprop": "url|mime",
            "iiurlwidth": 1400,
        },
        headers=headers, timeout=25,
    )
    response.raise_for_status()
    pages = list((response.json().get("query") or {}).get("pages", {}).values())
    candidates = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        image_url = info.get("thumburl") or info.get("url")
        mime = str(info.get("mime") or "")
        title = str(page.get("title") or "").lower()
        football_terms = ("football", "soccer", "futbol", "match", "stadium", "player", "goal", "league", "cup", "fc_", "f.c.")
        if (image_url and mime.startswith("image/")
                and any(word in title for word in football_terms)
                and not any(word in title for word in ("logo", "flag", "emblem", "icon", "diagram", "kit"))):
            candidates.append(image_url)
    if not candidates:
        raise RuntimeError("Wikimedia Commons nie zwróciło prawdziwych zdjęć piłkarskich")

    # Deterministic rotation by cursor; skip inaccessible files until one works.
    offset = (index * 7) % len(candidates)
    ordered = candidates[offset:] + candidates[:offset]
    last_error = None
    for image_url in ordered[:12]:
        try:
            photo_response = requests.get(image_url, headers=headers, timeout=30)
            photo_response.raise_for_status()
            if not photo_response.headers.get("Content-Type", "").lower().startswith("image/"):
                continue
            photo = Image.open(io.BytesIO(photo_response.content)).convert("RGB")
            if photo.width < 500 or photo.height < 300:
                continue
            photo.thumbnail((1400, 900), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            photo.save(output, format="JPEG", quality=90, optimize=True)
            output.seek(0)
            _BTTS_PHOTO_CACHE[index] = output
            return output
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"Nie udało się pobrać prawdziwego zdjęcia piłkarskiego: {last_error}")

def telegram_btts_ft(message, image_index=None):
    """Send a real football photograph above the BTTS pick caption."""
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    payload = {"chat_id": CHAT_ID, "caption": message}
    if image_index is not None:
        try:
            photo = make_btts_graphic(image_index)
            response = requests.post(
                url, data=payload,
                files={"photo": (f"btts-photo-{int(image_index):02d}.jpg", photo, "image/jpeg")},
                timeout=45,
            )
            if response.status_code == 429:
                try:
                    retry_after = response.json().get("parameters", {}).get("retry_after", 300)
                except Exception:
                    retry_after = 300
                raise RuntimeError(f"Telegram rate limit 429; retry_after={retry_after}s")
            response.raise_for_status()
            result = response.json()
            if result.get("ok"):
                return result
            raise RuntimeError(f"Telegram sendPhoto error: {result}")
        except Exception as exc:
            if "429" in str(exc):
                raise
            print(f"Grafika piłkarska niedostępna — wysyłam typ bez zdjęcia: {exc}", flush=True)
    return telegram(message)


def telegram_edit_btts_pick(message, message_id, parse_mode=None):
    """Edit the original BTTS post when correcting its daily pick number."""
    if not TELEGRAM_TOKEN or not CHAT_ID or not message_id:
        raise RuntimeError("Brak danych do edycji oryginalnego typu BTTS.")
    base = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/"
    common = {"chat_id": CHAT_ID, "message_id": int(message_id)}
    if parse_mode:
        common["parse_mode"] = parse_mode
    caption_response = requests.post(
        base + "editMessageCaption",
        json={**common, "caption": message},
        timeout=20,
    )
    try:
        caption_response.raise_for_status()
        payload = caption_response.json()
        if payload.get("ok"):
            return payload
        caption_error = payload
    except Exception as exc:
        caption_error = exc
    # Text-only fallback is needed when the original post was sent without a photo.
    text_response = requests.post(
        base + "editMessageText",
        json={**common, "text": message, "disable_web_page_preview": True},
        timeout=20,
    )
    text_response.raise_for_status()
    payload = text_response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram edit failed: caption={caption_error}; text={payload}")
    return payload


def format_btts_ft_pick_message(pick, pick_number):
    """Create a short, user-friendly BTTS FT pick caption."""
    kickoff = kickoff_datetime({"kickoff_time": pick.get("kickoff_time")}) or now_local()
    odds = float(pick.get("odds") or 0)
    home = pick.get("home") or "Gospodarze"
    away = pick.get("away") or "Goście"
    league = str(pick.get("league") or pick.get("competition") or "").strip()
    if not league or league.casefold() in {"unknown", "unknown league", "liga nieznana"}:
        raise ValueError(
            f"Nie wysyłam BTTS bez potwierdzonej nazwy ligi: {home} - {away}"
        )
    message = (
        f"{pick_number}. {league}\n"
        f"🕒 {kickoff.strftime('%H:%M')} | {home} – {away}\n"
        f"BTTS TAK (FT) | Kurs: {odds:.2f}\n"
        f"Data: {kickoff.strftime('%d.%m.%Y')}\n"
        "Źródło kursu: Superbet"
    )
    return message


def format_btts_ft_pick_list(picks, day_key, heading="⚽ <b>LISTA BTTS FT — TYPY DNIA</b>"):
    """Format a clean, readable BTTS FT daily list without internal model diagnostics."""
    day_label = datetime.fromisoformat(str(day_key)).strftime("%d.%m.%Y")
    entries = []
    for index, pick in enumerate(picks, 1):
        number = int(pick.get("pick_number") or index)
        kickoff = kickoff_datetime({"kickoff_time": pick.get("kickoff_time")}) or now_local()
        home = html.escape(str(pick.get("home") or "Gospodarze"))
        away = html.escape(str(pick.get("away") or "Goście"))
        league = html.escape(str(pick.get("league") or pick.get("competition") or ""))
        odds = float(pick.get("odds") or 0)
        metrics = (pick.get("analysis") or {}).get("metrics", {})
        value_line = ""
        if metrics.get("value_signal"):
            value_line = (
                f"\n💎 <b>OKAZJA KURSOWA</b>"
                f" | ocena: {float(metrics.get('model_probability') or 0) * 100:.1f}%"
                f" | kurs uczciwy: {float(metrics.get('fair_odds') or 0):.2f}"
                f"\n   Przewaga: +{float(metrics.get('value_edge') or 0) * 100:.1f} pp"
                f" | EV: +{float(metrics.get('expected_roi') or 0) * 100:.1f}%"
            )
        entries.append(
            f"<b>{number}.  {league}</b>\n"
            f"<b>🕒 {kickoff.strftime('%H:%M')}  |  {home} – {away}</b>\n"
            f"⚽ BTTS TAK (CAŁY MECZ)  |  Kurs: <b>{odds:.2f}</b>{value_line}"
        )
    return "\n\n".join((heading, f"📅 {day_label}", f"Zweryfikowane typy: {len(picks)}", *entries))
def repair_night_btts_telegram_heading(state):
    """Add the prominent overnight heading to the already delivered night batch."""
    if state.get("btts_night_heading_677_done"):
        return
    message_id = 677
    picks = [
        p for p in state.get("picks", [])
        if p.get("market") == BTTS_FT_MARKET
        and p.get("delivery_status") == "sent"
        and str(p.get("telegram_message_id")) == str(message_id)
    ]
    if not picks:
        print("NOCNE TYPY: brak wysłanej paczki do poprawienia.", flush=True)
        return
    picks.sort(key=lambda p: int(p.get("pick_number") or 0))
    message = format_btts_ft_pick_list(picks, picks[0].get("date") or "2026-11-23")
    telegram_edit_btts_pick(message, message_id)
    state["btts_night_heading_677_done"] = now_local().isoformat()
    save_state(state)
    print(f"DODANO DUŻY NAPIS NOCNE TYPY: message_id={message_id}", flush=True)


def telegram_delete_btts_message(message_id):
    """Delete a duplicate BTTS list message from the configured Telegram chat."""
    if not TELEGRAM_TOKEN or not CHAT_ID:
        raise RuntimeError("Brak danych Telegram do usuwania duplikatów BTTS.")
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/deleteMessage"
    response = requests.post(
        url,
        json={"chat_id": CHAT_ID, "message_id": int(message_id)},
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram nie usunął wiadomości {message_id}: {payload}")
    return True


def repair_today_btts_batch_team_highlight(state):
    """Republish recent BTTS batches as a fresh clean list, preserving the exact picks."""
    now = now_local()
    repair_cutoff = now - timedelta(hours=48)
    groups = {}
    for pick in state.get("picks", []):
        if pick.get("market") != BTTS_FT_MARKET:
            continue
        if pick.get("delivery_status") != "sent" or not pick.get("telegram_batch_message"):
            continue
        message_id = pick.get("telegram_message_id")
        if not message_id or int(pick.get("telegram_format_version") or 1) >= 6:
            continue
        sent_at = pick.get("sent_at") or pick.get("date")
        try:
            sent_stamp = datetime.fromisoformat(str(sent_at).replace("Z", "+00:00"))
            if sent_stamp.tzinfo is None:
                sent_stamp = sent_stamp.replace(tzinfo=TZ)
            sent_stamp = sent_stamp.astimezone(TZ)
        except (TypeError, ValueError):
            continue
        if sent_stamp < repair_cutoff:
            continue
        groups.setdefault(str(message_id), []).append(pick)

    # One-time cleanup after the accidental multi-message BTTS republish.
    cleanup_flag = "btts_telegram_cleanup_20261127_done"
    if not state.get(cleanup_flag):
        duplicate_message_ids = [712, 713, 714, 740, 742, 743, 746, 754, 757, 758, 759, 760, 761, 762, 763]
        for duplicate_id in duplicate_message_ids:
            try:
                telegram_delete_btts_message(duplicate_id)
                print(f"USUNIĘTO DUPLIKAT LISTY BTTS: message_id={duplicate_id}", flush=True)
            except Exception as exc:
                print(f"NIE USUNIĘTO WIADOMOŚCI BTTS {duplicate_id}: {type(exc).__name__}: {exc}", flush=True)
        state[cleanup_flag] = now_local().isoformat()
        save_state(state)

    for old_message_id, picks in groups.items():
        picks.sort(key=lambda item: int(item.get("pick_number") or 0))
        day_key = picks[0].get("date") or now.date().isoformat()
        message = format_btts_ft_pick_list(picks, day_key)
        response = telegram(message, parse_mode="HTML")
        result = response.get("result", {}) if isinstance(response, dict) else {}
        if isinstance(result, list):
            result = result[0] if result else {}
        new_message_id = result.get("message_id")
        if not new_message_id:
            raise RuntimeError("Telegram nie zwrócił message_id dla poprawionej listy BTTS.")
        updated_at = now_local().isoformat()
        for pick in picks:
            pick["telegram_previous_message_id"] = old_message_id
            pick["telegram_message_id"] = new_message_id
            pick["telegram_list_message_id"] = new_message_id
            pick["telegram_format_version"] = 6
            pick["telegram_format_updated_at"] = updated_at
        save_state(state)
        print(
            f"WYSŁANO NOWĄ, POPRAWIONĄ LISTĘ BTTS: zachowano {len(picks)} tych samych typów; "
            f"stara wiadomość ID={old_message_id}, nowa wiadomość ID={new_message_id}.",
            flush=True,
        )


def btts_ft_sent_picks_on_day(state, day):
    """Return BTTS FT picks delivered after the most recent daily-cap reset."""
    sent = []
    reset_at = state.get("btts_daily_limit_reset_at")
    reset_stamp = None
    if reset_at:
        try:
            reset_stamp = datetime.fromisoformat(str(reset_at).replace("Z", "+00:00"))
            if reset_stamp.tzinfo is None:
                reset_stamp = reset_stamp.replace(tzinfo=TZ)
        except (TypeError, ValueError):
            reset_stamp = None
    for pick in state.get("picks", []):
        if (pick.get("market") != BTTS_FT_MARKET
                or pick.get("delivery_status") != "sent"
                or pick.get("counts_toward_daily_limit") is False):
            continue
        sent_at = pick.get("sent_at")
        if not sent_at:
            continue
        try:
            stamp = datetime.fromisoformat(str(sent_at).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=TZ)
            stamp = stamp.astimezone(TZ)
            if stamp.date().isoformat() != str(day):
                continue
            if reset_stamp is not None and stamp <= reset_stamp.astimezone(TZ):
                continue
            sent.append(pick)
        except (TypeError, ValueError):
            continue
    sent.sort(key=lambda item: str(item.get("sent_at") or ""))
    return sent

def superbet_prematch_event_links(target_date=None):
    """Get pre-match football event links for one Warsaw-local calendar date."""
    found = {}
    base = "https://production-superbet-offer-pl.freetls.fastly.net"
    local_now = now_local()
    target_day = target_date or local_now.date()
    if isinstance(target_day, str):
        target_day = datetime.fromisoformat(target_day).date()
    local_start = datetime(target_day.year, target_day.month, target_day.day, tzinfo=TZ)
    local_end = local_start + timedelta(days=1)
    start = local_start.astimezone(timezone.utc)
    end = local_end.astimezone(timezone.utc)
    try:
        response = requests.get(
            f"{base}/v3/pl-PL/events",
            params={
                "startDate": start.isoformat().replace("+00:00", "Z"),
                "endDate": end.isoformat().replace("+00:00", "Z"),
            },
            headers={
                **HEADERS, "Origin": "https://superbet.pl",
                "Referer": "https://superbet.pl/",
                "Accept": "application/json, text/plain, */*",
            },
            timeout=25,
        )
        response.raise_for_status()
        payload = response.json()
        api_events = payload.get("events", []) if isinstance(payload, dict) else []
        rejected_date = 0
        rejected_sport = 0
        for event in api_events:
            if not isinstance(event, dict):
                continue
            fixture = event.get("fixture") or {}
            event_date = superbet_event_local_date(event)
            if event_date != target_day:
                rejected_date += 1
                continue
            sport_id = first(fixture, "sport_id", "sportId", default=first(event, "sport_id", "sportId"))
            if sport_id not in (None, "") and str(sport_id) != "5":
                rejected_sport += 1
                continue
            name = str(first(fixture, "event_name", "eventName", default=""))
            parts = name.split("·", 1)
            event_id = first(event, "event_id", "id", default=first(fixture, "event_id", "eventId"))
            if len(parts) != 2 or not event_id:
                continue
            home, away = (part.strip() for part in parts)
            href = first(fixture, "url", "event_url", "eventUrl", default=first(event, "url", "event_url"))
            if href:
                href = str(href)
                full_url = href if href.startswith("http") else f"https://superbet.pl{href}"
            else:
                def slug_part(value):
                    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
                    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value)).strip("-")
                slug = f"{slug_part(home)}-vs-{slug_part(away)}-{event_id}"
                full_url = f"https://superbet.pl/kursy/pilka-nozna/{slug}"
            kickoff = superbet_event_kickoff(event)
            found[full_url] = {
                "url": full_url, "text": name, "event_id": event_id,
                "home": home, "away": away,
                "time": kickoff.isoformat() if kickoff else None,
                # Preserve competition metadata from the original Superbet event.
                # It was previously discarded here, causing every later pick to
                # fall back to "Liga nieznana".
                "competition_name": extract_superbet_competition_name(event) or "",
            }
        print(
            f"Superbet API: {len(api_events)} rekordów pobranych; "
            f"odrzucono {rejected_date} spoza dzisiejszej daty/brak daty i "
            f"{rejected_sport} spoza piłki nożnej; "
            f"pozostało {len(found)} meczów piłkarskich na {target_day.isoformat()}.",
            flush=True,
        )
    except Exception as exc:
        print(f"Superbet API: błąd pobierania wydarzeń: {type(exc).__name__}: {exc}", flush=True)

    # No HTML fallback: it can contain several days of the bookmaker's offer.
    # If the date-scoped API fails, do not scan an unbounded board.
    if not found:
        print("Superbet: brak potwierdzonych wydarzeń na dzisiejszą datę; pomijam ofertę HTML.", flush=True)

    events = list(found.values())
    print(f"Superbet: znaleziono {len(events)} linków do wydarzeń", flush=True)
    return events




def update_existing_btts_superbet_links(state):
    """Replace Bet365 links in already-sent, upcoming BTTS FT Telegram photo captions."""
    now = now_local()
    pending = []
    for pick in state.get("picks", []):
        if pick.get("market") != BTTS_FT_MARKET:
            continue
        if pick.get("delivery_status", "sent") != "sent" or pick.get("settled"):
            continue
        if not pick.get("telegram_message_id"):
            continue
        if pick.get("telegram_batch_message"):
            continue
        if "superbet.pl/" in str(pick.get("bet_url") or "") and pick.get("link_caption_version") == 2:
            continue
        kickoff = kickoff_datetime(pick)
        if not kickoff or kickoff <= now:
            continue
        day = str(pick.get("date") or kickoff.date().isoformat())
        pending.append((day, pick))

    if not pending:
        print("Superbet link updater: brak przyszłych typów do poprawienia.", flush=True)
        return

    by_day = {}
    for day, pick in pending:
        by_day.setdefault(day, []).append(pick)

    updated = 0
    for day, day_picks in sorted(by_day.items()):
        events = superbet_prematch_event_links(target_date=day)
        for pick in day_picks:
            matches = []
            for event in events:
                home_score = team_name_similarity(pick.get("home", ""), event.get("home", ""))
                away_score = team_name_similarity(pick.get("away", ""), event.get("away", ""))
                if home_score >= 0.84 and away_score >= 0.84:
                    url = superbet_btts_full_time_url(event.get("url"))
                    if url and url.startswith("https://superbet.pl/kursy/pilka-nozna/"):
                        matches.append((min(home_score, away_score), url))
            matches.sort(key=lambda item: item[0], reverse=True)
            if not matches or (len(matches) > 1 and matches[0][0] - matches[1][0] < 0.04):
                print(f"Superbet link updater: brak jednoznacznego meczu dla {pick.get('home')} - {pick.get('away')} ({day}); pomijam.", flush=True)
                continue
            new_url = matches[0][1]
            try:
                kickoff = kickoff_datetime(pick)
                kickoff = kickoff.astimezone(TZ) if kickoff.tzinfo else kickoff.replace(tzinfo=TZ)
                odds = float(pick.get("odds"))
                stake = float(pick.get("stake", STAKE) or STAKE)
                payout = calculate_bet_result(stake, odds)
                caption = (
                    f"📅 DATA: {kickoff.strftime('%d.%m.%Y')}\n"
                    "━━━━━━━━━━━━━━━━━━\n"
                    f"🕒 GODZINA: {kickoff.strftime('%H:%M')} — CZAS POLSKI\n"
                    f"🎯 BTTS TAK — CAŁY MECZ (FT, 90 MIN + DOLICZONY CZAS)\n"
                    f"⚽ {pick.get('home')} – {pick.get('away')}\n"
                    f"🏆 Liga: {pick.get('league') or 'Liga nieznana'}\n"
                    f"📈 Superbet: {odds:.2f}\n"
                    f"💵 Stawka: {stake:.2f} zł | Potencjalna wypłata po podatku: {payout['payout']:.2f} zł\n"
                    f"🔗 Mecz Superbet: {new_url}\n"
                    "Rozliczenie: wynik po 90 minutach; bez dogrywki i serii karnych."
                )
                response = requests.post(
                    f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/editMessageCaption",
                    json={"chat_id": CHAT_ID, "message_id": int(pick["telegram_message_id"]), "caption": caption},
                    timeout=25,
                )
                response.raise_for_status()
                result = response.json()
                if not result.get("ok"):
                    raise RuntimeError(f"Telegram editMessageCaption error: {result}")
                pick["bet_url"] = new_url
                pick["link_updated_at"] = now_local().isoformat()
                pick["link_update_status"] = "updated"
                pick["link_caption_version"] = 2
                save_state(state)
                updated += 1
                print(f"ZAKTUALIZOWANO LINK SUPERBET: {pick.get('home')} - {pick.get('away')} (wiadomość {pick.get('telegram_message_id')})", flush=True)
            except Exception as exc:
                pick["link_update_status"] = "failed"
                pick["link_update_error"] = f"{type(exc).__name__}: {exc}"
                save_state(state)
                print(f"Superbet link updater: edycja nieudana dla {pick.get('home')} - {pick.get('away')}: {type(exc).__name__}: {exc}", flush=True)
    print(f"Superbet link updater: zaktualizowano {updated}/{len(pending)} przyszłych wiadomości.", flush=True)


def log_superbet_diagnostic(record):
    """Print and persist a structured Superbet audit record for this workflow run."""
    line = json.dumps(record, ensure_ascii=False, default=str)
    print("SUPERBET_DIAGNOSTIC " + line, flush=True)
    audit_path = Path("data/superbet_diagnostics.jsonl")
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as audit_file:
        audit_file.write(line + "\n")


def is_womens_team_name(value):
    """Recognize Superbet's Polish women's marker (K) and common feed labels."""
    raw = str(value or "")
    return bool(re.search(
        r"\(\s*k\s*\)|\b(?:women|woman|female|feminine|femenil|feminino|femenino)\b|\bW\b",
        raw, re.I
    ))


def gender_neutral_team_aliases(value):
    """Aliases without gender tokens, used only for a guarded (K) fallback."""
    raw = str(value or "")
    raw = re.sub(r"\(\s*k\s*\)", " ", raw, flags=re.I)
    raw = re.sub(
        r"\b(?:women|woman|female|feminine|femenil|feminino|femenino|w)\b",
        " ", raw, flags=re.I
    )
    return team_name_aliases(raw)


def fixture_is_womens(match):
    """Read women's/female markers from Matchday team and competition metadata."""
    if not isinstance(match, dict):
        return None
    markers = []
    relevant_keys = {
        "gender", "sex", "competition", "competition_name", "competitionName",
        "league", "league_name", "leagueName", "tournament", "tournament_name",
        "category", "name", "short_name", "slug", "title",
    }

    def inspect(node, depth=0):
        if depth > 3:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                if str(key).lower() in relevant_keys:
                    if isinstance(value, (str, int, float)):
                        markers.append(str(value))
                    elif isinstance(value, (dict, list)):
                        inspect(value, depth + 1)
                elif isinstance(value, (dict, list)) and depth < 3:
                    inspect(value, depth + 1)
        elif isinstance(node, list):
            for value in node[:20]:
                inspect(value, depth + 1)

    inspect(match)
    if any(is_womens_team_name(value) or re.search(
        r"\b(?:women|woman|female|feminine|femenil|feminino|femenino|kobiet|kobieca)\b",
        value, re.I
    ) for value in markers):
        return True
    return None


def fixture_competition_label(value):
    """Extract a competition label without guessing from unrelated payload text."""
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, dict):
        return ""
    for key in (
        "competition_name", "competitionName", "league_name", "leagueName",
        "tournament_name", "tournamentName", "championship_name",
        "championshipName", "competition", "tournament", "league",
    ):
        item = value.get(key)
        if isinstance(item, str) and item.strip():
            return item.strip()
        if isinstance(item, dict):
            name = first(item, "name", "title", "short_name", "display_name", default="")
            if name:
                return str(name).strip()
    return ""


def fixture_category_signature(home="", away="", competition=""):
    """Return a strict gender + age-group identity for a fixture."""
    values = [str(home or ""), str(away or ""), str(competition or "")]
    youth_groups = set()
    youth_pattern = re.compile(
        r"\b(?:u\s*[- ]?\s*(1[6-9]|2[0-3])|under\s*(1[6-9]|2[0-3]))\b",
        re.I,
    )
    for value in values:
        for match in youth_pattern.finditer(value):
            youth_groups.add(next(group for group in match.groups() if group))
    if len(youth_groups) > 1:
        age_group = "ambiguous"
    elif youth_groups:
        age_group = f"U{next(iter(youth_groups))}"
    else:
        age_group = "SENIOR"

    women = any(is_womens_team_name(value) or re.search(
        r"\b(?:women|woman|female|feminine|femenil|feminino|femenino|ladies|kobiet|kobieca)\b",
        value, re.I
    ) for value in values)
    return {
        "gender": "WOMEN" if women else "MEN",
        "age_group": age_group,
    }


def fixture_categories_compatible(home_a, away_a, competition_a, home_b, away_b, competition_b):
    """Fail closed if the women's/senior/youth category differs or is ambiguous."""
    left = fixture_category_signature(home_a, away_a, competition_a)
    right = fixture_category_signature(home_b, away_b, competition_b)
    if "ambiguous" in (left["age_group"], right["age_group"]):
        return False
    return left == right


_BTTS_COMPETITION_INDEX = None
_BTTS_COMPETITION_RESOLUTION_CACHE = {}


def _btts_competition_index(data):
    """Index Open Matchday fixtures/results by safe team aliases once per run."""
    global _BTTS_COMPETITION_INDEX
    if _BTTS_COMPETITION_INDEX is not None:
        return _BTTS_COMPETITION_INDEX

    fixture_by_alias = {}
    result_by_alias = {}
    for row in data.get("fixtures", []):
        for team in (row.get("home"), row.get("away")):
            for alias in team_name_aliases(team):
                fixture_by_alias.setdefault(alias, []).append(row)
    for row in data.get("results", []):
        for team in (row.get("home"), row.get("away")):
            for alias in team_name_aliases(team):
                result_by_alias.setdefault(alias, []).append(row)

    _BTTS_COMPETITION_INDEX = {
        "fixtures": fixture_by_alias,
        "results": result_by_alias,
    }
    print(
        f"BTTS league index: terminarz={len(data.get('fixtures', []))}, "
        f"wyniki={len(data.get('results', []))}, "
        f"aliasy terminarza={len(fixture_by_alias)}, "
        f"aliasy wyników={len(result_by_alias)}; indeks zbudowany raz.",
        flush=True,
    )
    return _BTTS_COMPETITION_INDEX


def _btts_index_rows(index, aliases):
    """Return unique indexed rows for a team without rescanning the full CSV."""
    found = {}
    for alias in aliases:
        for row in index.get(alias, ()):
            identity = (
                str(row.get("date") or ""),
                normalized_team_name(row.get("home")),
                normalized_team_name(row.get("away")),
                str(row.get("_folder") or ""),
            )
            found[identity] = row
    return list(found.values())


def resolve_btts_competition(home, away, kickoff, preferred=""):
    """Resolve competition from Superbet or indexed Open Matchday data."""
    preferred = str(preferred or "").strip()
    if preferred and preferred.casefold() not in {"unknown", "unknown league", "liga nieznana"}:
        return format_fixture_competition(preferred, home, away), "Superbet"

    try:
        data = open_matchday_data()
    except Exception as exc:
        print(f"League resolver: Open Matchday unavailable: {type(exc).__name__}: {exc}", flush=True)
        return "", ""

    try:
        target_date = kickoff.date() if isinstance(kickoff, datetime) else None
    except (TypeError, ValueError):
        target_date = None
    cache_key = (
        normalized_team_name(home), normalized_team_name(away),
        target_date.isoformat() if target_date else "",
    )
    if cache_key in _BTTS_COMPETITION_RESOLUTION_CACHE:
        return _BTTS_COMPETITION_RESOLUTION_CACHE[cache_key]

    index = _btts_competition_index(data)
    home_aliases = team_name_aliases(home)
    away_aliases = team_name_aliases(away)

    # First choice: the same fixture in Open Matchday's worldwide schedule.
    fixture_rows = {}
    for row in (
        _btts_index_rows(index["fixtures"], home_aliases)
        + _btts_index_rows(index["fixtures"], away_aliases)
    ):
        identity = (
            str(row.get("date") or ""),
            normalized_team_name(row.get("home")),
            normalized_team_name(row.get("away")),
            str(row.get("_folder") or ""),
        )
        fixture_rows[identity] = row

    candidates = []
    for row in fixture_rows.values():
        row_home = str(row.get("home") or "").strip()
        row_away = str(row.get("away") or "").strip()
        if not row_home or not row_away:
            continue
        row_kickoff = open_matchday_kickoff(row)
        if target_date and row_kickoff and abs((row_kickoff.date() - target_date).days) > 1:
            continue
        direct = (team_name_similarity(row_home, home), team_name_similarity(row_away, away))
        reverse = (team_name_similarity(row_home, away), team_name_similarity(row_away, home))
        score = max(min(direct), min(reverse))
        league = str(row.get("_league") or "").strip()
        if (
            score >= 0.88 and league
            and league.casefold() not in {"unknown", "unknown league", "liga nieznana"}
            and fixture_categories_compatible(
                row_home, row_away, league, home, away, preferred
            )
        ):
            candidates.append((
                score,
                2 if target_date and row_kickoff and row_kickoff.date() == target_date else 1,
                league,
            ))
    if candidates:
        candidates.sort(reverse=True)
        best = candidates[0]
        result = (format_fixture_competition(best[2], home, away), "Open Matchday — terminarz")
        _BTTS_COMPETITION_RESOLUTION_CACHE[cache_key] = result
        return result

    # Second choice: find a shared competition using indexed team histories.
    team_leagues = []
    for team, aliases in ((home, home_aliases), (away, away_aliases)):
        counts = {}
        latest = {}
        for row in _btts_index_rows(index["results"], aliases):
            row_home = str(row.get("home") or "").strip()
            row_away = str(row.get("away") or "").strip()
            if max(team_name_similarity(team, row_home), team_name_similarity(team, row_away)) < 0.88:
                continue
            league = str(row.get("_league") or "").strip()
            if not league or league.casefold() in {"unknown", "unknown league", "liga nieznana"}:
                continue
            counts[league] = counts.get(league, 0) + 1
            row_date = str(row.get("date") or "")
            latest[league] = max(latest.get(league, ""), row_date)
        team_leagues.append((counts, latest))

    common = set(team_leagues[0][0]) & set(team_leagues[1][0])
    if common:
        league = max(common, key=lambda name: (
            min(team_leagues[0][0][name], team_leagues[1][0][name]),
            min(team_leagues[0][1].get(name, ""), team_leagues[1][1].get(name, "")),
        ))
        result = (
            format_fixture_competition(league, home, away),
            "Open Matchday — wspólna liga w historii",
        )
    else:
        result = ("", "")

    _BTTS_COMPETITION_RESOLUTION_CACHE[cache_key] = result
    return result


def is_uefa_nations_league_competition(competition):
    """Identify UEFA Nations League labels without relying on team-name guesses."""
    label = unicodedata.normalize("NFKD", str(competition or ""))
    label = "".join(ch for ch in label if not unicodedata.combining(ch)).casefold()
    compact = re.sub(r"[^a-z0-9]+", " ", label).strip()
    return (
        "nations league" in compact
        or "liga narodow" in compact
        or "uefa nations" in compact
    )


def format_fixture_competition(competition, home="", away=""):
    """Keep youth age and explicitly mark women's competitions in Telegram."""
    label = str(competition or "Liga nieznana").strip()
    category = fixture_category_signature(home, away, label)
    if category["age_group"].startswith("U") and not re.search(
        r"\b(?:u\s*[- ]?\s*(1[6-9]|2[0-3])|under\s*(1[6-9]|2[0-3]))\b",
        label, re.I
    ):
        label = f"{label} {category['age_group']}"
    if category["gender"] == "WOMEN" and not re.search(
        r"\(\s*[kw]\s*\)|\b(?:women|woman|female|feminine|femenil|feminino|femenino|ladies|kobiet|kobieca)\b",
        label, re.I
    ):
        label = f"{label} (K)"
    return label


def find_superbet_event(home, away, events, womens=None):
    """Match exact oriented teams; support Superbet's (K) marker without mixing sexes."""
    if womens is True:
        home = home if is_womens_team_name(home) else f"{home} W"
        away = away if is_womens_team_name(away) else f"{away} W"
    wanted_home = team_name_aliases(home)
    wanted_away = team_name_aliases(away)
    neutral_home = gender_neutral_team_aliases(home)
    neutral_away = gender_neutral_team_aliases(away)
    exact = []
    womens_fallback = []
    near = []

    for event in events:
        parts = str(event.get("text") or "").split("·", 1)
        if len(parts) != 2:
            continue
        left, right = (part.strip() for part in parts)
        found_home = team_name_aliases(left)
        found_away = team_name_aliases(right)

        # Same home/away orientation only. Never use fuzzy names to choose odds.
        if wanted_home & found_home and wanted_away & found_away:
            if event.get("event_id"):
                exact.append(event)
            continue

        # Matchday may omit the women's suffix while Superbet appends (K).
        # This fallback is restricted to explicitly women's bookmaker events.
        if womens is not False and (
            is_womens_team_name(left) or is_womens_team_name(right)
        ):
            if (neutral_home & gender_neutral_team_aliases(left)
                    and neutral_away & gender_neutral_team_aliases(right)
                    and event.get("event_id")):
                womens_fallback.append(event)
                continue

        direct_home = team_name_similarity(home, left)
        direct_away = team_name_similarity(away, right)
        if min(direct_home, direct_away) >= 0.55:
            near.append({
                "event_id": event.get("event_id"),
                "event_name": event.get("text"),
                "home_similarity": round(direct_home, 3),
                "away_similarity": round(direct_away, 3),
            })

    # Prefer explicit gender-aware exact matches; use the guarded (K) fallback
    # only when no exact match exists. Deduplicate repeated API representations.
    selected_pool = exact if exact else womens_fallback
    unique = {str(event["event_id"]): event for event in selected_pool}
    exact = list(unique.values())

    diagnostic = {
        "type": "SUPERBET_EVENT_MATCH",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "sportscore_home": home,
        "sportscore_away": away,
        "normalized_home": normalized_team_name(home),
        "normalized_away": normalized_team_name(away),
        "home_aliases": sorted(wanted_home),
        "away_aliases": sorted(wanted_away),
        "exact_matches": len(exact),
        "womens_marker_fallback_matches": len(womens_fallback),
        "near_candidates": near[:5],
    }
    if len(exact) != 1:
        diagnostic["result"] = "REJECTED_NO_EXACT_MATCH" if not exact else "REJECTED_AMBIGUOUS"
        log_superbet_diagnostic(diagnostic)
        return None

    selected = exact[0]
    diagnostic.update({
        "result": "EXACT_MATCH_WITH_SAFE_ALIASES",
        "superbet_event_id": str(selected.get("event_id")),
        "superbet_event_name": selected.get("text"),
        "superbet_url": selected.get("url"),
    })
    log_superbet_diagnostic(diagnostic)
    return selected



def superbet_event_detail(event_id, probe_subscription=True):
    """Fetch event markets; optional legacy subscription probing is disabled for BTTS speed."""
    base = "https://production-superbet-offer-pl.freetls.fastly.net"
    headers = {
        **HEADERS,
        "Origin": "https://superbet.pl",
        "Referer": "https://superbet.pl/",
        "Accept": "application/json, text/plain, */*",
        "Cache-Control": "no-cache, no-store, max-age=0",
        "Pragma": "no-cache",
    }

    def request(identifier):
        response = requests.get(
            f"{base}/v2/pl-PL/events/{identifier}",
            params={"_": str(datetime.now(timezone.utc).timestamp())},
            headers=headers,
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
        records = payload.get("data", []) if isinstance(payload, dict) else []
        if isinstance(records, dict):
            records = [records]
        return records[0] if records and isinstance(records[0], dict) else {}

    detail = request(event_id)
    if not detail:
        return {}
    # Calendar responses may contain an empty/metadata-only odds dict.
    # Retry by offerId unless actual market collections contain entries.
    def has_real_market_rows(value):
        if not isinstance(value, dict):
            return False
        for key in ("markets", "marketGroups", "market_groups", "market_groups_list"):
            rows = value.get(key)
            if isinstance(rows, list) and rows:
                return True
            if isinstance(rows, dict) and rows:
                return True
        # The actual Superbet v2 event detail exposes priced selections directly
        # in odds[] (marketName, name, info, price, status).
        odds_rows = value.get("odds")
        if isinstance(odds_rows, list) and any(
            isinstance(row, dict) and row.get("price") not in (None, "")
            and row.get("marketName") not in (None, "")
            for row in odds_rows
        ):
            return True
        # Do not treat metadata-only odds dictionaries as actual market rows.
        for key in ("oddsResults", "odds_results", "selections", "outcomes"):
            rows = value.get(key)
            if isinstance(rows, list) and rows and all(isinstance(row, dict) for row in rows):
                if any(any(k in row for k in ("price", "oddValue", "oddsValue", "odds")) for row in rows):
                    return True
        return False

    offer_id = detail.get("offerId") or detail.get("offer_id")
    if offer_id and str(offer_id) != str(event_id) and not has_real_market_rows(detail):
        try:
            offer_detail = request(offer_id)
            if offer_detail and has_real_market_rows(offer_detail):
                return offer_detail
            print(
                f"Superbet offerId fallback {offer_id}: odpowiedź bez właściwych rynków "
                f"(keys={list(offer_detail.keys()) if isinstance(offer_detail, dict) else []})",
                flush=True,
            )
        except requests.RequestException as exc:
            print(f"Superbet offerId fallback {offer_id}: {type(exc).__name__}: {exc}", flush=True)

    # Probe observed subscription routes once per run; only accept actual markets.
    global _SUPERBET_OFFSIDES_ENDPOINT_PROBED
    try:
        probed = _SUPERBET_OFFSIDES_ENDPOINT_PROBED
    except NameError:
        _SUPERBET_OFFSIDES_ENDPOINT_PROBED = False
        probed = False
    if probe_subscription and not has_real_market_rows(detail) and not probed:
        _SUPERBET_OFFSIDES_ENDPOINT_PROBED = True
        candidates = (
            f"{base}/subscription/v2/pl-PL/events/{event_id}",
            f"{base}/v3/subscription/pl-PL/events/{event_id}",
            f"{base}/v2/pl-PL/events/{event_id}/markets",
            f"{base}/v2/pl-PL/events/{event_id}/odds",
            f"{base}/v3/pl-PL/events/{event_id}",
        )
        for url in candidates:
            try:
                response = requests.get(url, headers=headers, timeout=12)
                status = response.status_code
                try:
                    payload = response.json() if response.ok else {}
                except ValueError:
                    payload = {}
                rows = payload.get("data", payload) if isinstance(payload, dict) else payload
                if isinstance(rows, list):
                    rows = rows[0] if rows and isinstance(rows[0], dict) else {}
                if isinstance(rows, dict) and has_real_market_rows(rows):
                    print(f"SPALONE FT API: znaleziono odpowiedź z rynkami pod {url}", flush=True)
                    return rows
                print(
                    f"SPALONE FT API PROBE: {url.rsplit('/', 2)[-2:]}, HTTP {status}, "
                    f"keys={list(rows.keys())[:12] if isinstance(rows, dict) else type(rows).__name__}",
                    flush=True,
                )
            except requests.RequestException as exc:
                print(f"SPALONE FT API PROBE: {url.rsplit('/', 2)[-2:]}, {type(exc).__name__}", flush=True)
    return detail


def extract_superbet_live_over_odds(event_detail, market, min_line, min_odds=1.0):
    """Choose the lowest currently open match-total Over line in the accepted odds band."""
    def normalize_market_text(value):
        # Polish ł/Ł does not decompose under NFKD; transliterate it before
        # ASCII normalization so "cały mecz" is recognized as "caly mecz".
        value = str(value or "").replace("ł", "l").replace("Ł", "L")
        value = unicodedata.normalize("NFKD", value)
        value = value.encode("ascii", "ignore").decode("ascii").lower()
        value = re.sub(r"(?<=\d),(?=\d)", ".", value)
        value = re.sub(r"[^a-z0-9.]+", " ", value)
        return re.sub(r"\s+", " ", value).strip()

    odds_list = []

    def collect_price_rows(node, inherited_market=""):
        if isinstance(node, list):
            for child in node:
                collect_price_rows(child, inherited_market)
            return
        if not isinstance(node, dict):
            return
        market_keys = (
            "marketName", "market_name", "marketGroupName", "market_group_name",
            "marketTitle", "market_title", "market", "marketGroup", "market_group", "title",
        )
        local_parts = [
            node.get(key) for key in market_keys
            if node.get(key) not in (None, "") and not isinstance(node.get(key), (dict, list))
        ]
        local_market = " ".join(str(x) for x in local_parts)
        combined_market = " ".join(x for x in (inherited_market, local_market) if x).strip()
        has_price = any(node.get(key) not in (None, "") for key in (
            "price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec"
        ))
        has_selection = any(node.get(key) not in (None, "") for key in (
            "name", "selectionName", "selection_name", "oddName",
            "outcomeName", "label", "displayName"
        ))
        if has_price and has_selection:
            row = dict(node)
            row["_parentMarketText"] = inherited_market
            odds_list.append(row)
        for child in node.values():
            if isinstance(child, (dict, list)):
                collect_price_rows(child, combined_market)

    collect_price_rows(event_detail)
    if not odds_list:
        return None

    total_market_names = {
        "liczba goli", "suma goli", "total goals", "goals total",
        "total goal", "goal line", "gole", "suma bramek",
    }
    first_half_markers = (
        "1 pol", "pierwsza polowa", "1st half", "first half", "half time", "ht",
    )
    second_half_markers = ("2 pol", "druga polowa", "2nd half", "second half")
    extra_time_markers = ("dogryw", "extra time", "overtime", "penalty shoot")
    phase_patterns = (
        r"\b(?:first half|1st half|pierwsza polowa|1 pol(?:owa)?)\b",
        r"\b(?:second half|2nd half|druga polowa|2 pol(?:owa)?)\b",
        r"\b(?:half time|ht|full time|ft|caly mecz|full match|whole match)\b",
    )
    candidates = []

    for odd in odds_list:
        status_value = first(odd, "status", "oddStatus", "state", default=None)
        status = str(status_value).strip().lower() if status_value is not None else ""
        # Superbet status "block" means the outcome is blocked, even if a
        # numeric price remains in the payload. Never publish blocked prices.
        if status not in {"active", "opened", "open", "1", "true"}:
            continue

        market_parts = [
            first(odd, key)
            for key in (
                "marketName", "market_name", "marketGroupName", "market_group_name",
                "marketTitle", "market_title", "market", "marketGroup", "market_group",
            )
            if first(odd, key) not in (None, "")
        ]
        if odd.get("_parentMarketText"):
            market_parts.append(odd["_parentMarketText"])
        market_text = normalize_market_text(" ".join(str(x) for x in market_parts))
        if not market_text or any(token in market_text for token in extra_time_markers):
            continue

        # Reject markets whose settlement is limited to a specific minute.
        # Example seen in Superbet: "Liczba goli - do X minuty".
        # Such a quote is not a full-time total, even if it appears in the
        # generic goals market group and the caller requests FT.
        time_limited_market = re.search(
            r"\b(?:do\s+(?:x|\d+)\s*(?:minuta|minuty|minut|min)|"
            r"(?:until|up to|by)\s+(?:the\s+)?(?:\d+|x)\s*(?:st|nd|rd|th)?\s*minute)\b",
            market_text,
        )
        if time_limited_market:
            continue

        is_first_half = any(token in market_text for token in first_half_markers)
        is_second_half = any(token in market_text for token in second_half_markers)
        if market == "HT":
            if not is_first_half or is_second_half:
                continue
        elif market == "FT":
            # Superbet's live event endpoint exposes the standard full-match
            # total-goals market simply as "Liczba goli" (without an FT suffix).
            # Accept only an exact standard total-market label OR an explicit
            # full-match label. Minute-limited markets are rejected above;
            # half-time/second-half and extra-time markets remain rejected.
            explicit_full_match = re.search(
                r"\b(?:caly mecz|pelny mecz|full match|whole match|full time|ft)\b",
                market_text,
            )
            standard_match_total = market_text in total_market_names
            if is_first_half or is_second_half or not (explicit_full_match or standard_match_total):
                continue
        else:
            continue

        normalized_parts = []
        for part in market_parts:
            part_text = normalize_market_text(part)
            for pattern in phase_patterns:
                part_text = re.sub(pattern, " ", part_text)
            normalized_parts.append(re.sub(r"\s+", " ", part_text).strip(" -_:"))
        base_market_text = market_text
        for pattern in phase_patterns:
            base_market_text = re.sub(pattern, " ", base_market_text)
        base_market_text = re.sub(r"\s+", " ", base_market_text).strip(" -_:")
        recognized_total_market = (
            base_market_text in total_market_names
            or any(
                part in total_market_names
                or any(name in part for name in total_market_names)
                for part in normalized_parts
            )
        )
        if not recognized_total_market:
            continue

        selection_name = str(first(
            odd, "name", "selectionName", "selection_name", "oddName",
            "outcomeName", "label", "displayName", default=""
        )).strip()
        selection_text = normalize_market_text(selection_name)
        selection_match = re.search(
            r"\b(?:powyzej|over)\s*(\d+(?:[.,]\d+)?)\b", selection_text
        )
        if not selection_match:
            continue
        line = float(selection_match.group(1).replace(",", "."))
        if line < float(min_line) - 0.001:
            continue

        line_value = first(odd, "specialBetValue", "special_bet_value")
        specifiers = first(odd, "specifiers", "specifier")
        if line_value is None and isinstance(specifiers, dict):
            line_value = first(specifiers, "total", "goals", "line", "hcp")
        if line_value is not None:
            line_match = re.search(r"(\d+(?:[.,]\d+)?)", str(line_value))
            if not line_match:
                continue
            structured_line = float(line_match.group(1).replace(",", "."))
            if abs(structured_line - line) > 0.001:
                continue

        # Do not silently choose one price field if the Superbet payload
        # exposes conflicting aliases. A disagreement makes this quote unsafe.
        price_values = []
        invalid_price_field = False
        for price_key in ("price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec"):
            raw_value = odd.get(price_key)
            if raw_value in (None, ""):
                continue
            try:
                parsed_value = float(str(raw_value).replace(",", "."))
            except (TypeError, ValueError):
                invalid_price_field = True
                break
            if parsed_value <= 1.0 or parsed_value > 1000:
                invalid_price_field = True
                break
            price_values.append(parsed_value)
        if invalid_price_field or not price_values:
            continue
        if max(price_values) - min(price_values) > 0.005:
            print(
                "Superbet: sprzeczne pola kursu dla "
                f"Over {line:.1f} {market}: {price_values}; odrzucam ofertę.",
                flush=True,
            )
            continue
        price = price_values[0]
        # Skip short prices and continue to the next higher valid Over line.
        if price < float(min_odds):
            continue

        candidates.append({
            "odds": price,
            "source": "Superbet",
            "market": " ".join(str(x) for x in market_parts),
            "line": line,
            "updated_at": first(odd.get("extra", {}), "feedPlatformTimestamp", "feedOriginTimestamp"),
        })

    # Collapse exact duplicate rows. If the feed reports conflicting prices
    # for one line, discard that line instead of guessing which quote is live.
    by_line = {}
    for item in candidates:
        by_line.setdefault(item["line"], set()).add(item["odds"])
    valid_lines = [
        line for line, prices in by_line.items()
        if len(prices) == 1
    ]
    if not valid_lines:
        status_counts = {}
        for item in odds_list:
            status = str(first(item, "status", "oddStatus", "state", default="missing")).lower()
            status_counts[status] = status_counts.get(status, 0) + 1
        sample = [
            {
                "status": first(item, "status", "oddStatus", "state"),
                "market": first(item, "marketName", "market_name", "marketGroupName", "market_group_name", "market", "marketGroup"),
                "name": first(item, "name", "selectionName", "selection_name", "oddName"),
                "price": first(item, "price", "odds", "oddValue", "odds_dec"),
            }
            for item in odds_list[:16] if isinstance(item, dict)
        ]
        print(
            f"Superbet: brak otwartego Over {market} od linii {float(min_line):.1f}; "
            f"statusy={status_counts}; próbka={json.dumps(sample, ensure_ascii=False)}",
            flush=True,
        )
        return None

    chosen_line = min(valid_lines)
    chosen_price = next(
        item for item in candidates
        if item["line"] == chosen_line
    )
    print(
        f"Superbet: wybrano rzeczywisty rynek {market} Over {chosen_line:.1f} "
        f"po kursie {chosen_price['odds']:.2f} (dostępne linie: {sorted(valid_lines)})",
        flush=True,
    )
    return chosen_price

def superbet_goal_market_url(url):
    """Open the event with Superbet's goal-count market group selected."""
    if not url:
        return None
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    # marketGroup=103 comes from the Superbet event URL supplied by the user.
    # It opens the "Liczba goli" market group, not a preselected bet.
    query["marketGroup"] = "103"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def superbet_btts_first_half_url(url):
    """Open the event directly in Superbet's BTTS first-half market group."""
    if not url:
        return None
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    # Parameters copied from the user's working Superbet BTTS 1st-half link.
    query["t"] = "offer-prematch-102"
    query["mdt"] = "o"
    query["marketGroup"] = "78"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def superbet_btts_full_time_url(url, quote=None):
    """Build a clean Superbet event link for BTTS FT without forcing a market tab.

    Superbet's event page exposes the available full-match BTTS prices when
    opened without a marketGroup override. IDs copied from the odds payload
    are not reliable URL market-group IDs and can lead to an empty "no odds"
    tab, so deliberately remove any inherited marketGroup parameter.
    """
    if not url:
        return None
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["t"] = "offer-prematch-102"
    query["mdt"] = "o"
    query.pop("marketGroup", None)
    result = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    print("Superbet BTTS FT: link do wydarzenia bez wymuszonego marketGroup.", flush=True)
    return result


def find_superbet_match_url(home, away, events):
    """Return only an unambiguous official event URL matching both teams."""
    candidates = []
    wanted_home = normalized_team_name(home)
    wanted_away = normalized_team_name(away)
    for event in events:
        href = str(event.get("url") or "")
        text_value = str(event.get("text") or "")
        if "/kursy/pilka-nozna/" not in href:
            continue
        slug = href.split("/kursy/pilka-nozna/", 1)[-1].strip("/").rsplit("-", 1)[0]
        if "-vs-" in slug:
            left, right = slug.split("-vs-", 1)
            left = left.replace("-", " ")
            right = right.replace("-", " ")
            direct = min(team_name_similarity(home, left), team_name_similarity(away, right))
            reverse = min(team_name_similarity(home, right), team_name_similarity(away, left))
            score = max(direct, reverse)
        else:
            # Fallback to visible event text only when both team names are clearly present.
            normalized_text = normalized_team_name(text_value)
            home_hit = wanted_home and wanted_home in normalized_text
            away_hit = wanted_away and wanted_away in normalized_text
            score = 0.90 if home_hit and away_hit else 0.0
        if score >= 0.78:
            candidates.append((score, f"https://superbet.pl{href}" if href.startswith("/") else href))
    candidates.sort(key=lambda item: item[0], reverse=True)
    if not candidates:
        return None
    if len(candidates) > 1 and candidates[0][0] - candidates[1][0] < 0.05:
        print(f"Superbet: niejednoznaczny link dla {home} - {away}; nie wysyłam linku", flush=True)
        return None
    return superbet_goal_market_url(candidates[0][1])


def find_moviodds_match(home, away, odds_matches):
    """Match both teams in either orientation, allowing common provider name variants."""
    candidates = []
    diagnostics = []
    for item in odds_matches:
        odds_home = first(item, "home", "home_team", "home_name", default="")
        odds_away = first(item, "away", "away_team", "away_name", default="")
        direct_home = team_name_similarity(home, odds_home)
        direct_away = team_name_similarity(away, odds_away)
        reverse_home = team_name_similarity(home, odds_away)
        reverse_away = team_name_similarity(away, odds_home)
        direct = min(direct_home, direct_away)
        reverse = min(reverse_home, reverse_away)
        best = max(direct, reverse)
        total = max(direct_home + direct_away, reverse_home + reverse_away)
        diagnostics.append((best, total, str(odds_home), str(odds_away)))
        # Providers often shorten club names or omit city/club prefixes.
        # Require both teams to match reasonably well to avoid wrong fixtures.
        if (direct >= 0.65 and direct_home + direct_away >= 1.55) or (
            reverse >= 0.65 and reverse_home + reverse_away >= 1.55
        ):
            candidates.append((best + total * 0.05, item))
    if not candidates:
        diagnostics.sort(reverse=True)
        if diagnostics:
            print(
                f"MoviOdds: brak dopasowania dla {home} - {away}; "
                f"najbliższe: {diagnostics[:3]}",
                flush=True,
            )
        return None
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    if len(candidates) > 1 and candidates[0][0] - candidates[1][0] < 0.035:
        print(
            f"MoviOdds: niejednoznaczne dopasowanie dla {home} - {away}; "
            f"wyniki={[(round(score, 3), first(item, 'home'), first(item, 'away')) for score, item in candidates[:3]]}",
            flush=True,
        )
        return None
    return candidates[0][1]


def parse_odds_line(quote):
    value = first(quote, "line", "handicap")
    if value is not None:
        match = re.search(r"\d+(?:[.,]\d+)?", str(value))
        if match:
            return float(match.group().replace(",", "."))
    label = str(first(quote, "label", "name", default=""))
    match = re.search(r"(?:over|under)\s*(\d+(?:[.,]\d+)?)", label, re.I)
    return float(match.group(1).replace(",", ".")) if match else None


def extract_live_over_odds(odds_match, market, target_line):
    """Return an active Bet365 in-play Over price for the requested period/line."""
    quotes = odds_match.get("quotes", [])
    if not isinstance(quotes, list):
        return None
    for quote in quotes:
        if not isinstance(quote, dict):
            continue
        if str(quote.get("phase", "")).lower() != "inplay":
            continue
        if quote.get("suspended") is True or quote.get("suspended") == 1:
            continue
        group_name = str(first(quote, "group_name", "market", default="")).strip().lower()
        if market == "HT":
            allowed = group_name.startswith(("1st half goal line", "first half goal line"))
        else:
            # Bet365's in-play full-time market is "Goal Line (current score)".
            allowed = group_name.startswith("goal line") and not group_name.startswith("1st half")
        if not allowed:
            continue
        side = str(first(quote, "side", default="")).strip().lower()
        label = str(first(quote, "label", "name", default="")).strip().lower()
        # MoviOdds documents totals sides as O/U (some feeds use Over/Under).
        if side not in {"o", "over"} and not label.startswith("over"):
            continue
        line = parse_odds_line(quote)
        if line is None or abs(line - target_line) > 0.01:
            continue
        group_status = odds_match.get("group_status", {})
        if isinstance(group_status, dict):
            status = group_status.get(str(quote.get("group_id")), {})
            if isinstance(status, dict) and status.get("stale") is True:
                continue
        try:
            odds = float(quote.get("odds_dec"))
        except (TypeError, ValueError):
            continue
        if odds <= 1.0:
            continue
        return {
            "odds": odds,
            "source": "Bet365",
            "market": first(quote, "group_name", default="Goal Line"),
            "line": line,
            "updated_at": quote.get("ts"),
        }
    return None


def first(obj, *keys, default=None):
    if not isinstance(obj, dict):
        return default
    for key in keys:
        value = obj.get(key)
        if value is not None and value != "":
            return value
    return default


def as_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        match = re.search(r"-?\d+", value)
        return int(match.group()) if match else None
    return None


def as_float(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:[.,]\d+)?", value)
        return float(match.group().replace(",", ".")) if match else None
    return None

def unwrap_match(payload):
    if not isinstance(payload, dict):
        return {}
    for key in ("match", "data", "event"):
        candidate = payload.get(key)
        if isinstance(candidate, dict):
            # Some envelopes contain another nested match object.
            nested = candidate.get("match")
            return nested if isinstance(nested, dict) else candidate
    return payload


def extract_matches(payload):
    if not isinstance(payload, dict):
        return []
    for key in ("matches", "fixtures", "events", "data", "results"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            for nested in ("matches", "fixtures", "events", "data"):
                if isinstance(value.get(nested), list):
                    return value[nested]
    return []


def teams(match):
    home = first(match, "home", "home_team", "homeTeam", "team_home", "localteam", default="Gospodarze")
    away = first(match, "away", "away_team", "awayTeam", "team_away", "visitorteam", default="Goście")
    if isinstance(home, dict):
        home = first(home, "name", "short_name", "title", default="Gospodarze")
    if isinstance(away, dict):
        away = first(away, "name", "short_name", "title", default="Goście")
    return str(home), str(away)


def parse_minute(match):
    """
    Zwraca minutę tylko wtedy, gdy feed podaje wiarygodny zegar lub
    jednoznaczny status przerwy. Nie szacuje minuty z kickoffu:
    taki szacunek potrafi zamienić przerwę w błędne 60'.
    """
    if not isinstance(match, dict):
        return None

    phase_keys = (
        "status", "state", "match_status", "status_text",
        "fixture_status", "period", "phase", "elapsed_time",
        "current_period", "period_name", "match_period",
        "periodName", "currentPeriod",
    )
    phase_parts = []
    for key in phase_keys:
        value = match.get(key)
        if isinstance(value, dict):
            value = first(
                value, "short", "long", "name", "description",
                "label", "status", "period", "value", default=""
            )
        if value is not None:
            phase_parts.append(str(value))

    normalized_phase = re.sub(
        r"[_-]+", " ", " ".join(phase_parts).strip().lower()
    )
    normalized_phase = re.sub(r"\s+", " ", normalized_phase)

    # Status przerwy ma bezwarunkowe pierwszeństwo przed polami liczbowymi.
    halftime_patterns = (
        r"\bhalf\s*time\b",
        r"\bhalftime\b",
        r"\binterval\b",
        r"\bprzerwa\b",
        r"\bbreak\b",
        r"\bht\b",
    )
    if any(re.search(pattern, normalized_phase) for pattern in halftime_patterns):
        stoppage = re.search(r"45\s*\+\s*(\d+)", normalized_phase)
        return 45 + int(stoppage.group(1)) if stoppage else 45

    # Jawne pole zegara ma pierwszeństwo przed tekstem statusu.
    minute = as_int(first(
        match, "minute", "live_minute", "elapsed", "time_elapsed",
        "current_minute", "elapsed_minute", "currentMinute"
    ))
    if minute is not None and 0 <= minute <= 130:
        return minute

    # Tekst zegara, np. 32', 45+2' albo 67′.
    clock_values = [
        first(match, "status_text", "elapsed_time", "clock", "time", default=""),
        first(match, "status", "state", "match_status", default=""),
    ]
    for value in clock_values:
        if isinstance(value, dict):
            value = first(value, "short", "long", "name", "description", default="")
        match_minute = re.search(
            r"(\d{1,3})(?:\s*\+\s*(\d+))?\s*['′’]",
            str(value)
        )
        if match_minute:
            base = int(match_minute.group(1))
            added = int(match_minute.group(2) or 0)
            return base + added

    # Brak wiarygodnego zegara = brak typu. Nie wyliczamy minuty z kickoffu,
    # bo opóźnienia, przerwa i doliczony czas powodują fałszywe wartości.
    return None


def score_from_value(value):
    """Parse a home-away score pair, ignoring penalty suffixes."""
    if isinstance(value, dict):
        h = as_int(first(value, "home", "home_score", "homeScore"))
        a = as_int(first(value, "away", "away_score", "awayScore"))
        return (h, a) if h is not None and a is not None else (None, None)
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return as_int(value[0]), as_int(value[1])
    if isinstance(value, str):
        found = re.search(r"(?<!\d)(\d+)\s*[-:]\s*(\d+)(?!\d)", value)
        if found:
            return int(found.group(1)), int(found.group(2))
    return None, None


def extract_regulation_time_score(match):
    """Return 90-minute score only; never count extra-time or shootout goals."""
    for key in (
        "regulation_time_score", "regular_time_score", "ninety_minute_score",
        "score_90", "ft_90_score", "full_time_90_score", "regulation_score",
        "score_at_90", "score90",
    ):
        pair = score_from_value(match.get(key)) if isinstance(match, dict) else (None, None)
        if pair[0] is not None and pair[1] is not None:
            return pair

    status_values = []
    for key in ("status", "state", "match_status", "fixture_status", "status_text"):
        value = match.get(key) if isinstance(match, dict) else None
        if isinstance(value, dict):
            value = first(value, "short", "long", "name", "description", default="")
        if value is not None:
            status_values.append(str(value).lower())
    status = " ".join(status_values)
    beyond_regulation = bool(
        match.get("overtime") is True
        or re.search(r"\b(?:aet|pen|pens|penalties|shootout|shoot out|after extra time|after penalties|extra time|overtime)\b", status)
    )
    if beyond_regulation:
        first_half = second_half = None
        periods = match.get("periods") if isinstance(match, dict) else None
        for period in periods if isinstance(periods, list) else []:
            if not isinstance(period, dict):
                continue
            name = re.sub(r"[^a-z0-9]+", " ", str(period.get("name") or "").lower()).strip()
            pair = score_from_value(period.get("score") or period)
            if pair[0] is None or pair[1] is None:
                continue
            if name in {"1st half", "first half", "half 1", "1 half"}:
                first_half = pair
            elif name in {"2nd half", "second half", "half 2", "2 half"}:
                second_half = pair
        if first_half and second_half:
            return first_half[0] + second_half[0], first_half[1] + second_half[1]
        return None, None

    for key in ("final_score", "full_time_score", "ft_score", "score_ft", "score"):
        pair = score_from_value(match.get(key)) if isinstance(match, dict) else (None, None)
        if pair[0] is not None and pair[1] is not None:
            return pair
    home = as_int(first(match, "home_score", "homeScore", "goals_home"))
    away = as_int(first(match, "away_score", "awayScore", "goals_away"))
    return (home, away) if home is not None and away is not None else (None, None)


def score_and_minute(match):
    score = first(match, "score", "scores", "current_score", "final_score", default={})
    home_score = first(match, "home_score", "homeScore", "goals_home")
    away_score = first(match, "away_score", "awayScore", "goals_away")
    if isinstance(score, dict):
        home_score = home_score if home_score is not None else first(score, "home", "home_score", "homeScore")
        away_score = away_score if away_score is not None else first(score, "away", "away_score", "awayScore")
    elif isinstance(score, str):
        numbers = re.findall(r"\d+", score)
        if len(numbers) >= 2:
            home_score = home_score if home_score is not None else numbers[0]
            away_score = away_score if away_score is not None else numbers[1]
    status_parts = []
    for key in ("status", "state", "match_status", "status_text", "fixture_status"):
        value = match.get(key)
        if isinstance(value, dict):
            value = first(value, "short", "long", "name", "description", default="")
        if value is not None:
            status_parts.append(str(value))
    status = " ".join(status_parts).lower()
    return as_int(home_score), as_int(away_score), parse_minute(match), status


def slug_from_url(value):
    if not value:
        return ""
    # Fixture URL format: /football/match/<team-vs-team-slug>/<provider-id>/
    # The match-detail endpoint expects the team-vs-team slug, NOT the final ID.
    parts = [part for part in str(value).split("/") if part]
    if len(parts) >= 4 and parts[-3] == "match":
        return parts[-2]
    return parts[-1] if parts else ""


def id_from_url(value):
    if not value:
        return ""
    parts = [part for part in str(value).split("/") if part]
    if len(parts) >= 4 and parts[-3] == "match":
        return parts[-1]
    return ""


def match_identifier(match):
    keys = (
        "slug", "match_slug", "id", "fixture_id", "fixtureId", "game_id", "gameId",
        "event_id", "eventId", "match_id", "matchId", "uuid", "provider_id", "source_id",
    )
    value = first(match, *keys, default="")
    if value:
        return str(value)
    value = id_from_url(first(match, "url", "match_url", "link", default=""))
    if value:
        return value
    for container_key in ("match", "fixture", "event", "data"):
        nested = match.get(container_key)
        if isinstance(nested, dict):
            value = first(nested, *keys, default="")
            if value:
                return str(value)
            value = id_from_url(first(nested, "url", "match_url", "link", default=""))
            if value:
                return value
    return ""


def match_slug(match):
    value = first(match, "slug", "match_slug", default="")
    if value:
        return str(value)
    value = slug_from_url(first(match, "url", "match_url", "link", default=""))
    if value:
        return value
    for container_key in ("match", "fixture", "event", "data"):
        nested = match.get(container_key)
        if isinstance(nested, dict):
            value = first(nested, "slug", "match_slug", default="")
            if value:
                return str(value)
            value = slug_from_url(first(nested, "url", "match_url", "link", default=""))
            if value:
                return value
    return ""


def stat_number(value):
    if isinstance(value, dict):
        # Home/away values are summed when present.
        vals = [as_int(v) for v in value.values()]
        vals = [v for v in vals if v is not None]
        return sum(vals) if vals else None
    return as_int(value)


def live_match_metrics(match):
    """Extract confirmed live metrics and optional advanced attacking indicators."""
    stats = first(match, "statistics", "stats", "live_statistics", "match_statistics", default=None)
    if isinstance(stats, list):
        flattened = {}
        for item in stats:
            if not isinstance(item, dict):
                continue
            name = str(first(item, "name", "type", "key", "label", "stat_name", default="")).lower()
            value = first(item, "value", "total")
            if value is None and ("home" in item or "away" in item):
                value = {"home": item.get("home"), "away": item.get("away")}
            if name:
                flattened[name] = value
        stats = flattened
    if not isinstance(stats, dict) or not stats:
        return {}

    metrics = {
        "shots": None, "shots_on_target": None, "shots_off_target": None,
        "attacks": None, "dangerous_attacks": None, "xg": None,
        "big_chances": None, "shots_inside_box": None,
        "touches_in_box": None, "saves": None,
    }
    for key, value in stats.items():
        name = re.sub(r"[^a-z0-9]+", "_", str(key).lower()).strip("_")
        if isinstance(value, dict):
            home = as_float(first(value, "home", "home_value", "local"))
            away = as_float(first(value, "away", "away_value", "visitor"))
            total = home + away if home is not None and away is not None else as_float(first(value, "total", "value"))
        else:
            total = as_float(value)
        if total is None:
            continue

        if ("expected_goals" in name or name in ("xg", "expected_goal")):
            metrics["xg"] = total
        elif "big_chance" in name:
            metrics["big_chances"] = total
        elif ("shot" in name and ("inside_box" in name or "inside_penalty_area" in name or "in_box" in name)):
            metrics["shots_inside_box"] = total
        elif "touch" in name and ("opposition_box" in name or "penalty_area" in name or "in_box" in name):
            metrics["touches_in_box"] = total
        elif "save" in name:
            metrics["saves"] = total
        elif "shot" in name and ("on_target" in name or "ontarget" in name):
            metrics["shots_on_target"] = total
        elif "shot" in name and ("off_target" in name or "offtarget" in name):
            metrics["shots_off_target"] = total
        elif "shot" in name and ("total" in name or name in ("shots", "total_shots", "shots_total")):
            metrics["shots"] = total
        elif "dangerous" in name and "attack" in name:
            metrics["dangerous_attacks"] = total
        elif "attack" in name:
            metrics["attacks"] = total

    if metrics["shots"] is None and metrics["shots_on_target"] is not None and metrics["shots_off_target"] is not None:
        metrics["shots"] = metrics["shots_on_target"] + metrics["shots_off_target"]
    return metrics


def match_stats_look_promising(match, market):
    """
    Broad live-goal filter:
    - no mandatory shots-on-target requirement;
    - one independent attacking signal is enough;
    - use lower thresholds to avoid rejecting most live fixtures.
    Missing optional metrics are ignored because SportScore does not expose
    every statistic consistently for every competition.
    """
    m = live_match_metrics(match)
    if not m:
        return False, m, 0

    if market == "HT":
        thresholds = {
            "shots": 2,
            "dangerous_attacks": 8,
            "xg": 0.15,
            "big_chances": 1,
            "shots_inside_box": 1,
            "touches_in_box": 2,
        }
    else:
        thresholds = {
            "shots": 3,
            "dangerous_attacks": 12,
            "xg": 0.25,
            "big_chances": 1,
            "shots_inside_box": 1,
            "touches_in_box": 4,
        }

    signals = sum(
        1 for key, threshold in thresholds.items()
        if m.get(key) is not None and m[key] >= threshold
    )
    return signals >= 1, m, signals

def same_fixture_pick_exists(state, identifier, home, away, match_date, market, slug=None, competition=None):
    """
    Idempotency guard: a fixture + market is one pick, regardless of odds changes
    or small differences in provider IDs. Removing a Telegram message does not
    remove this record from the bot's persistent state.
    """
    wanted_home = normalized_team_name(home)
    wanted_away = normalized_team_name(away)
    wanted_id = str(identifier or "").strip().lower()

    for old in state.get("duplicate_guard", []):
        # A persisted pending record means the send was started. Treat it as
        # already claimed so a rerun cannot send the same fixture twice if the
        # process stopped after Telegram accepted the message but before the
        # final "sent" state was saved. Explicit failures remain retryable.
        if old.get("delivery_status", "sent") not in {"sent", "pending"}:
            continue
        if old.get("market") != market:
            continue
        old_id = str(old.get("id") or "").strip().lower()
        old_key = str(old.get("key") or "").strip().lower()
        # An identical provider fixture ID is always already claimed, even if
        # its metadata conflicts: fail closed instead of sending it twice.
        if wanted_id and (old_id == wanted_id or old_key.startswith(wanted_id + ":")):
            return True

        # For fuzzy team/date matching, require the same exact gender and age group.
        old_competition = old.get("league") or old.get("competition") or ""
        if not fixture_categories_compatible(
            old.get("home"), old.get("away"), old_competition,
            home, away, competition,
        ):
            continue

        # Provider IDs can change between list/detail scans. Match the fixture
        # by both team names as well, allowing a one-day timezone boundary.
        old_date = str(old.get("date") or "")
        try:
            day_gap = abs((datetime.fromisoformat(old_date).date() - datetime.fromisoformat(match_date).date()).days)
        except (TypeError, ValueError):
            day_gap = 99
        if day_gap > 1:
            continue
        old_slug = re.sub(r"[^a-z0-9]", "", str(old.get("slug") or "").lower())
        new_slug = re.sub(r"[^a-z0-9]", "", str(slug or "").lower())
        if old_slug and new_slug and old_slug == new_slug:
            return True

        old_home = old.get("home")
        old_away = old.get("away")
        direct_similarity = (
            team_name_similarity(old_home, home),
            team_name_similarity(old_away, away),
        )
        reverse_similarity = (
            team_name_similarity(old_home, away),
            team_name_similarity(old_away, home),
        )
        same_teams = (
            min(direct_similarity) >= 0.86
            or min(reverse_similarity) >= 0.86
        )
        if wanted_home and wanted_away and same_teams:
            return True

    return False



def telegram(message, reply_to_message_id=None, parse_mode=None):
    """Send Telegram messages; a requested reply must never fall back to a new post."""
    if not TELEGRAM_TOKEN or not CHAT_ID:
        raise RuntimeError("Missing GitHub Secrets: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": CHAT_ID, "text": message, "disable_web_page_preview": True}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_to_message_id is not None:
        try:
            reply_id = int(reply_to_message_id)
        except (TypeError, ValueError):
            raise RuntimeError("Brak prawidłowego ID oryginalnego typu; wynik nie zostanie wysłany osobno.")
        if reply_id <= 0:
            raise RuntimeError("Nieprawidłowe ID oryginalnego typu; wynik nie zostanie wysłany osobno.")
        payload["reply_to_message_id"] = reply_id
    response = requests.post(url, json=payload, timeout=20)
    if response.status_code >= 400:
        # Keep Telegram's diagnostic body: status-only HTTPError hid why
        # settlement replies were rejected (e.g. an invalid reply target).
        raise RuntimeError(
            f"Telegram API HTTP {response.status_code}: {response.text[:500]}"
        )
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result}")
    return result


def telegram_reply(message, reply_to_message_id):  # reply-only delivery; no standalone fallback
    """Send a settlement only as a reply to its original pick; never publish standalone."""
    if reply_to_message_id in (None, ""):
        raise RuntimeError("Brak ID wiadomości typu; nie można bezpiecznie powiązać rozliczenia.")
    try:
        reply_id = int(reply_to_message_id)
    except (TypeError, ValueError):
        raise RuntimeError("Nieprawidłowe ID wiadomości typu; rozliczenie pozostaje oczekujące.")
    if reply_id <= 0:
        raise RuntimeError("Nieprawidłowe ID wiadomości typu; rozliczenie pozostaje oczekujące.")
    # If Telegram says the original post is missing, let the error propagate.
    # The pick remains pending and can only be settled as a reply to its own post.
    return telegram(message, reply_to_message_id=reply_id)


# Settlement lookup supports both live detail and the finished-fixture archive.
def settlement_fixture_matches_pick(match, pick):
    """Reject stale/recycled slugs: team names AND scheduled calendar date must match."""
    if not isinstance(match, dict) or not isinstance(pick, dict):
        return False
    home, away = teams(match)
    result_competition = fixture_competition_label(match)
    pick_competition = pick.get("league") or pick.get("competition") or ""
    if not fixture_categories_compatible(
        home, away, result_competition,
        pick.get("home"), pick.get("away"), pick_competition,
    ):
        print(
            f"Settlement guard: niezgodna kategoria rozgrywek "
            f"{fixture_category_signature(home, away, result_competition)} != "
            f"{fixture_category_signature(pick.get('home'), pick.get('away'), pick_competition)}",
            flush=True,
        )
        return False
    direct = team_name_similarity(home, pick.get("home")) >= 0.86 and team_name_similarity(away, pick.get("away")) >= 0.86
    reverse = team_name_similarity(home, pick.get("away")) >= 0.86 and team_name_similarity(away, pick.get("home")) >= 0.86
    if not (direct or reverse):
        return False
    try:
        expected = datetime.fromisoformat(str(pick.get("kickoff_time") or pick.get("date")).replace("Z", "+00:00"))
        if expected.tzinfo is None:
            expected = expected.replace(tzinfo=TZ)
        expected_day = expected.astimezone(TZ).date()
    except (TypeError, ValueError):
        return False
    actual = kickoff_datetime(match)
    if actual is None:
        return False
    # Settlement must refer to this exact scheduled fixture, not another
    # meeting between the same teams on the previous/next day.
    if actual.astimezone(TZ).date() != expected_day:
        print(
            f"Settlement guard: odrzucono inną datę ({actual.astimezone(TZ).date()} != {expected_day})",
            flush=True,
        )
        return False
    if abs((actual - expected.astimezone(actual.tzinfo or TZ)).total_seconds()) > 3 * 60 * 60:
        print(
            f"Settlement guard: odrzucono inną godzinę ({actual} != {expected})",
            flush=True,
        )
        return False
    return True

def moviodds_get(path, params=None, timeout=90, max_attempts=5):
    """Read MoviOdds with bounded retries for temporary HTTP and network failures.

    Settlement lookups pass a smaller timeout/retry budget so one slow fixture
    cannot hold up the entire batch of pending picks.
    """
    retryable_statuses = {429, 500, 502, 503, 504}
    last_error = None
    max_attempts = max(1, int(max_attempts))
    for attempt in range(max_attempts):
        response = None
        try:
            if not MOVIODDS_API_KEY:
                raise RuntimeError("Brak sekretu MOVIODDS_API_KEY — dodaj darmowy klucz API MoviOdds w GitHub Secrets")
            response = requests.get(
                f"{MOVIODDS_API}{path}", params=params or {},
                headers={**HEADERS, "Accept-Encoding": "gzip", "X-API-Key": MOVIODDS_API_KEY}, timeout=timeout,
            )
            if response.status_code not in retryable_statuses:
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise RuntimeError(f"MoviOdds returned unexpected JSON for {path}")
                return payload
            last_error = requests.HTTPError(
                f"MoviOdds temporary HTTP {response.status_code} for {path}",
                response=response,
            )
            retry_after = response.headers.get("Retry-After")
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = exc
            retry_after = None
        if attempt < max_attempts - 1:
            try:
                requested_delay = float(retry_after) if retry_after else 0
            except (TypeError, ValueError):
                requested_delay = 0
            # Exponential backoff: 3, 6, 12, then 20 seconds (bounded).
            delay = min(20, 3 * (2 ** attempt))
            if requested_delay > 0:
                delay = min(30, max(delay, requested_delay))
            print(
                f"MoviOdds: próba {attempt + 1}/{max_attempts} nieudana "
                f"({type(last_error).__name__}); ponawiam za {delay}s.",
                flush=True,
            )
            time.sleep(delay)
    if last_error:
        raise last_error
    raise RuntimeError(f"MoviOdds unavailable for {path}")


def moviodds_finished_result(pick):
    """Fetch result for the exact Bet365 fixture ID stored with the pick."""
    fixture_id = str(pick.get("id") or "").strip()
    if not fixture_id:
        return {}
    # Keep each settlement lookup bounded: 2 attempts × 8s plus short backoff.
    # The scheduled workflow runs every 5 minutes, so long retries across several
    # pending fixtures previously made settlement appear frozen.
    payload = moviodds_get(
        "/results", {"sport": "soccer", "fi": fixture_id},
        timeout=8, max_attempts=2,
    )
    rows = payload.get("results", [])
    if isinstance(rows, dict):
        rows = [rows]
    for row in rows if isinstance(rows, list) else []:
        if str(row.get("fixture_id") or row.get("id") or "") != fixture_id:
            continue
        result = dict(row)
        result["id"] = fixture_id
        result["time"] = pick.get("kickoff_time")
        result["competition_name"] = row.get("league") or pick.get("league") or ""
        result["score"] = row.get("final_score") or ""
        return result
    return {}


def bsd_get(path, params=None, timeout=25):
    """Call the free BSD football API using the account token."""
    if not BSD_API_TOKEN:
        raise RuntimeError(
            "Brak sekretu BSD_API_TOKEN. Załóż bezpłatne konto BSD i dodaj token "
            "w GitHub Secrets."
        )
    response = requests.get(
        f"{BSD_API}/api/v2/{path.lstrip('/')}",
        params=params or {},
        headers={**HEADERS, "Authorization": f"Token {BSD_API_TOKEN}"},
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()
    if isinstance(payload, dict) and payload.get("error"):
        raise RuntimeError(f"BSD API zwróciło błąd: {payload}")
    return payload


def extract_bsd_btts_ft_quote(payload):
    """Read the free-plan consensus full-time BTTS YES price."""
    if not isinstance(payload, dict):
        return None
    odds_block = payload.get("odds") or {}
    try:
        odds = float(odds_block.get("btts_yes"))
    except (TypeError, ValueError):
        return None
    if odds < 1.50:
        return None
    return {
        "odds": odds,
        "market": "BTTS — Yes (FT)",
        "updated_at": payload.get("last_update_at"),
        "bookmaker": "Konsensus BSD (wielu bukmacherów)",
        "source": "BSD",
    }



def extract_moviodds_btts_ft_quote(match):
    """Legacy compatibility parser for historical unit tests only; not used for new picks."""
    candidates = []
    group_status = match.get("group_status") if isinstance(match.get("group_status"), dict) else {}
    for quote in match.get("quotes", []) or []:
        market = re.sub(r"[^a-z0-9]+", " ", str(quote.get("group_name") or "").lower()).strip()
        if market != "both teams to score":
            continue
        if quote.get("phase") not in (None, "", "prematch"):
            continue
        if quote.get("suspended") is True or quote.get("stale") is True:
            continue
        group_id = str(quote.get("group_id") or "")
        if group_id and isinstance(group_status.get(group_id), dict) and group_status[group_id].get("stale"):
            continue
        if str(quote.get("label") or "").strip().lower() not in {"yes", "tak"}:
            continue
        try:
            odds = float(quote.get("odds_dec"))
        except (TypeError, ValueError):
            continue
        if odds < 1.50:
            continue
        candidates.append({
            "odds": odds, "market": "Both Teams to Score — Yes",
            "group_id": group_id, "sel_id": str(quote.get("sel_id") or ""),
            "updated_at": quote.get("ts"),
        })
    if not candidates:
        return None
    if len({round(item["odds"], 3) for item in candidates}) != 1:
        return None
    if len({item["group_id"] for item in candidates}) != 1:
        return None
    return candidates[0]


def bsd_fixture_odds(fixture_id):
    payload = bsd_get(f"events/{fixture_id}/odds/", timeout=25)
    return extract_bsd_btts_ft_quote(payload)


def bsd_event_team_name(value):
    if isinstance(value, dict):
        return str(first(value, "name", "display_name", "short_name", default="") or "").strip()
    return str(value or "").strip()


def bsd_event_league_name(event):
    value = first(
        event, "league_name", "competition_name", "tournament_name",
        "competition", "league", "tournament", default=""
    )
    if isinstance(value, dict):
        value = first(value, "name", "display_name", "title", default="")
    return str(value or "").strip()


def is_israeli_btts_competition(competition="", event=None):
    """Exclude Israeli domestic competitions from BTTS FT, using league/country metadata."""
    label = unicodedata.normalize("NFKD", str(competition or "")).casefold()
    label = "".join(ch for ch in label if not unicodedata.combining(ch))
    compact = re.sub(r"[^a-z0-9]+", " ", label).strip()
    israel_terms = (
        "israel", "israeli", "izraelsk", "izraela", "israel league",
        "ligat haal", "ligat ha al", "liga leumit", "liga alef",
        "israel state cup", "israel cup", "toto cup",
    )
    if any(term in compact for term in israel_terms):
        return True

    # Also inspect explicit country metadata when the provider labels the league
    # without naming Israel (e.g. "Premier League").
    country_keys = {
        "country", "country_name", "countryname", "country_code",
        "countrycode", "region", "region_name", "nation",
    }
    queue = [event] if isinstance(event, dict) else []
    seen = set()
    while queue:
        node = queue.pop()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        for key, value in node.items():
            normalized_key = re.sub(r"[^a-z0-9]+", "_", str(key).casefold())
            if normalized_key in country_keys:
                if isinstance(value, dict):
                    value = first(value, "name", "title", "code", default="")
                country = unicodedata.normalize("NFKD", str(value or "")).casefold()
                country = "".join(ch for ch in country if not unicodedata.combining(ch))
                if country.strip() in {"israel", "il", "isr", "israeli"}:
                    return True
            if isinstance(value, dict):
                queue.append(value)
            elif isinstance(value, list):
                queue.extend(item for item in value if isinstance(item, dict))
    return False


def is_italian_btts_competition(competition="", event=None):
    """Exclude all Italian BTTS competitions except the men's Serie A top flight."""
    label = unicodedata.normalize("NFKD", str(competition or "")).casefold()
    label = "".join(ch for ch in label if not unicodedata.combining(ch))
    compact = re.sub(r"[^a-z0-9]+", " ", label).strip()

    country_keys = {
        "country", "country_name", "countryname", "country_code",
        "countrycode", "region", "region_name", "nation",
    }
    italy_metadata = False
    queue = [event] if isinstance(event, dict) else []
    seen = set()
    while queue:
        node = queue.pop()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        for key, value in node.items():
            normalized_key = re.sub(r"[^a-z0-9]+", "_", str(key).casefold())
            if normalized_key in country_keys:
                if isinstance(value, dict):
                    value = first(value, "name", "title", "code", default="")
                country = unicodedata.normalize("NFKD", str(value or "")).casefold()
                country = "".join(ch for ch in country if not unicodedata.combining(ch))
                if country.strip() in {"italy", "italia", "it", "ita", "italian"}:
                    italy_metadata = True
            if isinstance(value, dict):
                queue.append(value)
            elif isinstance(value, list):
                queue.extend(item for item in value if isinstance(item, dict))

    explicit_italy = any(term in compact for term in ("italy", "italia", "italian", "italiana"))
    if not (italy_metadata or explicit_italy):
        return False

    # Keep only Italy's senior men's Serie A. All other Italian competitions
    # (Serie B/C and lower, cups, youth and women's leagues) are excluded.
    serie_a_label = bool(re.search(r"\bserie\s*a\b", compact))
    if serie_a_label and not any(term in compact for term in ("women", "woman", "femminile", "femminili", "u19", "u20", "u21", "primavera")):
        return False
    return True



def is_jamaican_btts_competition(competition="", event=None):
    """Exclude Jamaican domestic competitions from BTTS FT."""
    label = unicodedata.normalize("NFKD", str(competition or "")).casefold()
    label = "".join(ch for ch in label if not unicodedata.combining(ch))
    compact = re.sub(r"[^a-z0-9]+", " ", label).strip()
    jamaica_terms = (
        "jamaica", "jamaican", "jam premier league", "jamaica premier league",
        "jamaica national premier league", "jamaica premier", "jamaica cup",
        "jamaica fa cup", "jamaica knockout",
    )
    if any(term in compact for term in jamaica_terms):
        return True

    country_keys = {
        "country", "country_name", "countryname", "country_code",
        "countrycode", "region", "region_name", "nation",
    }
    queue = [event] if isinstance(event, dict) else []
    seen = set()
    while queue:
        node = queue.pop()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        for key, value in node.items():
            normalized_key = re.sub(r"[^a-z0-9]+", "_", str(key).casefold())
            if normalized_key in country_keys:
                if isinstance(value, dict):
                    value = first(value, "name", "title", "code", default="")
                country = unicodedata.normalize("NFKD", str(value or "")).casefold()
                country = "".join(ch for ch in country if not unicodedata.combining(ch))
                if country.strip() in {"jamaica", "jamaican", "jm", "jam"}:
                    return True
            if isinstance(value, dict):
                queue.append(value)
            elif isinstance(value, list):
                queue.extend(item for item in value if isinstance(item, dict))
    return False


def is_south_african_btts_competition(competition="", event=None):
    """Exclude South African domestic competitions from BTTS FT."""
    label = unicodedata.normalize("NFKD", str(competition or "")).casefold()
    label = "".join(ch for ch in label if not unicodedata.combining(ch))
    compact = re.sub(r"[^a-z0-9]+", " ", label).strip()
    south_africa_terms = (
        "south africa", "south african", "rsa premier", "south africa premier",
        "south african premiership", "premier soccer league",
        "national first division", "motsepe foundation championship",
        "abc motsepe league", "nedbank cup", "mtn 8", "carling knockout",
        "south african cup", "south africa cup",
    )
    if any(term in compact for term in south_africa_terms):
        return True

    country_keys = {
        "country", "country_name", "countryname", "country_code",
        "countrycode", "region", "region_name", "nation",
    }
    queue = [event] if isinstance(event, dict) else []
    seen = set()
    while queue:
        node = queue.pop()
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        for key, value in node.items():
            normalized_key = re.sub(r"[^a-z0-9]+", "_", str(key).casefold())
            if normalized_key in country_keys:
                if isinstance(value, dict):
                    value = first(value, "name", "title", "code", default="")
                country = unicodedata.normalize("NFKD", str(value or "")).casefold()
                country = "".join(ch for ch in country if not unicodedata.combining(ch))
                if country.strip() in {"south africa", "za", "zaf", "rsa", "south african"}:
                    return True
            if isinstance(value, dict):
                queue.append(value)
            elif isinstance(value, list):
                queue.extend(item for item in value if isinstance(item, dict))
    return False


def btts_overnight_scan_date(current=None):
    """Return today's local calendar date for the all-day BTTS scan."""
    current = (current or now_local()).astimezone(TZ)
    return current.date()


def btts_is_overnight_kickoff(kickoff):
    """True only for kickoffs from 00:00 through 05:59 in Europe/Warsaw."""
    if isinstance(kickoff, str):
        try:
            kickoff = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
        except ValueError:
            return False
    if not isinstance(kickoff, datetime):
        return False
    if kickoff.tzinfo is None:
        kickoff = kickoff.replace(tzinfo=TZ)
    local = kickoff.astimezone(TZ)
    return 0 <= local.hour < 6


def bsd_btts_candidates(state, now=None, target_date=None):
    """Scan all BSD free-tier competitions and collect real consensus BTTS odds.

    BSD's free football plan covers 60+ competitions and 7,500 requests/day.
    Odds are consensus prices across the covered bookmakers, not a named book.
    """
    current = now or now_local()
    target_day = target_date or current.date()
    if isinstance(target_day, str):
        target_day = datetime.fromisoformat(target_day).date()

    cache = state.get("bsd_btts_cache") or {}
    cache_time = None
    try:
        cache_time = datetime.fromisoformat(
            str(cache.get("fetched_at") or "").replace("Z", "+00:00")
        )
        if cache_time.tzinfo is None:
            cache_time = cache_time.replace(tzinfo=TZ)
        cache_time = cache_time.astimezone(TZ)
    except (TypeError, ValueError):
        cache_time = None

    raw_candidates = cache.get("items") if (
        cache.get("date") == target_day.isoformat()
        and cache.get("window") == "all_day"
        and cache_time
        and (current.astimezone(TZ) - cache_time).total_seconds() < 2700
        and isinstance(cache.get("items"), list)
    ) else None

    if raw_candidates is None:
        params = {
            "date_from": target_day.isoformat(),
            "date_to": target_day.isoformat(),
            "status": "upcoming",
            "limit": 200,
            "offset": 0,
        }
        events = []
        while True:
            payload = bsd_get("events/", params, timeout=35)
            batch = payload.get("results") or [] if isinstance(payload, dict) else []
            events.extend(item for item in batch if isinstance(item, dict))
            if not isinstance(payload, dict) or not payload.get("next") or not batch:
                break
            params["offset"] += len(batch)
            if params["offset"] >= 2000:
                print("BSD: osiągnięto limit bezpieczeństwa 2000 meczów na skan.", flush=True)
                break

        events.sort(key=lambda item: str(item.get("event_date") or ""))
        raw_candidates = []
        checked_odds = 0
        for event in events:
            fixture_id = str(event.get("id") or event.get("event_id") or "").strip()
            home = bsd_event_team_name(first(event, "home_team", "home", default=""))
            away = bsd_event_team_name(first(event, "away_team", "away", default=""))
            kickoff = kickoff_datetime({
                "kickoff_time": first(event, "event_date", "kickoff_time", "date", default="")
            })
            if not fixture_id or not home or not away or not kickoff:
                continue
            kickoff_local = kickoff.astimezone(TZ)
            if (
                kickoff_local <= current.astimezone(TZ)
                or kickoff_local.date() != target_day
            ):
                continue
            try:
                quote = bsd_fixture_odds(fixture_id)
            except Exception as exc:
                print(
                    f"BSD BTTS {home} - {away}: {type(exc).__name__}: {exc}",
                    flush=True,
                )
                time.sleep(0.06)
                continue
            checked_odds += 1
            time.sleep(0.06)
            if not quote:
                continue
            raw_candidates.append({
                "id": fixture_id,
                "home": home,
                "away": away,
                "league": bsd_event_league_name(event),
                "kickoff": kickoff.isoformat(),
                "quote": quote,
                "url": "",
                "competition_category": "",
            })
            # BSD documents a 25 req/s burst cap; keep the bot comfortably below it.
            time.sleep(0.06)

        state["bsd_btts_cache"] = {
            "date": target_day.isoformat(),
            "window": "all_day",
            "fetched_at": current.astimezone(TZ).isoformat(),
            "items": raw_candidates,
            "fixture_count": len(events),
            "odds_calls": checked_odds,
        }
        save_state(state)
        print(
            f"BSD: {len(events)} meczów z 60+ darmowych rozgrywek, "
            f"{checked_odds} sprawdzonych rynków BTTS, "
            f"{len(raw_candidates)} kursów konsensusowych od 1.50 bez górnego limitu.",
            flush=True,
        )

    candidates = []
    for item in raw_candidates:
        try:
            kickoff = datetime.fromisoformat(str(item.get("kickoff")).replace("Z", "+00:00"))
            if kickoff.tzinfo is None:
                kickoff = kickoff.replace(tzinfo=TZ)
            kickoff = kickoff.astimezone(TZ)
        except (TypeError, ValueError):
            continue
        if (
            kickoff <= current
            or kickoff.date() != target_day
        ):
            continue
        home, away = item.get("home"), item.get("away")
        fixture_id = str(item.get("id") or "")
        league = str(item.get("league") or "")
        quote = item.get("quote") or {}
        if not fixture_id or not home or not away or not btts_prematch_odds_gate(quote):
            continue
        if same_fixture_pick_exists(
            state, fixture_id, home, away, kickoff.date().isoformat(),
            BTTS_FT_MARKET, competition=league,
        ):
            continue
        candidates.append({
            **item, "kickoff": kickoff, "quote": quote,
            "competition_category": fixture_category_signature(home, away, league),
        })
    candidates.sort(key=lambda item: (item["kickoff"], item["home"], item["away"]))
    print(f"BSD: kandydaci BTTS FT na {target_day}: {len(candidates)}", flush=True)
    return candidates

def sportscore_result_for_pick(pick):
    """Find one exact, confirmed finished fixture in SportScore's results archive.

    Search the pick's own fixture date even after midnight. This lets older
    unresolved BTTS FT picks be reconciled instead of being limited to today's
    fixtures; exact team/category/date/kickoff checks remain mandatory.
    """
    if not isinstance(pick, dict) or not pick_local_date(pick):
        return None

    kickoff = kickoff_datetime(pick)
    if kickoff is None:
        return None

    local_day = pick_local_date(pick)
    query_days = {
        local_day - timedelta(days=1),
        local_day,
        local_day + timedelta(days=1),
        kickoff.astimezone(timezone.utc).date(),
    }
    candidates = {}
    for day in sorted(query_days):
        try:
            cache_key = ("date", day.isoformat())
            if cache_key not in _SPORTSCORE_SETTLEMENT_CACHE:
                payload = api_get(
                    "/api/v1/fixtures/",
                    {"sport": "football", "date": day.isoformat(),
                     "status": "finished", "limit": 200},
                    timeout=15,
                )
                _SPORTSCORE_SETTLEMENT_CACHE[cache_key] = extract_matches(payload)
            for fixture in _SPORTSCORE_SETTLEMENT_CACHE[cache_key]:
                if not isinstance(fixture, dict):
                    continue
                if not settlement_fixture_matches_pick(fixture, pick):
                    continue
                if not confirmed_final_fixture(fixture):
                    continue
                identity = match_identifier(fixture) or (
                    f"{teams(fixture)[0]}:{teams(fixture)[1]}:{kickoff_datetime(fixture)}"
                )
                candidates[str(identity)] = fixture
        except Exception as exc:
            print(f"SportScore archive {day}: {type(exc).__name__}: {exc}", flush=True)

    # The daily archive is capped; query each team schedule if it did not
    # return an exact, unique fixture. The same date/team/final checks apply.
    if not candidates:
        def slugify(value):
            value = unicodedata.normalize("NFKD", str(value or "")).encode(
                "ascii", "ignore"
            ).decode().lower()
            return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value)).strip("-")

        for team_slug in dict.fromkeys((slugify(pick.get("home")), slugify(pick.get("away")))):
            if not team_slug:
                continue
            try:
                cache_key = ("team", team_slug)
                if cache_key not in _SPORTSCORE_SETTLEMENT_CACHE:
                    payload = api_get(
                        "/api/v1/team/",
                        {"sport": "football", "slug": team_slug, "limit": 50},
                        timeout=15,
                    )
                    _SPORTSCORE_SETTLEMENT_CACHE[cache_key] = extract_matches(payload)
                for fixture in _SPORTSCORE_SETTLEMENT_CACHE[cache_key]:
                    if not isinstance(fixture, dict):
                        continue
                    if not settlement_fixture_matches_pick(fixture, pick):
                        continue
                    if not confirmed_final_fixture(fixture):
                        continue
                    identity = match_identifier(fixture) or (
                        f"{teams(fixture)[0]}:{teams(fixture)[1]}:{kickoff_datetime(fixture)}"
                    )
                    candidates[str(identity)] = fixture
            except Exception as exc:
                print(f"SportScore team archive {team_slug}: {type(exc).__name__}: {exc}", flush=True)

    if len(candidates) == 1:
        fixture = next(iter(candidates.values()))
        home, away = teams(fixture)
        print(f"SportScore: dokładny, zakończony mecz {home} - {away}; weryfikuję wynik po 90 minutach.", flush=True)
        return fixture
    if len(candidates) > 1:
        print(f"SportScore: kilka pasujących rekordów dla {pick.get('home')} - {pick.get('away')}; nie rozliczam automatycznie.", flush=True)
    return None


def match_detail(slug, pick=None):
    """
    Fetch match detail and search finished fixtures. The daily archive is
    capped at 200 rows, so also query the documented team filter to find
    fixtures that fall outside the first 200 results.
    """
    live_detail = {}
    if pick and pick.get("odds_source") == "Bet365 / MoviOdds":
        try:
            result = moviodds_finished_result(pick)
            # Accept provider final-state variants (FT/ended/completed), but
            # require a complete score and exact fixture match before settlement.
            if result and confirmed_final_fixture(result):
                if settlement_fixture_matches_pick(result, pick):
                    return result
                print(f"MoviOdds: wynik odrzucony — niezgodny mecz/kategoria {pick.get('key')}.", flush=True)
            else:
                print(
                    f"MoviOdds: brak potwierdzonego FT dla {pick.get('key')}; "
                    "sprawdzam dalej Open Matchday/live detail zamiast kończyć próbę.",
                    flush=True,
                )
        except Exception as exc:
            print(f"MoviOdds result error {pick.get('id')}: {type(exc).__name__}: {exc}; próbuję źródła zapasowego.", flush=True)
        # Do not return here: use the same exact-match Open Matchday fallback
        # below so one temporarily missing provider result cannot block settlement.
    if slug:
        # BTTS FT settlement needs one fast, exact live lookup; the legacy
        # widget fallback and broad archive search must not hold up new picks.
        endpoints = ("/api/v1/match/",) if pick and pick.get("market") == BTTS_FT_MARKET else (
            "/api/v1/match/", "/api/widget/match/"
        )
        for endpoint in endpoints:
            try:
                detail = unwrap_match(api_get(
                    endpoint, {"sport": "football", "slug": slug},
                    timeout=8 if pick and pick.get("market") == BTTS_FT_MARKET else 20,
                ))
                if detail and first(detail, "home", "away", "status", "home_score", "score") is not None:
                    if pick and not settlement_fixture_matches_pick(detail, pick):
                        dh, da = teams(detail)
                        print(f"ODRZUCAM STARY/NIEZGODNY DETAIL slug={slug}: {dh} - {da}, data={kickoff_datetime(detail)}; oczekiwano {pick.get('home')} - {pick.get('away')} {pick.get('kickoff_time')}", flush=True)
                        continue
                    if confirmed_final_fixture(detail):
                        return detail
                    if not live_detail or (
                        score_and_minute(detail)[0] is not None
                        and score_and_minute(detail)[1] is not None
                    ):
                        live_detail = detail
            except Exception as exc:
                print(f"Match detail {endpoint} niedostępny dla {slug}: {type(exc).__name__}: {exc}", flush=True)

    if pick and pick.get("market") == BTTS_FT_MARKET:
        # Primary source: SportScore. This path is strictly limited to today's
        # Warsaw-local fixtures; settle_picks also enforces the same date.
        result = sportscore_result_for_pick(pick)
        if result:
            return result

        # Fallback: Open Matchday, only when SportScore has no unique exact FT.
        result = open_matchday_result_for_pick(pick)
        if result:
            print(f"Open Matchday fallback: wynik FT {result['home']} - {result['away']} {result['home_score']}-{result['away_score']}", flush=True)
            return result
        if live_detail:
            print(
                f"BTTS FT: mecz {pick.get('home')} - {pick.get('away')} nadal bez potwierdzonego FT; "
                "zostawiam nierozliczony i ponowię sprawdzenie.",
                flush=True,
            )
            return live_detail
        print(
            f"BTTS FT: brak potwierdzonego wyniku FT dla {pick.get('home')} - {pick.get('away')}; "
            "ponowię sprawdzenie przy następnym skanie.",
            flush=True,
        )
        return {}

    if pick:
        dates = []
        kickoff = pick.get("kickoff_time")
        if kickoff:
            try:
                kickoff_dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
                dates.append(kickoff_dt.astimezone(timezone.utc).date())
            except (TypeError, ValueError):
                pass
        try:
            local_day = datetime.fromisoformat(str(pick.get("date"))).date()
            dates.extend([local_day - timedelta(days=1), local_day, local_day + timedelta(days=1)])
        except (TypeError, ValueError):
            pass

        # Slug contains both team slugs: home-vs-away. Query each team separately
        # because a full day's archive may contain more than the 200-row cap.
        team_slugs = []
        if slug and "-vs-" in slug:
            team_slugs = [part for part in slug.split("-vs-", 1) if part]
        queries = [None] + team_slugs

        # Team schedule is another documented route to recent finished
        # fixtures and is not constrained by the daily 200-row archive cap.
        for team_slug in team_slugs:
            try:
                payload = api_get("/api/v1/team/", {
                    "sport": "football", "slug": team_slug, "limit": 50,
                })
                fixtures = extract_matches(payload)
                print(
                    f"Harmonogram drużyny {team_slug}: {len(fixtures)} rekordów",
                    flush=True,
                )
                for fixture in fixtures:
                    if not isinstance(fixture, dict):
                        continue
                    fixture_id = match_identifier(fixture) or id_from_url(
                        first(fixture, "url", "match_url", "link", default="")
                    )
                    if pick.get("id") and fixture_id and str(pick["id"]).lower() == fixture_id.lower():
                        if not settlement_fixture_matches_pick(fixture, pick):
                            fh, fa = teams(fixture)
                            print(f"ID pasuje, ale data/drużyny nie: {fh} - {fa}, data={kickoff_datetime(fixture)}; oczekiwano {pick.get('home')} - {pick.get('away')} {pick.get('kickoff_time')}", flush=True)
                            continue
                        if confirmed_final_fixture(fixture):
                            print(f"Harmonogram: potwierdzony zakończony mecz po ID {fixture_id}", flush=True)
                            return fixture
                        print(f"Harmonogram: ID {fixture_id} pasuje, ale mecz nie ma potwierdzonego statusu końcowego — pomijam.", flush=True)
                        continue
                    fh, fa = teams(fixture)
                    if (
                        normalized_team_name(fh) == normalized_team_name(pick.get("home"))
                        and normalized_team_name(fa) == normalized_team_name(pick.get("away"))
                    ) or (
                        normalized_team_name(fh) == normalized_team_name(pick.get("away"))
                        and normalized_team_name(fa) == normalized_team_name(pick.get("home"))
                    ):
                        if not settlement_fixture_matches_pick(fixture, pick):
                            print(
                                f"Harmonogram: odrzucam podobne drużyny z innej daty/godziny "
                                f"({kickoff_datetime(fixture)}; oczekiwano {pick.get('kickoff_time')}).",
                                flush=True,
                            )
                            continue
                        if confirmed_final_fixture(fixture):
                            print("Harmonogram: potwierdzony zakończony mecz po nazwach i dokładnym terminie", flush=True)
                            return fixture
                        print("Harmonogram: nazwy pasują, ale rekord nie jest potwierdzonym zakończonym meczem — pomijam.", flush=True)
            except Exception as exc:
                print(
                    f"Harmonogram drużyny {team_slug}: {type(exc).__name__}: {exc}",
                    flush=True,
                )

        for day in dict.fromkeys(dates):
            for team_slug in queries:
                params = {
                    "sport": "football", "date": day.isoformat(),
                    "status": "finished", "limit": 200,
                }
                if team_slug:
                    params["team"] = team_slug
                try:
                    payload = api_get("/api/v1/fixtures/", params)
                    fixtures = extract_matches(payload)
                    print(
                        f"Archiwum finished {day} team={team_slug or 'ALL'}: "
                        f"{len(fixtures)} rekordów dla {pick.get('home')} - {pick.get('away')}",
                        flush=True,
                    )
                    for fixture in fixtures:
                        if not isinstance(fixture, dict):
                            continue
                        fixture_id = match_identifier(fixture) or id_from_url(
                            first(fixture, "url", "match_url", "link", default="")
                        )
                        if pick.get("id") and fixture_id and str(pick["id"]).lower() == fixture_id.lower():
                            if confirmed_final_fixture(fixture):
                                print(f"Archiwum: potwierdzony zakończony mecz po ID {fixture_id}", flush=True)
                                return fixture
                            print(f"Archiwum: ID {fixture_id} bez potwierdzonego wyniku końcowego — pomijam.", flush=True)
                            continue
                        fh, fa = teams(fixture)
                        direct = (
                            normalized_team_name(fh) == normalized_team_name(pick.get("home"))
                            and normalized_team_name(fa) == normalized_team_name(pick.get("away"))
                        )
                        reverse = (
                            normalized_team_name(fh) == normalized_team_name(pick.get("away"))
                            and normalized_team_name(fa) == normalized_team_name(pick.get("home"))
                        )
                        if direct or reverse:
                            if not settlement_fixture_matches_pick(fixture, pick):
                                print("Archiwum: nazwy pasują, ale data meczu jest inna lub brak daty — pomijam.", flush=True)
                                continue
                            if confirmed_final_fixture(fixture):
                                print(
                                    f"Archiwum: potwierdzony zakończony mecz po nazwach drużyn "
                                    f"({'odwrócona kolejność' if reverse else 'zgodna kolejność'})",
                                    flush=True,
                                )
                                return fixture
                            print("Archiwum: pasujące nazwy, ale brak potwierdzonego statusu końcowego i wyniku — pomijam.", flush=True)
                except Exception as exc:
                    print(
                        f"Archiwum finished {day} team={team_slug or 'ALL'}: "
                        f"{type(exc).__name__}: {exc}",
                        flush=True,
                    )

    if live_detail:
        print("Archiwum nie zwróciło zakończonego meczu — używam szczegółów LIVE jako danych tymczasowych.", flush=True)
        return live_detail
    return {}

def current_live_matches():
    """
    Pobiera mecze piłkarskie LIVE z kilku wariantów feedu SportScore.
    Nie zakładamy, że parametr status=live jest obsługiwany przez każdy feed:
    jeśli pierwszy endpoint zwróci rekordy, ale filtr lokalny nie znajdzie LIVE,
    sprawdzamy także feed widgetowy i pełniejszą listę fixtures.
    """
    utc_day = datetime.now(timezone.utc).date().isoformat()
    sources = [
        # SportScore's documented fixtures endpoint requires a UTC date.
        ("fixtures/live", "/api/v1/fixtures/", {
            "sport": "football", "date": utc_day, "status": "live", "limit": 200
        }),
        # Public widget feed accepts at most 50 matches.
        ("widget/matches", "/api/widget/matches/", {
            "sport": "football", "limit": 50
        }),
        ("fixtures/all", "/api/v1/fixtures/", {
            "sport": "football", "date": utc_day, "limit": 200
        }),
    ]

    def is_live_fixture(match):
        if not isinstance(match, dict):
            return False

        status_parts = []
        for key in ("status", "state", "match_status", "fixture_status",
                    "status_text", "elapsed_time", "period", "phase"):
            value = match.get(key)
            if isinstance(value, dict):
                value = first(value, "short", "long", "name", "description",
                              "label", "elapsed", "minute", default="")
            if value is not None:
                status_parts.append(str(value))
        status_text = " ".join(status_parts).strip().lower()
        normalized = re.sub(r"[_-]+", " ", status_text)

        finished_tokens = (
            "finished", "full time", "full-time", "ended", "complete",
            "completed", "after extra time", "penalties", "ft",
        )
        if any(token in normalized for token in finished_tokens):
            return False

        live_flag = first(match, "in_play", "inplay", "is_live", "live", default=False)
        if live_flag is True or live_flag == 1 or str(live_flag).strip().lower() in ("true", "1", "yes"):
            return True

        live_tokens = (
            "live", "in play", "in progress", "playing", "1h", "2h",
            "1st half", "2nd half", "first half", "second half",
            "half time", "halftime", "ht", "inplay", "extra time",
            "1st period", "2nd period",
        )
        if any(token in normalized for token in live_tokens):
            return True

        # Nie używamy pola 'time' — zwykle jest to godzina rozpoczęcia,
        # a nie zegar meczu. Akceptujemy tylko jawny zegar/minutę LIVE.
        clock = first(match, "minute", "live_minute", "elapsed", "time_elapsed",
                      "current_minute", "elapsed_minute", "currentMinute",
                      "status_text", "elapsed_time", default="")
        if isinstance(clock, dict):
            clock = first(clock, "minute", "elapsed", "text", "short", default="")
        clock_text = str(clock).strip()
        numeric_clock = as_int(clock_text)
        if numeric_clock is not None and 1 <= numeric_clock <= 130:
            return True
        if re.search(r"\b\d{1,3}(?:\s*\+\s*\d+)?\s*['′’]", clock_text):
            return True
        return False

    errors = []
    unique = {}

    # Nie kończ na pierwszym feedzie, który zwróci jakiekolwiek LIVE.
    # Różne endpointy SportScore potrafią mieć różne zestawy spotkań;
    # zbieramy więc wszystkie i łączymy rekordy po identyfikatorze.
    for label, endpoint, params in sources:
        try:
            payload = api_get(endpoint, params)
            records = extract_matches(payload)
            live = [item for item in records if is_live_fixture(item)]
            print(
                f"SportScore {label}: {len(records)} rekordów, {len(live)} meczów LIVE",
                flush=True,
            )
            if records:
                sample = records[0]
                print(
                    f"SportScore {label} — pola: {', '.join(sorted(str(k) for k in sample.keys()))}; "
                    f"status przykładu: {first(sample, 'status', 'state', 'match_status', 'status_text', default='brak')}",
                    flush=True,
                )

            for item in live:
                identity = match_identifier(item) or match_slug(item)
                if not identity:
                    home, away = teams(item)
                    identity = f"{normalized_team_name(home)}:{normalized_team_name(away)}"
                identity = str(identity).strip().lower()
                if identity not in unique:
                    unique[identity] = dict(item)
                    unique[identity]["_sportscore_sources"] = [label]
                    continue

                # Zachowaj wartości z pierwszego feedu; uzupełnij wyłącznie
                # brakujące pola z pozostałych endpointów, bez nadpisywania
                # wyniku/minuty inną, potencjalnie opóźnioną kopią.
                merged = unique[identity]
                merged["_sportscore_sources"].append(label)
                for key, value in item.items():
                    if key not in merged or merged[key] in (None, "", [], {}):
                        if value not in (None, "", [], {}):
                            merged[key] = value

        except Exception as exc:
            errors.append(f"{label}: {type(exc).__name__}: {exc}")
            print(f"Błąd feedu SportScore {label}: {type(exc).__name__}: {exc}", flush=True)

    result = list(unique.values())
    in_windows = 0
    missing_minutes = 0
    outside_windows = 0
    for item in result:
        minute = score_and_minute(item)[2]
        if minute is None:
            missing_minutes += 1
        elif 25 <= minute <= 36 or 60 <= minute <= 75:
            in_windows += 1
        else:
            outside_windows += 1

    print(
        f"SportScore: łącznie {len(result)} unikalnych meczów LIVE z połączonych feedów; "
        f"w oknach typowania={in_windows}, poza oknami={outside_windows}, "
        f"bez minuty={missing_minutes}.",
        flush=True,
    )
    if errors:
        print("Problemy feedów SportScore: " + " | ".join(errors), flush=True)
    return result

def score_pair(value):
    if isinstance(value, dict):
        home = as_int(first(value, "home", "home_score", "homeScore", "local"))
        away = as_int(first(value, "away", "away_score", "awayScore", "visitor"))
        if home is not None and away is not None:
            return home, away
        for key in ("score", "result", "value", "goals"):
            if key in value:
                pair = score_pair(value[key])
                if pair[0] is not None and pair[1] is not None:
                    return pair
        return None, None
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return as_int(value[0]), as_int(value[1])
    if isinstance(value, str):
        nums = re.findall(r"\d+", value)
        if len(nums) >= 2:
            return as_int(nums[0]), as_int(nums[1])
    return None, None


def extract_half_time_score(match):
    """Find explicit HT/first-half score in flat or nested provider data."""
    # SportScore match-detail response exposes the HT result as two flat fields.
    # Read these before looking for nested score objects.
    home_ht = as_int(first(match, "home_ht_score", "home_half_time_score", "homeHalftimeScore"))
    away_ht = as_int(first(match, "away_ht_score", "away_half_time_score", "awayHalftimeScore"))
    if home_ht is not None and away_ht is not None:
        return home_ht, away_ht

    preferred = ("half_time_score", "halftime_score", "ht_score", "score_ht", "half_time", "halftime")
    for key in preferred:
        if isinstance(match, dict) and key in match:
            pair = score_pair(match[key])
            if pair[0] is not None and pair[1] is not None:
                return pair

    def walk(obj, depth=0):
        if depth > 5:
            return None
        if isinstance(obj, dict):
            for key, value in obj.items():
                normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
                if normalized in {
                    "ht", "htscore", "halftime", "halftimescore", "firsthalf",
                    "firsthalfscore", "period1", "period1score", "scoreht", "score1h"
                }:
                    pair = score_pair(value)
                    if pair[0] is not None and pair[1] is not None:
                        return pair
            for value in obj.values():
                found = walk(value, depth + 1)
                if found is not None:
                    return found
        elif isinstance(obj, list):
            for value in obj:
                found = walk(value, depth + 1)
                if found is not None:
                    return found
        return None

    return walk(match) or (None, None)


def btts_first_half_won(home_ht, away_ht):
    """Return BTTS 1H result; None means the halftime score is not usable."""
    home = as_int(home_ht)
    away = as_int(away_ht)
    if home is None or away is None or home < 0 or away < 0:
        return None
    return home > 0 and away > 0


def final_status(match):
    """Accept only explicit full-time/final states, never a loose 'ft' substring."""
    values = []
    for key in ("status", "state", "match_status", "fixture_status", "status_text", "elapsed"):
        value = match.get(key) if isinstance(match, dict) else None
        if isinstance(value, dict):
            value = first(value, "short", "long", "name", "description", "status", default="")
        if value is not None:
            values.append(str(value).strip().lower())
    status = " ".join(values)
    normalized = re.sub(r"[^a-z0-9]+", " ", status).strip()
    tokens = set(normalized.split())
    final_tokens = {"finished", "ended", "complete", "completed", "ft", "aet", "pen"}
    final_phrases = (
        "full time", "after extra time", "after penalties",
        "match finished", "game finished", "final whistle",
    )
    explicit_final = bool(tokens & final_tokens) or any(
        phrase in normalized for phrase in final_phrases
    )
    if not explicit_final:
        return False

    # A stale/mislabelled "FT" status must never overrule a live match clock.
    # Full-time football cannot be confirmed while the provider still reports
    # a minute below 90. Extra time (90+) remains eligible for final status.
    reported_minute = parse_minute(match)
    if reported_minute is not None and reported_minute < 90:
        return False
    return True


def confirmed_final_fixture(match):
    """A settlement candidate must have an explicit final status and a complete score."""
    if not isinstance(match, dict) or not final_status(match):
        return False
    home_score, away_score, _, _ = score_and_minute(match)
    return home_score is not None and away_score is not None

def over_result_is_win(goal_line, final_total, period_complete):
    """Return a result only for a confirmed completed period and a valid OVER line."""
    if not period_complete or final_total is None:
        return None
    try:
        line = float(goal_line)
        total = int(final_total)
    except (TypeError, ValueError):
        return None
    if line < 0 or total < 0:
        return None
    return total > line


def settlement_confirmation_ready(pick, score_text, now, confirmation_seconds=180):
    """Require the same confirmed FT score on two checks at least 3 minutes apart."""
    pending_score = str(pick.get("settlement_pending_score") or "")
    pending_since = pick.get("settlement_pending_since")
    if pending_score != str(score_text) or not pending_since:
        pick["settlement_pending_score"] = str(score_text)
        pick["settlement_pending_since"] = now.isoformat()
        return False
    try:
        started = datetime.fromisoformat(str(pending_since))
        if started.tzinfo is None:
            started = started.replace(tzinfo=now.tzinfo)
        elapsed = (now - started).total_seconds()
    except (TypeError, ValueError):
        pick["settlement_pending_since"] = now.isoformat()
        return False
    return elapsed >= confirmation_seconds


def pick_local_date(pick):
    """Return the fixture's Warsaw-local calendar date, preferring its kickoff."""
    raw_kickoff = pick.get("kickoff_time")
    if raw_kickoff:
        kickoff = kickoff_datetime({"kickoff_time": raw_kickoff})
        if kickoff is not None:
            return kickoff.date()
    raw_date = str(pick.get("date") or "").strip()
    try:
        return datetime.fromisoformat(raw_date[:10]).date()
    except (TypeError, ValueError):
        return None


def kickoff_reached_for_settlement(pick, now=None):
    """Fail closed: automated settlement is forbidden before a known kickoff."""
    kickoff = kickoff_datetime(pick)
    if kickoff is None:
        return False
    current = now or now_local()
    if current.tzinfo is None:
        current = current.replace(tzinfo=TZ)
    return current.astimezone(TZ) >= kickoff


def btts_ft_settlement_retry_due(pick, now=None):
    """Avoid repeatedly rechecking yesterday's BTTS legs; confirmed legs are immutable."""
    if not isinstance(pick, dict) or pick.get("settled") or pick.get("btts_double_leg_ready"):
        return False
    current = now or now_local()
    if current.tzinfo is None:
        current = current.replace(tzinfo=TZ)
    fixture_day = pick_local_date(pick)
    if fixture_day is None:
        return False
    today = current.astimezone(TZ).date()
    # Do not revive stale tips from older days; yesterday remains eligible for reconciliation.
    if fixture_day < today - timedelta(days=1):
        return False
    if fixture_day == today:
        return True
    last_checked = pick.get("settlement_last_checked_at")
    if last_checked:
        try:
            checked = datetime.fromisoformat(str(last_checked).replace("Z", "+00:00"))
            if checked.tzinfo is None:
                checked = checked.replace(tzinfo=TZ)
            if current.astimezone(TZ) - checked.astimezone(TZ) < timedelta(hours=1):
                return False
        except (TypeError, ValueError):
            pass
    return True


def settle_picks(state, allowed_markets=None):
    # Migrate legacy per-fixture BTTS settlements to coupon legs so they can be
    # consolidated into exactly one result per originally published double.
    migrated = 0
    for legacy in state.get("picks", []):
        if (
            legacy.get("market") == BTTS_FT_MARKET
            and legacy.get("telegram_double_message_id")
            and legacy.get("settled")
            and not legacy.get("btts_double_leg_ready")
        ):
            legacy["btts_double_leg_ready"] = True
            legacy["btts_double_leg_won"] = bool(legacy.get("won"))
            legacy["btts_double_leg_score"] = legacy.get("settled_score") or "brak"
            legacy["btts_double_leg_period"] = legacy.get("settled_period") or "FT"
            legacy["settled"] = False
            legacy.pop("double_settlement_message_id", None)
            migrated += 1
    if migrated:
        save_state(state)
        print(f"BTTS DUBLE: przeniesiono {migrated} starych rozliczeń meczów do rozliczenia kuponów.", flush=True)

    # Non-BTTS live goal-line markets retain a 3-minute score confirmation.
    # BTTS first-half markets settle immediately on a confirmed HT score.
    confirmation_seconds = 180

    allowed_markets = set(allowed_markets) if allowed_markets is not None else None
    settlement_day = now_local().date()
    for pick in sorted(
        state["picks"],
        key=lambda item: (
            str(item.get("date") or ""),
            int(item.get("pick_number") or 999999),
            str(item.get("kickoff_time") or ""),
        ),
    ):
        if allowed_markets is not None and pick.get("market") not in allowed_markets:
            continue
        # BTTS FT picks must remain eligible for reconciliation after midnight:
        # a missed result lookup must not leave yesterday's wager pending forever.
        # Other legacy markets retain the original same-day settlement boundary.
        fixture_day = pick_local_date(pick)
        if fixture_day != settlement_day and pick.get("market") != BTTS_FT_MARKET:
            continue
        if pick.get("delivery_status", "sent") != "sent":
            continue
        # BTTS rozliczamy wyłącznie dla meczów faktycznie opublikowanych w dub lu.
        # Nie próbuj odpowiadać na zbiorczą listę singli ani na usunięty post.
        if pick.get("market") == BTTS_FT_MARKET and not pick.get("telegram_double_message_id"):
            print(
                f"POMINIĘTO ROZLICZENIE BTTS — {pick.get('home')} - {pick.get('away')}: "
                "brak identyfikatora opublikowanego dubla Telegram.",
                flush=True,
            )
            continue
        # Explicitly excluded historical picks remain visible in the archive,
        # but must never be settled automatically or block a daily close.
        if pick.get("exclude_from_settlement"):
            print(
                f"POMINIĘTO NA ŻĄDANIE UŻYTKOWNIKA: {pick.get('home')} - "
                f"{pick.get('away')} — bez rozliczenia.",
                flush=True,
            )
            continue
        if pick.get("settled"):
            continue
        if pick.get("market") == BTTS_FT_MARKET:
            if not btts_ft_settlement_retry_due(pick):
                continue
            # A yesterday leg is retried at most once per hour, not every 10-minute scan.
            if fixture_day < settlement_day:
                pick["settlement_last_checked_at"] = now_local().isoformat()
                save_state(state)
        # BTTS FT is published as a two-leg poster; reply to that shared post.
        reply_target_id = (
            pick.get("telegram_double_message_id")
            if pick.get("market") == BTTS_FT_MARKET
            else pick.get("telegram_message_id")
        )
        if not reply_target_id:
            print(
                f"ROZLICZENIE WSTRZYMANE — {pick.get('home')} - {pick.get('away')}: ",
                "brak identyfikatora oryginalnego posta Telegram.",
                flush=True,
            )
            continue
        try:
            manual = pick.get("manual_result")
            if manual:
                won = bool(manual.get("won"))
                score_text = str(manual.get("score", "brak"))
                result_text = "🟢 WYGRANA" if won else "🔴 PRZEGRANA"
                score_match = re.search(r"(\d+)\s*[-:]\s*(\d+)", score_text)
                goals_text = str(int(score_match.group(1)) + int(score_match.group(2))) if score_match else "nieznana"
                try:
                    odds = float(pick.get("odds"))
                except (TypeError, ValueError):
                    odds = None
                stake = float(pick.get("stake", STAKE) or STAKE)
                if won and odds is not None:
                    result = calculate_bet_result(stake, odds)
                    winnings_text = (
                        f"\nStawka: {result['stake']:.2f} zł | Kurs: {odds:.2f}"
                        f"\nPodatek 12%: {result['tax']:.2f} zł"
                        f"\nWypłata po podatku: {result['payout']:.2f} zł"
                        f"\nZYSK NETTO: {result['profit']:+.2f} zł"
                    )
                else:
                    winnings_text = f"\nSTRATA: {-stake:.2f} zł" if not won else ""
                yield_text = ""
                pick_label = f"TYP NR. {pick['pick_number']}\n" if pick.get("pick_number") else ""
                if pick.get("market") == BTTS_FT_MARKET:
                    manual_period = str(manual.get("period") or "FT").upper()
                    period_label = "Wynik końcowy (FT)" if manual_period in ("FT", "FULL_TIME", "KONIEC") else f"Wynik — {manual_period}"
                else:
                    period_label = "Wynik"
                if pick.get("market") == BTTS_FT_MARKET:
                    pick["btts_double_leg_ready"] = True
                    pick["btts_double_leg_won"] = won
                    pick["btts_double_leg_score"] = score_text
                    pick["btts_double_leg_period"] = str(manual.get("period") or "FT").upper()
                    pick["btts_double_leg_ready_at"] = now_local().isoformat()
                    pick["settlement_method"] = "user_confirmed"
                    pick.pop("manual_result", None)
                    pick.pop("goal_pending_since", None)
                    save_state(state)
                    print(f"BTTS DUBEL — potwierdzono wynik nogi {pick.get('key')}: {result_text}; czekam na drugą nogę.", flush=True)
                    continue
                settlement_message = (
                    f"{pick_label}{result_text}\n{pick['home']} - {pick['away']}\n"
                    f"{period_label}: {score_text} | Gole: {goals_text}"
                    f"{winnings_text}{yield_text}"
                )
                telegram_reply(settlement_message, reply_to_message_id=pick.get("telegram_message_id"))
                pick["settled"] = True
                pick["won"] = won
                pick["settled_score"] = score_text
                pick["settled_period"] = str(manual.get("period") or "FT").upper()
                pick["settled_at"] = now_local().isoformat()
                pick["settlement_method"] = "user_confirmed"
                pick.pop("manual_result", None)
                pick.pop("goal_pending_since", None)
                save_state(state)
                print(f"ROZLICZONO RĘCZNIE: {pick.get('key')} -> {result_text}", flush=True)
                continue

            # Never trust stale provider/archive scores before the scheduled kickoff.
            # Missing kickoff is also blocked for automatic settlement (manual results remain available).
            if not kickoff_reached_for_settlement(pick):
                print(
                    f"ROZLICZENIE ZABLOKOWANE — {pick.get('home')} - {pick.get('away')}: "
                    f"mecz jeszcze się nie rozpoczął lub brak prawidłowej godziny startu "
                    f"({pick.get('kickoff_time')}).",
                    flush=True,
                )
                continue

            # Prematch Superbet BTTS picks intentionally have no Open Matchday slug.
            # match_detail() can still settle them from the exact Open Matchday
            # finished-results CSV by team names, competition and kickoff date.
            if not pick.get("slug") and pick.get("market") != BTTS_FT_MARKET:
                print(f"ROZLICZENIE OCZEKUJE: brak slug dla {pick.get('key')}", flush=True)
                continue
            match = match_detail(pick.get("slug", ""), pick)
            if not match:
                print(
                    f"ROZLICZENIE OCZEKUJE: brak wyniku w plikach wynikowych Open Matchday dla "
                    f"{pick.get('home')} - {pick.get('away')} ({pick.get('key')}).",
                    flush=True,
                )
                continue

            # BTTS markets settle from their own confirmed period score.
            # It has no live-entry baseline score; requiring one would block every settlement.
            if pick.get("market") not in (BTTS_HT_MARKET, BTTS_FT_MARKET, OVER_15_HT_MARKET):
                baseline_home = as_int(pick.get("score_home"))
                baseline_away = as_int(pick.get("score_away"))
                if baseline_home is None or baseline_away is None:
                    print(f"Pomijam rozliczenie typu bez wyniku początkowego: {pick.get('key')}")
                    continue
            # Never settle against a different fixture returned by an archive/search endpoint.
            fixture_home, fixture_away = teams(match)
            fixture_competition = fixture_competition_label(match)
            pick_competition = pick.get("league") or pick.get("competition") or ""
            if not fixture_categories_compatible(
                fixture_home, fixture_away, fixture_competition,
                pick.get("home"), pick.get("away"), pick_competition,
            ):
                print(
                    f"ROZLICZENIE ZABLOKOWANE — inna kategoria: "
                    f"{fixture_category_signature(fixture_home, fixture_away, fixture_competition)} "
                    f"vs {fixture_category_signature(pick.get('home'), pick.get('away'), pick_competition)}.",
                    flush=True,
                )
                continue
            direct_match = (
                team_name_similarity(fixture_home, pick.get("home")) >= 0.86
                and team_name_similarity(fixture_away, pick.get("away")) >= 0.86
            )
            reverse_match = (
                team_name_similarity(fixture_home, pick.get("away")) >= 0.86
                and team_name_similarity(fixture_away, pick.get("home")) >= 0.86
            )
            if not (direct_match or reverse_match):
                print(
                    f"ROZLICZENIE ZABLOKOWANE — niezgodne drużyny: "
                    f"{fixture_home} - {fixture_away}; oczekiwano "
                    f"{pick.get('home')} - {pick.get('away')}.",
                    flush=True,
                )
                continue

            home_now, away_now, minute, status = score_and_minute(match)
            print(
                f"Szczegóły rozliczenia {pick.get('key')}: pola={','.join(sorted(str(k) for k in match.keys()))}; "
                f"HT={first(match, 'half_time_score', 'halftime_score', 'ht_score', 'score_ht', 'half_time')!r}; "
                f"events={type(first(match, 'events', 'timeline', 'incidents')).__name__}",
                flush=True,
            )
            current_total = home_now + away_now if home_now is not None and away_now is not None else None
            finished = final_status(match)
            now = now_local()
            print(
                f"Sprawdzam rozliczenie {pick.get('key')}: wynik={home_now}-{away_now}, "
                f"status={status!r}, finished={finished}, minuta={minute}",
                flush=True,
            )

            target_total = None
            target_score = None
            period_complete = False

            if pick["market"] in ("HT", BTTS_HT_MARKET, OVER_15_HT_MARKET):
                ht_home, ht_away = extract_half_time_score(match)
                phase_values = []
                for phase_key in (
                    "status", "state", "match_status", "fixture_status",
                    "status_text", "period", "phase", "current_period",
                    "period_name", "periodName", "currentPeriod",
                ):
                    phase_value = match.get(phase_key) if isinstance(match, dict) else None
                    if isinstance(phase_value, dict):
                        phase_value = first(
                            phase_value, "short", "long", "name", "description",
                            "label", "status", "period", "value", default=""
                        )
                    if phase_value is not None:
                        phase_values.append(str(phase_value))
                phase_text = re.sub(
                    r"[_-]+", " ", " ".join(phase_values).lower()
                )
                at_half_time = any(re.search(pattern, phase_text) for pattern in (
                    r"\bhalf\s*time\b", r"\bhalftime\b",
                    r"\binterval\b", r"\bbreak\b",
                    r"\bprzerwa\b", r"\bht\b",
                ))
                in_second_half = any(re.search(pattern, phase_text) for pattern in (
                    r"\b2nd\s*half\b", r"\bsecond\s*half\b",
                    r"\b2h\b", r"\bdruga\s*polowa\b",
                ))
                # A populated, explicit HT score is itself evidence that the
                # first-half period has been recorded. Otherwise require an
                # explicit break/second-half/final status; 45+ stoppage time
                # alone is NOT enough to settle a first-half market.
                explicit_ht_score = ht_home is not None and ht_away is not None
                halftime_reached = finished or at_half_time or in_second_half or explicit_ht_score

                # At the actual half-time break, the live score is also the
                # HT score if SportScore omits its separate HT fields.
                # Never use a second-half or full-time score as an HT fallback.
                if (not explicit_ht_score and at_half_time
                        and home_now is not None and away_now is not None):
                    ht_home, ht_away = home_now, away_now
                    explicit_ht_score = True

                if explicit_ht_score and halftime_reached:
                    target_total = ht_home + ht_away
                    target_score = f"{ht_home}-{ht_away}"
                    period_complete = True
                elif not halftime_reached:
                    target_total = current_total
                    target_score = f"{home_now}-{away_now}" if current_total is not None else None
                elif finished:
                    # If provider omits HT score and no explicit break score
                    # exists, never infer it from the full-time score.
                    print(
                        f"BRAK WYNIKU HT dla {pick.get('key')}; "
                        f"rekord API ma pola: {', '.join(sorted(str(k) for k in match.keys()))}. "
                        "Nie rozliczam z wyniku FT, żeby nie podać błędnego rezultatu.",
                        flush=True,
                    )
                    continue
            elif pick.get("market") == BTTS_FT_MARKET:
                # BTTS TAK (FT) wygrywa natychmiast, gdy obie drużyny strzelą.
                # Nie czekamy na przerwę ani końcowy gwizdek: po wyniku 1-1,
                # 2-1 itd. warunek rynku jest już spełniony i nie może przegrać.
                if (home_now is not None and away_now is not None
                        and home_now > 0 and away_now > 0):
                    target_total = home_now + away_now
                    target_score = f"{home_now}-{away_now}"
                    period_complete = True
                    won = True
                elif finished:
                    regulation_home, regulation_away = extract_regulation_time_score(match)
                    if regulation_home is None or regulation_away is None:
                        print(
                            f"BTTS FT: brak wiarygodnego wyniku po 90 minutach dla {pick.get('key')}; "
                            "nie używam wyniku dogrywki ani serii karnych.",
                            flush=True,
                        )
                        continue
                    target_total = regulation_home + regulation_away
                    target_score = f"{regulation_home}-{regulation_away}"
                    period_complete = True
                else:
                    # Przy wyniku 0-0, 1-0 lub 0-1 typ pozostaje otwarty do FT.
                    target_total = current_total
                    target_score = f"{home_now}-{away_now}" if current_total is not None else None
                    period_complete = False
            else:
                target_total = current_total
                target_score = f"{home_now}-{away_now}" if current_total is not None else None
                period_complete = finished

            # OVER X.5 is a win only when the final score contains at least
            # X+1 goals. Never settle from a single goal while the match is live.
            # For HT picks, period_complete means the first half is confirmed over.
            if not period_complete:
                pending_since = pick.pop("settlement_pending_since", None)
                pending_score = pick.pop("settlement_pending_score", None)
                had_pending = bool(pending_since or pending_score)
                if had_pending:
                    save_state(state)
                    print(
                        f"Kasuję oczekujące potwierdzenie wyniku dla {pick.get('key')}; "
                        "mecz nie ma już potwierdzonego statusu końcowego.",
                        flush=True,
                    )
                continue

            if target_total is None or not target_score:
                print(f"BRAK POTWIERDZONEGO WYNIKU dla {pick.get('key')} — nie rozliczam.", flush=True)
                continue

            if pick.get("market") in (BTTS_HT_MARKET, BTTS_FT_MARKET):
                score_parts = re.search(r"(\d+)\s*[-:]\s*(\d+)", str(target_score))
                if not score_parts:
                    print(f"ROZLICZENIE BTTS ZABLOKOWANE — nieczytelny wynik dla {pick.get('key')}.", flush=True)
                    continue
                won = btts_first_half_won(int(score_parts.group(1)), int(score_parts.group(2)))
            else:
                try:
                    selected_line = float(pick.get("goal_line"))
                except (TypeError, ValueError):
                    print(f"BRAK POPRAWNEJ LINII OVER dla {pick.get('key')} — nie rozliczam.", flush=True)
                    continue
                won = over_result_is_win(selected_line, target_total, period_complete)
                if won is None:
                    print(f"ROZLICZENIE ZABLOKOWANE — nieprawidłowy wynik/okres dla {pick.get('key')}.", flush=True)
                    continue
            # Cross-check the numeric total against the exact score text before posting.
            parsed_target_score = re.search(r"(\d+)\s*[-:]\s*(\d+)", str(target_score or ""))
            if not parsed_target_score:
                print(f"ROZLICZENIE ZABLOKOWANE — brak czytelnego wyniku dla {pick.get('key')}.", flush=True)
                continue
            score_total_check = int(parsed_target_score.group(1)) + int(parsed_target_score.group(2))
            if score_total_check != int(target_total):
                print(
                    f"ROZLICZENIE ZABLOKOWANE — suma bramek {target_total} "
                    f"nie zgadza się z wynikiem {target_score} dla {pick.get('key')}.",
                    flush=True,
                )
                continue
            # For live goal-line markets, a single stale FT response must
            # never settle a newly sent tip: retain the 180-second check.
            # BTTS 1H settles at HT; BTTS FT waits for the confirmed final score.
            # score/period. The extra 180-second debounce is only for live
            # goal-line markets and must not delay a completed first half.
            if (pick.get("market") not in (BTTS_HT_MARKET, BTTS_FT_MARKET, OVER_15_HT_MARKET)
                    and not settlement_confirmation_ready(pick, target_score, now, confirmation_seconds)):
                save_state(state)
                print(
                    f"ROZLICZENIE WSTRZYMANE: {pick.get('key')} — "
                    f"potwierdzam wynik {target_score} przez {confirmation_seconds}s.",
                    flush=True,
                )
                continue
            pick.pop("settlement_pending_since", None)
            pick.pop("settlement_pending_score", None)
            pick.pop("goal_pending_since", None)
            result_text = "🟢 WYGRANA" if won else "🔴 PRZEGRANA"
            score_text = target_score or "brak"
            goals_text = str(target_total) if target_total is not None else "nieznana"
            try:
                odds = float(pick.get("odds"))
            except (TypeError, ValueError):
                odds = None
            stake = float(pick.get("stake", STAKE) or STAKE)
            if won and odds is not None:
                result = calculate_bet_result(stake, odds)
                winnings_text = (
                    f"\nStawka: {result['stake']:.2f} zł | Kurs: {odds:.2f}"
                    f"\nPodatek 12%: {result['tax']:.2f} zł"
                    f"\nWypłata po podatku: {result['payout']:.2f} zł"
                    f"\nZYSK NETTO: {result['profit']:+.2f} zł"
                )
            else:
                winnings_text = f"\nSTRATA: {-stake:.2f} zł" if not won else ""
            yield_text = ""
            pick_label = f"TYP NR. {pick['pick_number']}\n" if pick.get("pick_number") else ""
            live_btts_label = ""
            if pick.get("market") == BTTS_FT_MARKET:
                if finished:
                    period_label = "Wynik końcowy (FT)"
                elif minute is not None and int(minute) <= 45:
                    period_label = "Wynik w I połowie (HT — BTTS już spełnione)"
                    live_btts_label = f"\n⏱️ BTTS SPEŁNIONE W {minute}. MINUCIE"
                    live_btts_label += "\n🔴 LIVE — MECZ TRWA"
                elif minute is not None:
                    period_label = "Wynik w II połowie — mecz trwa (BTTS już spełnione)"
                    live_btts_label = f"\n⏱️ BTTS SPEŁNIONE W {minute}. MINUCIE"
                    live_btts_label += "\n🔴 LIVE — MECZ TRWA"
                else:
                    period_label = "Wynik w chwili spełnienia BTTS (nie końcowy)"
                    live_btts_label = "\n🔴 LIVE — MECZ TRWA"
            else:
                period_label = "Wynik"
            if pick.get("market") == BTTS_FT_MARKET:
                pick["btts_double_leg_ready"] = True
                pick["btts_double_leg_won"] = won
                pick["btts_double_leg_score"] = score_text
                pick["btts_double_leg_period"] = ("FT" if finished else "HT" if minute is not None and int(minute) <= 45 else "2H" if minute is not None else "BTTS_LIVE")
                pick["btts_double_leg_ready_at"] = now.isoformat()
                pick.pop("goal_pending_since", None)
                save_state(state)
                print(f"BTTS DUBEL — potwierdzono wynik nogi {pick.get('key')}: {result_text}; czekam na drugą nogę.", flush=True)
                continue
            settlement_message = (
                f"{pick_label}{result_text}\n{pick['home']} - {pick['away']}\n"
                f"{period_label}: {score_text} | Gole: {goals_text}"
                f"{live_btts_label}{winnings_text}{yield_text}"
            )
            telegram_reply(settlement_message, reply_to_message_id=pick.get("telegram_message_id"))
            pick["settled"] = True
            pick["won"] = won
            pick["settled_score"] = score_text
            pick["settled_period"] = ("FT" if finished else "HT" if minute is not None and int(minute) <= 45 else "2H" if minute is not None else "BTTS_LIVE")
            pick["settled_at"] = now.isoformat()
            pick.pop("goal_pending_since", None)
            save_state(state)
            print(f"ROZLICZONO: {pick.get('key')} -> {result_text}", flush=True)
        except Exception as exc:
            print(f"Settlement error for {pick.get('key')}: {type(exc).__name__}: {exc}", flush=True)

    finalize_btts_double_settlements(state)


def finalize_btts_double_settlements(state):
    """Publish exactly one combined settlement for each complete two-leg BTTS double."""
    groups = {}
    for pick in state.get("picks", []):
        if pick.get("market") != BTTS_FT_MARKET or not pick.get("telegram_double_message_id"):
            continue
        if pick.get("settled") or pick.get("delivery_status", "sent") != "sent":
            continue
        # A double settlement is one-shot. "sending" is persisted before the
        # Telegram request so a timeout/restarted workflow cannot post it again.
        if pick.get("double_settlement_status") in {"sending", "sent"}:
            continue
        groups.setdefault(str(pick["telegram_double_message_id"]), []).append(pick)

    for message_id, legs in groups.items():
        if len(legs) != 2:
            print(f"BTTS DUBEL {message_id}: oczekuję dokładnie 2 nóg, znaleziono {len(legs)}.", flush=True)
            continue
        if not all(leg.get("btts_double_leg_ready") for leg in legs):
            ready = sum(1 for leg in legs if leg.get("btts_double_leg_ready"))
            print(f"BTTS DUBEL {message_id}: wyniki potwierdzone {ready}/2; nie wysyłam częściowego rozliczenia.", flush=True)
            continue

        legs.sort(key=lambda leg: (int(leg.get("pick_number") or 999999), str(leg.get("kickoff_time") or "")))
        double_won = all(bool(leg.get("btts_double_leg_won")) for leg in legs)
        result_text = "🟢 WYGRANY DUBEL" if double_won else "🔴 PRZEGRANY DUBEL"
        # Numer kuponu pochodzi wyłącznie z numeracji dubli Telegram.
        # Nigdy nie używaj pick_number, bo to numer pojedynczego meczu z listy.
        double_number = legs[0].get("telegram_double_number")
        if not double_number:
            print(
                f"BTTS DUBEL {message_id}: brak telegram_double_number; "
                "nie podstawiam numeru pojedynczego typu.",
                flush=True,
            )
            double_number = "—"
        try:
            combined_odds = 1.0
            for leg in legs:
                combined_odds *= float(leg.get("odds") or 0)
            stake = float(legs[0].get("double_stake", STAKE) or STAKE)
            financial = ""
            if double_won:
                result = calculate_bet_result(stake, combined_odds)
                financial = (
                    f"\nStawka dubla: {stake:.2f} zł | Kurs łączny: {combined_odds:.2f}"
                    f"\nPodatek 12%: {result['tax']:.2f} zł"
                    f"\nWypłata po podatku: {result['payout']:.2f} zł"
                    f"\nZYSK NETTO: {result['profit']:+.2f} zł"
                )
            else:
                financial = f"\nStawka dubla: {stake:.2f} zł\nSTRATA: {-stake:.2f} zł"

            details = []
            for leg in legs:
                leg_result = "🟢" if leg.get("btts_double_leg_won") else "🔴"
                period = leg.get("btts_double_leg_period") or "FT"
                details.append(
                    f"{leg_result} {leg.get('home')} – {leg.get('away')}: "
                    f"{leg.get('btts_double_leg_score') or 'brak'} ({period})"
                )
            message = (
                f"🎯 ROZLICZENIE DUBLA BTTS — DUBEL NR {double_number}\n"
                f"{result_text}\n\n" + "\n".join(details) +
                f"\n\nKurs łączny: {combined_odds:.2f}{financial}"
            )
            # Persist the one-shot claim BEFORE contacting Telegram. If the
            # request outcome is ambiguous, prefer no duplicate over auto-resending.
            for leg in legs:
                leg["double_settlement_status"] = "sending"
                leg["double_settlement_attempted_at"] = now_local().isoformat()
            persist_state_checkpoint(state, f"double-{message_id}-sending")
            response = telegram_reply(message, reply_to_message_id=int(message_id))
            telegram_result = response.get("result", {}) if isinstance(response, dict) else {}
            settled_at = now_local().isoformat()
            for leg in legs:
                leg["double_settlement_status"] = "sent"
                leg["settled"] = True
                leg["won"] = double_won
                leg["settled_score"] = leg.get("btts_double_leg_score")
                leg["settled_period"] = leg.get("btts_double_leg_period") or "FT"
                leg["settled_at"] = settled_at
                leg["double_settlement_won"] = double_won
                leg["double_combined_odds"] = round(combined_odds, 4)
                leg["double_settlement_message_id"] = telegram_result.get("message_id")
            save_state(state)
            print(
                f"ROZLICZONO CAŁY DUBEL {double_number}: "
                f"{'WYGRANA' if double_won else 'PRZEGRANA'}; Telegram message_id={telegram_result.get('message_id')}.",
                flush=True,
            )
        except Exception as exc:
            print(f"BTTS DUBEL {message_id}: błąd zbiorczego rozliczenia: {type(exc).__name__}: {exc}", flush=True)


def retry_pending_settlement_notifications(state):
    """Retry explicitly queued settlement notices and record Telegram's message ID."""
    for pick in sorted(
        state.get("picks", []),
        key=lambda item: (
            str(item.get("date") or ""),
            int(item.get("pick_number") or 999999),
            str(item.get("kickoff_time") or ""),
        ),
    ):
        if pick.get("market") == BTTS_FT_MARKET:
            continue
        if not pick.get("settlement_notification_retry"):
            continue
        if not pick.get("settled") or pick.get("market") != BTTS_FT_MARKET:
            continue
        if not pick.get("telegram_message_id"):
            print(
                f"PONOWIENIE ROZLICZENIA WSTRZYMANE — {pick.get('home')} - {pick.get('away')}: "
                "brak telegram_message_id; nie wysyłam osobnej wiadomości.",
                flush=True,
            )
            continue
        score = str(pick.get("settled_score") or "brak")
        try:
            odds = float(pick.get("odds"))
        except (TypeError, ValueError):
            odds = None
        stake = float(pick.get("stake", STAKE) or STAKE)
        won = bool(pick.get("won"))
        result_text = "🟢 WYGRANA" if won else "🔴 PRZEGRANA"
        if won and odds is not None:
            result = calculate_bet_result(stake, odds)
            financial_text = (
                f"\nStawka: {result['stake']:.2f} zł | Kurs: {odds:.2f}"
                f"\nPodatek 12%: {result['tax']:.2f} zł"
                f"\nWypłata po podatku: {result['payout']:.2f} zł"
                f"\nZYSK NETTO: {result['profit']:+.2f} zł"
            )
        else:
            financial_text = f"\nSTRATA: {-stake:.2f} zł" if not won else ""
        pick_label = f"TYP NR. {pick['pick_number']}\n" if pick.get("pick_number") else ""
        message = (
            f"🔁 PONOWIONE ROZLICZENIE — BTTS CAŁY MECZ\n"
            f"{pick_label}{result_text}\n{pick.get('home')} - {pick.get('away')}\n"
            f"{'Wynik końcowy (FT)' if pick.get('settled_period') == 'FT' else 'Wynik w I połowie (HT)' if pick.get('settled_period') == 'HT' else 'Wynik w II połowie' if pick.get('settled_period') == '2H' else 'Wynik potwierdzenia BTTS'}: {score}"
        )
        if odds is not None:
            message += f"\nKurs: {odds:.2f}"
        message += financial_text
        try:
            response = telegram_reply(
                    message,
                    reply_to_message_id=(pick.get("telegram_double_message_id") or pick.get("telegram_message_id")),
                )
            telegram_message = response.get("result", {}) if isinstance(response, dict) else {}
            pick["settlement_notification_retry"] = False
            pick["settlement_notification_retry_sent"] = True
            pick["settlement_telegram_message_id"] = telegram_message.get("message_id")
            pick["settlement_notification_retry_at"] = now_local().isoformat()
            save_state(state)
            print(
                f"PONOWIONE ROZLICZENIE TELEGRAM OK: {pick.get('key')} "
                f"message_id={pick.get('settlement_telegram_message_id')}",
                flush=True,
            )
        except Exception as exc:
            print(
                f"PONOWIONE ROZLICZENIE TELEGRAM BŁĄD: {pick.get('key')} — "
                f"{type(exc).__name__}: {exc}",
                flush=True,
            )



def daily_btts_net_profit(picks):
    """Calculate BTTS doubles once per coupon, not once per fixture."""
    total = 0.0
    seen_doubles = set()
    for pick in picks:
        double_id = pick.get("telegram_double_message_id")
        if double_id:
            double_id = str(double_id)
            if double_id in seen_doubles:
                continue
            seen_doubles.add(double_id)
            legs = [item for item in picks if str(item.get("telegram_double_message_id") or "") == double_id]
            if len(legs) != 2 or not all(item.get("settled") for item in legs):
                raise ValueError(f"Nierozliczony dubel BTTS {double_id}; bilansu nie można zamknąć.")
            stake = float(legs[0].get("double_stake", STAKE) or STAKE)
            if all(item.get("double_settlement_won") is True for item in legs):
                odds = float(legs[0].get("double_combined_odds") or 0)
                total += calculate_bet_result(stake, odds)["profit"]
            else:
                total -= stake
            continue
        stake = float(pick.get("stake", STAKE) or STAKE)
        if pick.get("won") is True:
            odds = float(pick.get("odds") or 0)
            total += calculate_bet_result(stake, odds)["profit"]
        elif pick.get("won") is False:
            total -= stake
        elif pick.get("settlement_outcome") in {"void", "cancelled", "refunded"}:
            continue
        else:
            raise ValueError(
                f"Nieznany wynik rozliczenia dla {pick.get('key') or pick.get('home')}: "
                "nie można zamknąć dnia ani policzyć bilansu."
            )
    return round(total, 2)


def format_pln(value):
    return f"{float(value):+.2f}".replace(".", ",") + " zł"


def make_daily_btts_closer_image(day_key, wins, losses, net_profit):
    """Create the daily BTTS FT closing graphic with final net profit/loss."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1200, 675
    image = Image.new("RGB", (width, height), (8, 16, 30))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        blend = y / max(1, height - 1)
        color = (int(8 + 8 * blend), int(16 + 14 * blend), int(30 + 24 * blend))
        draw.line((0, y, width, y), fill=color)

    def font(size):
        for path in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        ):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass
        return ImageFont.load_default()

    def centered(text, y, selected_font, fill):
        bounds = draw.textbbox((0, 0), text, font=selected_font)
        x = (width - (bounds[2] - bounds[0])) // 2
        draw.text((x, y), text, font=selected_font, fill=fill)

    draw.rounded_rectangle(
        (54, 48, width - 54, height - 48),
        radius=38,
        fill=(12, 27, 46),
        outline=(52, 104, 143),
        width=4,
    )
    draw.rounded_rectangle((90, 86, width - 90, 102), radius=8, fill=(35, 190, 155))
    centered("BTTS  •  FT", 135, font(76), (246, 250, 255))
    centered("ROZLICZENIA ZAKONCZONE", 225, font(39), (134, 213, 204))

    total = wins + losses
    draw.rounded_rectangle((175, 315, 555, 445), radius=24, fill=(20, 78, 68))
    draw.rounded_rectangle((645, 315, 1025, 445), radius=24, fill=(92, 39, 49))
    centered(f"WYGRANE  {wins}", 355, font(38), (130, 245, 192))
    centered(f"PRZEGRANE  {losses}", 355, font(34), (255, 155, 160))
    profit_color = (130, 245, 192) if net_profit >= 0 else (255, 155, 160)
    centered(f"ZYSK NETTO / STRATA: {format_pln(net_profit)}", 475, font(37), profit_color)
    centered(f"ROZLICZONE: {total}", 535, font(27), (207, 222, 238))
    centered(datetime.fromisoformat(day_key).strftime("%d.%m.%Y"), 580, font(24), (125, 155, 184))

    output = io.BytesIO()
    image.save(output, format="JPEG", quality=92, optimize=True)
    output.seek(0)
    return output


def telegram_daily_btts_closer(day_key, picks):
    """Send the daily BTTS FT closing balance as plain text, without an image."""
    wins = sum(1 for pick in picks if pick.get("won") is True)
    losses = sum(1 for pick in picks if pick.get("won") is False)
    total = len(picks)
    net_profit = daily_btts_net_profit(picks)
    day_label = datetime.fromisoformat(day_key).strftime("%d.%m.%Y")
    message = (
        f"🏁 KONIEC ROZLICZEŃ BTTS FT — {day_label}\n"
        f"🟢 Wygrane: {wins} | 🔴 Przegrane: {losses}\n"
        f"📊 Rozliczone typy: {total}\n"
        f"💰 ZYSK NETTO / STRATA: {format_pln(net_profit)}\n"
        f"🔒 DZIEŃ ZAMKNIĘTY"
    )
    return telegram(message)


def send_daily_btts_closers(state):
    """Close completed previous BTTS days only after every pick is settled."""
    today_key = now_local().date().isoformat()
    forced_close = set(state.get("daily_btts_force_close", []))
    closed = set(state.get("daily_btts_closers_sent", []))
    # Also suppress retries after an ambiguous Telegram response.
    started = set(state.get("daily_btts_closers_started", []))
    by_day = {}
    for pick in state.get("picks", []):
        if (pick.get("market") != BTTS_FT_MARKET
                or pick.get("delivery_status", "sent") != "sent"
                or pick.get("exclude_from_settlement")):
            continue
        day_key = str(pick.get("date") or "")[:10]
        if (not day_key or (day_key >= today_key and day_key not in forced_close)
                or day_key in closed or day_key in started):
            continue
        by_day.setdefault(day_key, []).append(pick)

    for day_key, picks in sorted(by_day.items()):
        if not picks or not all(
            pick.get("settled")
            and pick.get("telegram_message_id")
            and not pick.get("settlement_notification_retry")
            for pick in picks
        ):
            pending = sum(1 for pick in picks if not pick.get("settled"))
            print(
                f"DZIEŃ BTTS {day_key} NIEZAMKNIĘTY — oczekujące rozliczenia: {pending}.",
                flush=True,
            )
            continue
        try:
            state.setdefault("daily_btts_closers_started", []).append(day_key)
            persist_state_checkpoint(state, f"daily-closer-{day_key}-sending")
            response = telegram_daily_btts_closer(day_key, picks)
            result = response.get("result", {}) if isinstance(response, dict) else {}
            if isinstance(result, list):
                result = result[0] if result else {}
            state.setdefault("daily_btts_closers_sent", []).append(day_key)
            state.setdefault("daily_btts_closer_messages", {})[day_key] = result.get("message_id")
            state.setdefault("daily_btts_daily_profit", {})[day_key] = daily_btts_net_profit(picks)
            save_state(state)
            print(
                f"WYSŁANO GRAFIKĘ ZAMKNIĘCIA BTTS FT {day_key}; "
                f"bilans={format_pln(daily_btts_net_profit(picks))}; "
                f"message_id={result.get('message_id')}",
                flush=True,
            )
        except Exception as exc:
            print(
                f"Nie udało się wysłać grafiki zamknięcia BTTS FT {day_key}: "
                f"{type(exc).__name__}: {exc}; ponowię przy następnym skanie.",
                flush=True,
            )


def send_monthly_reports(state):
    today = now_local().date()
    sent = set(state.get("monthly_reports_sent", []))
    months = sorted({str(p.get("date", ""))[:7] for p in state["picks"] if p.get("date")})
    for month in months:
        if not month or month in sent:
            continue
        year, month_num = (int(part) for part in month.split("-"))
        # Do not publish a monthly balance until the month has ended.
        if (today.year, today.month) <= (year, month_num):
            continue
        month_picks = [p for p in state["picks"] if str(p.get("date", "")).startswith(month)]
        if not month_picks or not all(p.get("settled") for p in month_picks):
            continue

        wins = sum(1 for p in month_picks if p.get("won"))
        losses = len(month_picks) - wins
        turnover = len(month_picks) * STAKE
        profit = 0.0
        missing_odds = False
        for pick in month_picks:
            try:
                odds = float(pick.get("odds"))
            except (TypeError, ValueError):
                missing_odds = True
                continue
            stake = float(pick.get("stake", STAKE) or STAKE)
            profit += calculate_bet_result(stake, odds)["profit"] if pick.get("won") else -stake

        report = (
            f"📊 BILANS MIESIĄCA {month}\n"
            f"Typy: {len(month_picks)} | 🟢 {wins} | 🔴 {losses}\n"
            f"Stawka: {STAKE:.0f} zł / typ | Obrót: {turnover:.2f} zł\n"
        )
        if missing_odds:
            report += f"Zysk/strata: {profit:+.2f} zł (część kursów brak)\nYield: niepełne dane"
        else:
            yield_pct = profit / turnover * 100 if turnover else 0.0
            report += f"ZYSK/STRATA: {profit:+.2f} zł\nYield: {yield_pct:+.2f}%"
        telegram(report)
        sent.add(month)
        state["monthly_reports_sent"] = sorted(sent)
        save_state(state)



def update_existing_pick_minutes(state):
    """Send one Telegram follow-up with the current clock/score for older open picks."""
    for pick in state.get("picks", []):
        if pick.get("delivery_status", "sent") != "sent" or pick.get("settled"):
            continue
        # Re-send legacy updates once in the corrected plain-pick format.
        # Only skip after this format version has been confirmed sent.
        if pick.get("minute_update_sent") and int(pick.get("minute_update_format_version", 0) or 0) >= 2:
            continue
        slug = pick.get("slug")
        if not slug:
            continue
        try:
            match = match_detail(slug, pick)
            if not match:
                print(f"AKTUALIZACJA MINUTY OCZEKUJE: brak szczegółów dla {pick.get('home')} - {pick.get('away')}", flush=True)
                continue
            home_score, away_score, minute, status = score_and_minute(match)
            if minute is None:
                print(f"AKTUALIZACJA MINUTY OCZEKUJE: API nie podało minuty dla {pick.get('home')} - {pick.get('away')}", flush=True)
                continue
            score_text = (
                f"{home_score}-{away_score}"
                if home_score is not None and away_score is not None
                else "wynik niedostępny"
            )
            market_text = f"OVER {float(pick.get('goal_line', 0)):.1f} {pick.get('market', '')}"
            telegram(
                f"⚽ {market_text}\n"
                f"{pick.get('home')} - {pick.get('away')}\n"
                f"Liga: {pick.get('league', 'Liga nieznana')}\n"
                f"Minuta: {minute}' | Wynik: {score_text}\n"
                f"Stawka: {STAKE:.0f} zł"
            )
            pick["minute_update_sent"] = True
            pick["minute_update_format_version"] = 2
            pick["minute_update_at"] = now_local().isoformat()
            pick["latest_minute"] = minute
            pick["latest_score"] = score_text
            save_state(state)
            print(f"WYSŁANO AKTUALIZACJĘ MINUTY: {pick.get('home')} - {pick.get('away')} ({minute}', {score_text})", flush=True)
        except Exception as exc:
            print(f"BŁĄD AKTUALIZACJI MINUTY {pick.get('home')} - {pick.get('away')}: {type(exc).__name__}: {exc}", flush=True)



# ---------------------------------------------------------------------------
# PRE-MATCH BTTS FIRST-HALF AND FULL-TIME STRATEGIES
# ---------------------------------------------------------------------------
BTTS_HT_MARKET = "BTTS_HT"  # legacy historical market; do not use for new tips
BTTS_FT_MARKET = "BTTS_FT"  # legacy historical market; do not use for new tips
OVER_15_HT_MARKET = "OVER_15_HT"
MIN_OVER_15_HT_ODDS = 1.90
MAX_OVER_15_HT_ODDS = 3.50
MIN_IDDAA_HT_PERCENT = 40
MIN_HT_HISTORY = 3
HISTORY_MATCHES = 5
MIN_MODEL_PROBABILITY = 0.08

class IddaaHTTableParser(HTMLParser):
    """Read the visible match rows from iddaaorantahmin's HT Over 1.5 page."""
    def __init__(self):
        super().__init__()
        self.rows = []
        self.in_row = False
        self.in_cell = False
        self.current_row = []
        self.current_cell = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            self.in_row = True
            self.current_row = []
        elif tag in ("td", "th") and self.in_row:
            self.in_cell = True
            self.current_cell = []

    def handle_data(self, data):
        if self.in_cell:
            self.current_cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("td", "th") and self.in_cell:
            self.current_row.append(" ".join(" ".join(self.current_cell).split()))
            self.current_cell = []
            self.in_cell = False
        elif tag == "tr" and self.in_row:
            if self.current_row:
                self.rows.append(self.current_row)
            self.current_row = []
            self.in_row = False


def iddaa_over_15_ht_predictions():
    """Fetch today's first-half Over 1.5 percentages from the public Iddaa page."""
    url = "https://www.iddaaorantahmin.com/en/soccer-odds-analysis/ht-over-1-5-goals-tips"
    response = requests.get(url, headers={**HEADERS, "Accept": "text/html"}, timeout=35)
    response.raise_for_status()
    parser = IddaaHTTableParser()
    parser.feed(response.text)
    predictions = []
    for cells in parser.rows:
        joined = " | ".join(cells)
        date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", joined)
        time_match = re.search(r"\b([0-2]?\d:[0-5]\d)\b", joined)
        percent_match = re.search(r"\b(\d{1,2})\s*%", joined)
        if not (date_match and time_match and percent_match):
            continue
        match_cell = next((cell for cell in cells if re.search(r"\s(?:-|vs)\s", cell, re.I)), "")
        if not match_cell:
            continue
        split = re.split(r"\s+(?:-|vs)\s+", match_cell, maxsplit=1, flags=re.I)
        if len(split) != 2:
            continue
        home, away = (part.strip() for part in split)
        if not home or not away:
            continue
        odds = None
        for cell in reversed(cells):
            if re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", cell or ""):
                try:
                    value = float(cell.replace(",", "."))
                    if 1.01 <= value <= 1000:
                        odds = value
                        break
                except ValueError:
                    pass
        try:
            # The page declares GMT+03:00; convert its kickoff to Warsaw time.
            source_kickoff = datetime.strptime(
                date_match.group(1) + " " + time_match.group(1), "%Y-%m-%d %H:%M"
            ).replace(tzinfo=ZoneInfo("Europe/Istanbul"))
            kickoff = source_kickoff.astimezone(TZ)
        except (TypeError, ValueError):
            continue
        predictions.append({
            "home": home, "away": away, "kickoff": kickoff,
            "date": kickoff.date().isoformat(),
            "probability": int(percent_match.group(1)),
            "source_odds": odds, "source": "iddaaorantahmin.com",
        })
    print(f"IddaaOranTahmin Over 1.5 HT: pobrano {len(predictions)} wierszy z procentami.", flush=True)
    return predictions


def match_iddaa_ht_prediction(home, away, kickoff, predictions):
    """Match a website row to the exact fixture, date and approximate kickoff."""
    matches = []
    for item in predictions:
        if item["date"] != kickoff.date().isoformat():
            continue
        direct = min(
            team_name_similarity(home, item["home"]),
            team_name_similarity(away, item["away"]),
        )
        reverse = min(
            team_name_similarity(home, item["away"]),
            team_name_similarity(away, item["home"]),
        )
        similarity = max(direct, reverse)
        if similarity < 0.78:
            continue
        time_gap = abs((item["kickoff"] - kickoff).total_seconds()) / 60
        if time_gap > 240:
            continue
        matches.append((similarity, -time_gap, item))
    if not matches:
        return None
    matches.sort(key=lambda value: (value[0], value[1]), reverse=True)
    if len(matches) > 1 and matches[0][:2] == matches[1][:2]:
        return None
    return matches[0][2]


def extract_superbet_over_15_ht(event_detail):
    """Return one verified active Superbet Over 1.5 goals first-half quote."""
    def norm(value):
        value = str(value or "").replace("ł", "l").replace("Ł", "L")
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
        return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", value)).strip()

    market_keys = (
        "marketName", "market_name", "marketGroupName", "market_group_name",
        "marketTitle", "market_title", "market", "marketGroup", "market_group",
        "title", "groupName", "group_name", "period", "periodName",
        "period_name", "phase", "phaseName", "phase_name", "info", "marketInfo", "line", "handicap", "total",
    )
    selection_keys = ("name", "selectionName", "selection_name", "oddName",
                      "outcomeName", "label", "displayName")
    price_keys = ("price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec")
    rows = []

    def walk(node, inherited=""):
        if isinstance(node, list):
            for child in node:
                walk(child, inherited)
            return
        if not isinstance(node, dict):
            return
        labels = [str(node.get(key)) for key in market_keys
                  if node.get(key) not in (None, "") and not isinstance(node.get(key), (dict, list))]
        context = " ".join(part for part in (inherited, " ".join(labels)) if part)
        if any(node.get(key) not in (None, "") for key in price_keys) and any(
            node.get(key) not in (None, "") for key in selection_keys
        ):
            row = dict(node)
            row["_context"] = context
            rows.append(row)
        for value in node.values():
            if isinstance(value, (dict, list)):
                walk(value, context)

    walk(event_detail)
    candidates = []
    for row in rows:
        status = str(first(row, "status", "oddStatus", "state", default="")).lower()
        if status not in ("active", "opened", "open", "1", "true"):
            continue
        selection = norm(first(row, *selection_keys, default=""))
        market = norm(row.get("_context", "") + " " + " ".join(
            str(row.get(key, "")) for key in market_keys if row.get(key) not in (None, "")
        ) + " " + selection)
        is_first_half = any(token in market for token in (
            "1 polowa", "pierwsza polowa", "first half", "1st half", "1 pol", "1h",
        ))
        is_over_selection = selection in ("over", "over 1 5", "powyzej", "powyzej 1 5")
        is_over_15 = bool(re.search(r"\bover 1 5\b", market)
                          or re.search(r"\b1 5 over\b", market)
                          or "powyzej 1 5" in market
                          or ("over under 1 5" in market and is_over_selection))

        # Accept only the match's aggregate first-half goals market.
        # Team totals, corners and cards share the same Superbet event payload.
        is_match_total_goals = bool(
            re.search(
                r"(?:^|\s)(?:1 polowa|pierwsza polowa|first half|1st half)\s+"
                r"(?:liczba|suma)\s+goli(?:\s|$)",
                market,
            )
            or re.search(r"(?:^|\s)(?:first half|1st half)\s+total goals(?:\s|$)", market)
            or re.search(r"(?:^|\s)total goals first half(?:\s|$)", market)
        )
        if not (is_first_half and is_over_15 and is_over_selection and is_match_total_goals):
            continue
        values = []
        for key in price_keys:
            raw = row.get(key)
            if raw in (None, ""):
                continue
            try:
                value = float(str(raw).replace(",", "."))
            except (TypeError, ValueError):
                values = []
                break
            if not 1.01 <= value <= 1000:
                values = []
                break
            values.append(value)
        if not values or max(values) - min(values) > 0.005:
            continue
        candidates.append({
            "odds": values[0], "market": market, "selection": "Over 1.5",
            "market_group_id": first(row, "marketGroupId", "market_group_id", "groupId", "group_id"),
            "source": "Superbet",
            "updated_at": first(row.get("extra", {}), "feedPlatformTimestamp", "feedOriginTimestamp"),
        })
    grouped = {}
    for item in candidates:
        key = str(item.get("market_group_id") or item["market"])
        grouped.setdefault(key, set()).add(round(item["odds"], 3))
    valid = [(key, prices) for key, prices in grouped.items() if len(prices) == 1]
    if len(valid) != 1:
        print("Superbet Over 1.5 HT: brak jednoznacznego aktywnego kursu; "
              + json.dumps([{"market": x["market"], "odds": x["odds"]} for x in candidates[:8]],
                           ensure_ascii=False), flush=True)
        return None
    key, prices = valid[0]
    chosen_odds = next(iter(prices))
    return next(item for item in candidates
                if str(item.get("market_group_id") or item["market"]) == key
                and round(item["odds"], 3) == chosen_odds)


def first_half_over_15_probability(home_profile, away_profile):
    """Poisson estimate for at least two first-half goals in total."""
    if not home_profile or not away_profile:
        return None
    home_lambda = max(0.01, (home_profile["scored_avg"] + away_profile["conceded_avg"]) / 2)
    away_lambda = max(0.01, (away_profile["scored_avg"] + home_profile["conceded_avg"]) / 2)
    total_lambda = home_lambda + away_lambda
    probability = 1 - math.exp(-total_lambda) * (1 + total_lambda)
    sample_factor = min(home_profile["sample"], away_profile["sample"]) / HISTORY_MATCHES
    probability = probability * sample_factor + 0.30 * (1 - sample_factor)
    return {
        "probability": max(0.0, min(0.95, probability)),
        "home_lambda": home_lambda, "away_lambda": away_lambda,
        "total_lambda": total_lambda,
        "home_sample": home_profile["sample"], "away_sample": away_profile["sample"],
    }


def kickoff_datetime(match):
    raw = first(match, "time", "start_time", "kickoff", "kickoff_time",
                "startDate", "start_date", "date", default="")
    if isinstance(raw, dict):
        raw = first(raw, "utc", "iso", "date", "time", "timestamp", default="")
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(TZ)
    except (TypeError, ValueError):
        return None


def extract_superbet_competition_name(event):
    """Extract the actual league/tournament label from Superbet's nested event metadata."""
    preferred = (
        "competition_name", "competitionName", "league_name", "leagueName",
        "tournament_name", "tournamentName", "championship_name",
        "championshipName", "event_group_name", "eventGroupName",
        "competition_data", "competitionData", "league_data", "leagueData",
        "tournament_data", "tournamentData", "championship",
        "competition", "tournament", "league", "event_group", "eventGroup",
    )
    generic = ("name", "title", "display_name", "displayName", "label")

    def read_name(value):
        if isinstance(value, str):
            value = value.strip()
            return value if value else None
        if isinstance(value, dict):
            for key in generic:
                item = value.get(key)
                if isinstance(item, str) and item.strip():
                    return item.strip()
        return None

    if not isinstance(event, dict):
        return None

    # First check the event and its fixture directly; these are the most reliable fields.
    roots = [event]
    fixture = event.get("fixture")
    if isinstance(fixture, dict):
        roots.insert(0, fixture)
    for root in roots:
        for key in preferred:
            name = read_name(root.get(key))
            if name:
                return name

    # Then walk nested Superbet metadata (fixture -> tournament/category -> competition).
    # Do not use a bare country/category name as a league.
    queue = list(roots)
    seen = set()
    while queue:
        node = queue.pop(0)
        if not isinstance(node, dict) or id(node) in seen:
            continue
        seen.add(id(node))
        for key in preferred:
            if key in node:
                value = node.get(key)
                name = read_name(value)
                if name:
                    return name
                if isinstance(value, dict):
                    for nested_key in preferred:
                        nested_name = read_name(value.get(nested_key))
                        if nested_name:
                            return nested_name
        for key, value in node.items():
            if isinstance(value, dict):
                queue.append(value)
            elif isinstance(value, list):
                queue.extend(item for item in value if isinstance(item, dict))
    return None

def scheduled_fixtures_today(superbet_events=None, target_dates=None):
    """Build the BTTS fixture slate exclusively from Superbet's date-scoped event feed."""
    local_now = now_local()
    scan_days = set(target_dates or [local_now.date()])
    scan_days = {
        datetime.fromisoformat(day).date() if isinstance(day, str) else day
        for day in scan_days
    }
    fixtures = []
    seen_pairs = set()
    for event in superbet_events or []:
        home = str(event.get("home") or "").strip()
        away = str(event.get("away") or "").strip()
        kickoff = kickoff_datetime(event)
        event_id = event.get("event_id")
        if not home or not away or not event_id or not kickoff:
            continue
        if kickoff.date() not in scan_days or kickoff <= local_now + timedelta(minutes=15):
            continue
        team_pair = tuple(sorted((
            normalized_team_name(home), normalized_team_name(away)
        )))
        if team_pair in seen_pairs:
            continue
        seen_pairs.add(team_pair)

        def slugify(value):
            value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
            return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value)).strip("-")

        slug = f"{slugify(home)}-vs-{slugify(away)}"
        fixtures.append({
            "id": f"superbet:{event_id}", "slug": slug,
            "_bot_slug": slug, "home": home, "away": away,
            "time": kickoff.isoformat(), "date": kickoff.date().isoformat(),
            "competition_name": extract_superbet_competition_name(event) or "",
            "_bot_kickoff": kickoff.isoformat(), "_source": "Superbet",
        })

    fixtures.sort(key=lambda item: item["_bot_kickoff"])
    print(
        f"Terminarz Superbet na daty {', '.join(day.isoformat() for day in sorted(scan_days))}: "
        f"{len(fixtures)} przyszłych meczów; Open Matchday nie uczestniczy w wyborze terminarza.",
        flush=True,
    )
    return fixtures


_TEAM_HISTORY_INDEX = None


def _team_history_index():
    """Build one in-memory index of Open Matchday results instead of rescanning
    the entire CSV for every team in every fixture."""
    global _TEAM_HISTORY_INDEX
    if _TEAM_HISTORY_INDEX is not None:
        return _TEAM_HISTORY_INDEX

    by_alias = {}
    all_rows = []
    for row in open_matchday_data()["results"]:
        home, away = str(row.get("home") or "").strip(), str(row.get("away") or "").strip()
        if not home or not away:
            continue
        kickoff = open_matchday_kickoff(row)
        fh, fa = as_int(row.get("ft_home")), as_int(row.get("ft_away"))
        if not kickoff or fh is None or fa is None:
            continue
        item = {
            "home": home, "away": away, "ht_home": as_int(row.get("ht_home")),
            "ht_away": as_int(row.get("ht_away")), "ft_home": fh, "ft_away": fa,
            "kickoff": kickoff.isoformat(),
            "_kickoff": kickoff,
            "_identity": (row.get("date"), normalized_team_name(home), normalized_team_name(away)),
        }
        all_rows.append(item)
        for team in (home, away):
            for alias in team_name_aliases(team):
                by_alias.setdefault(alias, []).append(item)

    _TEAM_HISTORY_INDEX = {"by_alias": by_alias, "all_rows": all_rows}
    print(
        f"Open Matchday: zbudowano indeks historii {len(all_rows)} wyników "
        f"({len(by_alias)} aliasów drużyn).",
        flush=True,
    )
    return _TEAM_HISTORY_INDEX


def _team_history_rows(team_slug, cutoff):
    """Recent completed matches for a team, sourced only from indexed Open Matchday."""
    if not team_slug:
        return []
    target = normalized_team_name_from_slug(team_slug)
    target_aliases = team_name_aliases(target)
    index = _team_history_index()
    candidates = {}
    for alias in target_aliases:
        for row in index["by_alias"].get(alias, ()):
            candidates[row["_identity"]] = row

    # Fast path only: never scan the complete 9k-row archive for an unmatched
    # team. Provider aliases are indexed once; unknown names are skipped.

    usable = [
        row for row in candidates.values()
        if row["_kickoff"] < cutoff
    ]
    usable.sort(key=lambda item: item["kickoff"], reverse=True)
    return [
        {key: value for key, value in row.items() if not key.startswith("_")}
        for row in usable[:HISTORY_MATCHES]
    ]


def _team_history_count_fast(team_slug, cutoff):
    """Count indexed prior results for shortlist ranking without building profiles."""
    if not team_slug:
        return 0
    target = normalized_team_name_from_slug(team_slug)
    index = _team_history_index()
    seen = set()
    for alias in team_name_aliases(target):
        for row in index["by_alias"].get(alias, ()):
            if row["_kickoff"] < cutoff:
                seen.add(row["_identity"])
    return len(seen)


def team_first_half_profile(team_slug, cutoff, venue, cache=None):
    """Compute first-half goals scored/conceded rates from real completed matches."""
    cache_key = f"{cutoff.date().isoformat()}:{team_slug}"
    if isinstance(cache, dict) and cache_key in cache:
        return cache[cache_key]
    rows = _team_history_rows(team_slug, cutoff)
    if venue in ("home", "away"):
        same_venue = [
            row for row in rows
            if (venue == "home" and normalized_team_name(row["home"]) == normalized_team_name_from_slug(team_slug))
            or (venue == "away" and normalized_team_name(row["away"]) == normalized_team_name_from_slug(team_slug))
        ]
        if len(same_venue) >= MIN_HT_HISTORY:
            rows = same_venue
    scored, conceded = [], []
    for row in rows:
        # Team slug is derived from the fixture orientation; only compare known
        # home/away sides, and never infer orientation from a fuzzy name.
        if row.get("ht_home") is None or row.get("ht_away") is None:
            continue
        if team_name_similarity(row["home"], normalized_team_name_from_slug(team_slug)) >= 0.88:
            scored.append(row["ht_home"])
            conceded.append(row["ht_away"])
        elif team_name_similarity(row["away"], normalized_team_name_from_slug(team_slug)) >= 0.88:
            scored.append(row["ht_away"])
            conceded.append(row["ht_home"])
    if len(scored) < MIN_HT_HISTORY:
        profile = None
    else:
        profile = {
            "sample": len(scored),
            "scored_avg": sum(scored) / len(scored),
            "conceded_avg": sum(conceded) / len(conceded),
            "scored_rate": sum(1 for value in scored if value > 0) / len(scored),
            "conceded_rate": sum(1 for value in conceded if value > 0) / len(conceded),
        }
    if isinstance(cache, dict):
        cache[cache_key] = profile
    return profile


def normalized_team_name_from_slug(slug):
    value = re.sub(r"[-_]+", " ", str(slug or ""))
    return normalized_team_name(value)



def team_full_time_profile(team_slug, cutoff, venue, cache=None):
    """Compute full-time goals scored/conceded rates from completed fixtures."""
    cache_key = f"FT:{cutoff.date().isoformat()}:{team_slug}"
    if isinstance(cache, dict) and cache_key in cache:
        return cache[cache_key]
    rows = _team_history_rows(team_slug, cutoff)
    scored, conceded = [], []
    team_name = normalized_team_name_from_slug(team_slug)
    team_aliases = team_name_aliases(team_name)
    for row in rows:
        home_match = bool(team_aliases & team_name_aliases(row["home"])) or team_name_similarity(row["home"], team_name) >= 0.90
        away_match = bool(team_aliases & team_name_aliases(row["away"])) or team_name_similarity(row["away"], team_name) >= 0.90
        if home_match:
            scored.append(row.get("ft_home")); conceded.append(row.get("ft_away"))
        elif away_match:
            scored.append(row.get("ft_away")); conceded.append(row.get("ft_home"))
    pairs = [(a,b) for a,b in zip(scored,conceded)
             if isinstance(a,int) and isinstance(b,int) and a >= 0 and b >= 0]
    profile = None if len(pairs) < MIN_HT_HISTORY else {
        "sample": len(pairs),
        "scored_avg": sum(a for a,_ in pairs)/len(pairs),
        "conceded_avg": sum(b for _,b in pairs)/len(pairs),
        "scored_rate": sum(a > 0 for a,_ in pairs)/len(pairs),
        "conceded_rate": sum(b > 0 for _,b in pairs)/len(pairs),
    }
    if isinstance(cache,dict): cache[cache_key]=profile
    return profile


def full_time_btts_probability(home_profile, away_profile):
    """Independent Poisson estimate for BTTS across the full match."""
    if not home_profile or not away_profile: return None
    lh=max(0.01,(home_profile["scored_avg"]+away_profile["conceded_avg"])/2)
    la=max(0.01,(away_profile["scored_avg"]+home_profile["conceded_avg"])/2)
    probability=(1-math.exp(-lh))*(1-math.exp(-la))
    factor=min(home_profile["sample"],away_profile["sample"])/HISTORY_MATCHES
    probability=0.5*probability+0.5*(probability*factor+0.48*(1-factor))
    return {
        "probability":max(0.0,min(0.95,probability)),
        "home_lambda":lh,"away_lambda":la,
        "home_sample":home_profile["sample"],"away_sample":away_profile["sample"],
        "home_scored_rate":home_profile["scored_rate"],
        "away_scored_rate":away_profile["scored_rate"],
        "home_conceded_rate":home_profile["conceded_rate"],
        "away_conceded_rate":away_profile["conceded_rate"],
    }


def first_half_btts_probability(home_profile, away_profile):
    """Independent Poisson estimate using first-half scoring/conceding history."""
    if not home_profile or not away_profile:
        return None
    home_lambda = max(0.01, (home_profile["scored_avg"] + away_profile["conceded_avg"]) / 2)
    away_lambda = max(0.01, (away_profile["scored_avg"] + home_profile["conceded_avg"]) / 2)
    probability = (1 - math.exp(-home_lambda)) * (1 - math.exp(-away_lambda))
    # Shrink extreme estimates slightly toward the observed baseline to reduce
    # overconfidence from small samples. This remains a model estimate.
    sample_factor = min(home_profile["sample"], away_profile["sample"]) / HISTORY_MATCHES
    probability = 0.5 * probability + 0.5 * (
        probability * sample_factor + 0.18 * (1 - sample_factor)
    )
    return {
        "probability": max(0.0, min(0.95, probability)),
        "home_lambda": home_lambda,
        "away_lambda": away_lambda,
        "home_sample": home_profile["sample"],
        "away_sample": away_profile["sample"],
        "home_scored_rate": home_profile["scored_rate"],
        "away_scored_rate": away_profile["scored_rate"],
        "home_conceded_rate": home_profile["conceded_rate"],
        "away_conceded_rate": away_profile["conceded_rate"],
    }


def extract_superbet_btts_first_half(event_detail):
    """Return only an active, actual Superbet YES quote for first-half BTTS."""
    def norm(value):
        value = str(value or "").replace("ł", "l").replace("Ł", "L")
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
        return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", value)).strip()

    rows = []
    market_keys = ("marketName", "market_name", "marketGroupName", "market_group_name",
                   "marketTitle", "market_title", "market", "marketGroup", "market_group", "title",
                   "period", "periodName", "period_name", "phase", "info", "marketInfo",
                   "market_info", "groupName", "group_name")
    selection_keys = ("name", "selectionName", "selection_name", "oddName",
                      "outcomeName", "label", "displayName")
    price_keys = ("price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec")

    def nested_market_text(value, depth=0):
        if depth > 3:
            return ""
        if isinstance(value, dict):
            parts = []
            for key, child in value.items():
                if child in (None, ""):
                    continue
                if isinstance(child, (dict, list)):
                    nested = nested_market_text(child, depth + 1)
                    if nested:
                        parts.append(nested)
                elif str(key).lower() not in {"id", "uuid", "price", "status", "code"}:
                    parts.append(str(child))
            return " ".join(parts)
        if isinstance(value, list):
            return " ".join(nested_market_text(child, depth + 1) for child in value)
        return str(value)

    def walk(node, inherited=""):
        if isinstance(node, list):
            for child in node:
                walk(child, inherited)
            return
        if not isinstance(node, dict):
            return
        local_parts = [
            str(node[k]) for k in market_keys
            if node.get(k) not in (None, "") and not isinstance(node.get(k), (dict, list))
        ]
        for nested_key in ("market", "marketGroup", "market_group", "period", "phase"):
            nested_value = node.get(nested_key)
            if isinstance(nested_value, (dict, list)):
                nested_text = nested_market_text(nested_value)
                if nested_text:
                    local_parts.append(nested_text)
        local = " ".join(local_parts)
        context = " ".join(part for part in (inherited, local) if part)
        if any(node.get(k) not in (None, "") for k in price_keys) and any(node.get(k) not in (None, "") for k in selection_keys):
            row = dict(node)
            row["_market_context"] = context
            rows.append(row)
        for value in node.values():
            if isinstance(value, (dict, list)):
                walk(value, context)

    walk(event_detail)
    candidates = []
    for row in rows:
        status = str(first(row, "status", "oddStatus", "state", default="")).lower()
        if status not in ("active", "opened", "open", "1", "true"):
            continue
        market = norm(" ".join([row.get("_market_context", "")] + [
            str(row.get(k, "")) for k in market_keys if row.get(k) not in (None, "")
        ]))
        # Both market identity and first-half period must be explicit.
        is_btts = ("obie druzyny strzela" in market or "both teams to score" in market
                   or re.search(r"\bbtts\b", market))
        is_first_half = any(token in market for token in
                            ("1 polowa", "pierwsza polowa", "first half", "1st half", "1 pol"))
        if not is_btts or not is_first_half or "2 polowa" in market or "second half" in market:
            continue
        selection = norm(first(row, *selection_keys, default=""))
        if selection not in ("tak", "yes", "true"):
            continue
        values = []
        invalid = False
        for key in price_keys:
            raw = row.get(key)
            if raw in (None, ""):
                continue
            try:
                value = float(str(raw).replace(",", "."))
            except (TypeError, ValueError):
                invalid = True
                break
            if not 1.01 <= value <= 1000:
                invalid = True
                break
            values.append(value)
        if invalid or not values or max(values) - min(values) > 0.005:
            continue
        candidates.append({
            "odds": values[0], "market": market, "selection": "Tak",
            "market_group_id": first(
                row, "marketGroupId", "market_group_id", "marketGroupID",
                "groupId", "group_id", "marketId", "market_id"
            ),
            "source": "Superbet",
            "updated_at": first(row.get("extra", {}), "feedPlatformTimestamp", "feedOriginTimestamp"),
        })
    if not candidates:
        sample = []
        seen = set()
        for row in rows:
            market_text = " ".join(str(row.get(k, "")) for k in market_keys if row.get(k) not in (None, ""))
            selection_text = str(first(row, *selection_keys, default=""))
            signature = (market_text, selection_text, str(first(row, *price_keys, default="")),
                         str(first(row, "status", "oddStatus", "state", default="")))
            if signature in seen:
                continue
            seen.add(signature)
            sample.append({
                "market": market_text[:160], "market_raw": row.get("market"),
                "market_group_raw": row.get("marketGroup", row.get("market_group")),
                "info_raw": row.get("info"), "period_raw": row.get("period"),
                "selection": selection_text[:50], "price": first(row, *price_keys),
                "status": first(row, "status", "oddStatus", "state"),
                "row_keys": sorted(key for key in row if not str(key).startswith("_")),
                "raw_sample": {key: value for key, value in row.items()
                               if not str(key).startswith("_")},
            })
            if len(sample) >= 10:
                break
        print("Superbet BTTS 1H — brak dopasowania; klucze eventu=" +
              json.dumps(sorted(event_detail.keys()) if isinstance(event_detail, dict) else [], ensure_ascii=False) +
              "; próbka rynków: " + json.dumps(sample, ensure_ascii=False)[:3200], flush=True)
        return None
    prices = {round(item["odds"], 3) for item in candidates}
    if len(prices) != 1:
        print(f"Superbet BTTS 1H: sprzeczne aktywne kursy {sorted(prices)} — odrzucam.", flush=True)
        return None
    return candidates[0]



def extract_superbet_1x2_full_time(event_detail):
    """Read the verified Polish Superbet full-time 1X2 market (group 547)."""
    market_keys = (
        "marketName", "market_name", "marketGroupName", "market_group_name",
        "marketTitle", "market_title", "market", "marketGroup", "market_group",
        "title", "groupName", "group_name",
    )
    selection_keys = (
        "name", "selectionName", "selection_name", "oddName",
        "outcomeName", "label", "displayName",
    )
    price_keys = ("price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec")
    group_keys = (
        "marketGroupId", "market_group_id", "marketGroupID",
        "groupId", "group_id", "marketId", "market_id",
    )

    def label(value):
        if isinstance(value, dict):
            return str(first(value, "name", "title", "label", "description", "displayName", default="") or "").strip()
        return str(value or "").strip()

    rows = []
    def walk(node, inherited_market="", inherited_group=None):
        if isinstance(node, list):
            for child in node:
                walk(child, inherited_market, inherited_group)
            return
        if not isinstance(node, dict):
            return
        local_market = " ".join(
            label(node.get(key)) for key in market_keys if node.get(key) not in (None, "")
        ).strip()
        market = local_market or inherited_market
        group_id = first(node, *group_keys, default=inherited_group)
        selection = next((label(node.get(key)) for key in selection_keys
                          if node.get(key) not in (None, "")), "")
        metadata = node.get("metadata")
        if not selection and isinstance(metadata, dict):
            selection = label(first(metadata, "name", "label", default=""))
        price = first(node, *price_keys, default=None)
        if selection and price not in (None, ""):
            rows.append({
                "market": market,
                "group": str(group_id) if group_id is not None else "",
                "selection": selection.strip().upper(),
                "price": price,
                "status": str(first(node, "status", "oddStatus", "state", default="")).strip().lower(),
            })
        for value in node.values():
            if isinstance(value, (dict, list)):
                walk(value, market, group_id)

    walk(event_detail)
    found = {"1": set(), "X": set(), "2": set()}
    for row in rows:
        market = re.sub(r"\\s+", " ", row["market"].strip().lower())
        if row["group"] != "547" or market not in {"mecz", "match"}:
            continue
        if row["selection"] not in found or row["status"] not in {"active", "opened", "open", "1", "true"}:
            continue
        try:
            price = float(str(row["price"]).replace(",", "."))
        except (TypeError, ValueError):
            continue
        if not 1.01 <= price <= 1000:
            continue
        found[row["selection"]].add(round(price, 3))

    if any(len(found[key]) != 1 for key in ("1", "X", "2")):
        print(
            "Superbet 1X2: brak kompletnego, jednoznacznego aktywnego rynku Mecz/grupa 547; "
            + json.dumps({key: sorted(values) for key, values in found.items()}, ensure_ascii=False),
            flush=True,
        )
        return None
    result = {key: next(iter(found[key])) for key in ("1", "X", "2")}
    return {"home": result["1"], "draw": result["X"], "away": result["2"], "market_group_id": 547}



def btts_1x2_market_gate(one_x_two):
    """Reject BTTS fixtures with a heavily priced underdog; fail closed without 1X2."""
    if not isinstance(one_x_two, dict):
        return False, "brak kompletnego, aktywnego rynku 1X2 Superbet"
    try:
        home_price = float(one_x_two["home"])
        away_price = float(one_x_two["away"])
    except (KeyError, TypeError, ValueError):
        return False, "nieprawidłowy rynek 1X2 Superbet"
    if home_price <= 1.0 or away_price <= 1.0:
        return False, "nieprawidłowe kursy 1X2 Superbet"
    underdog_price = max(home_price, away_price)
    underdog_side = "gospodarzy" if home_price > away_price else "gości"
    if underdog_price >= 6.00:
        return False, (
            f"odrzut 1X2: kurs na {underdog_side} {underdog_price:.2f} "
            ">= 6.00 — zbyt duża dysproporcja; nie typuję BTTS"
        )
    return True, ""


def extract_superbet_btts_full_time(event_detail):
    """Return one verified active YES quote from the full-match BTTS market only."""
    def norm(value):
        value = str(value or "").replace("ł", "l").replace("Ł", "L")
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
        return re.sub(r"\\s+", " ", re.sub(r"[^a-z0-9]+", " ", value)).strip()

    market_keys = (
        "marketName", "market_name", "marketGroupName", "market_group_name",
        "marketTitle", "market_title", "market", "marketGroup", "market_group",
        "title", "groupName", "group_name",
    )
    selection_keys = (
        "name", "selectionName", "selection_name", "oddName",
        "outcomeName", "label", "displayName",
    )
    price_keys = ("price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec")
    group_keys = (
        "marketGroupId", "market_group_id", "marketGroupID",
        "groupId", "group_id", "marketId", "market_id",
    )
    generic_market_labels = {"mecz", "match", "main", "glowne", "rynek", "market", "all markets"}
    info_keys = ("info", "marketInfo", "market_info")

    def label_text(value):
        if isinstance(value, dict):
            value = first(value, "name", "title", "label", "description", "displayName", default="")
        if isinstance(value, (list, tuple)):
            return " ".join(label_text(item) for item in value if item not in (None, ""))
        return str(value or "").strip()

    rows = []

    def walk(node, inherited_market="", inherited_group=None, inherited_period=""):
        if isinstance(node, list):
            for child in node:
                walk(child, inherited_market, inherited_group, inherited_period)
            return
        if not isinstance(node, dict):
            return

        local_labels = [
            label_text(node.get(key)) for key in market_keys
            if node.get(key) not in (None, "")
        ]
        local_labels = [value for value in local_labels if value]
        local_market = " ".join(local_labels)
        normalized_local = norm(local_market)
        local_info = " ".join(label_text(node.get(key)) for key in info_keys
                              if node.get(key) not in (None, ""))
        normalized_info = norm(local_info)
        info_is_btts_label = (
            "obie druzyny strzela" in normalized_info
            or "both teams to score" in normalized_info
            or re.search(r"\\bbtts\\b", normalized_info) is not None
        )
        # Generic wrappers such as "Mecz" must not erase a more specific
        # market name inherited from their parent. A specific child market
        # replaces the parent's label so neighbouring markets cannot leak in.
        context_market = inherited_market
        if local_market and normalized_local not in generic_market_labels:
            context_market = local_market
        # Superbet sometimes puts the actual market description in "info"
        # while marketName is only the generic category "Mecz". Inherit info
        # only when it explicitly names BTTS; selection descriptions such as
        # "Team wins the match" must never contaminate neighbouring rows.
        if info_is_btts_label:
            context_market = " ".join(part for part in (context_market, local_info) if part)

        group_id = first(node, *group_keys, default=inherited_group)
        period_values = [
            label_text(node.get(key)) for key in
            ("period", "periodName", "period_name", "phase", "phaseName", "phase_name")
            if node.get(key) not in (None, "")
        ]
        period_context = " ".join(x for x in (inherited_period, *period_values) if x)

        has_price = any(node.get(key) not in (None, "") for key in price_keys)
        has_selection = any(node.get(key) not in (None, "") for key in selection_keys)
        if has_price and has_selection:
            row = dict(node)
            row["_market_context"] = context_market
            row["_period_context"] = period_context
            row["_market_group_id"] = group_id
            rows.append(row)

        for value in node.values():
            if isinstance(value, (dict, list)):
                walk(value, context_market, group_id, period_context)

    walk(event_detail)

    candidates = []
    for row in rows:
        status = str(first(row, "status", "oddStatus", "state", default="")).strip().lower()
        if status not in {"active", "opened", "open", "1", "true"}:
            continue

        direct_market = " ".join(
            [label_text(row.get(key)) for key in market_keys + info_keys
             if row.get(key) not in (None, "")]
        )
        market = norm(" ".join(
            part for part in (row.get("_market_context", ""), direct_market, row.get("_period_context", ""))
            if part
        ))
        is_btts = (
            "obie druzyny strzela" in market
            or "both teams to score" in market
            or re.search(r"\\bbtts\\b", market) is not None
        )
        # Superbet also lists combination markets containing the words BTTS,
        # e.g. "BTTS + over 2.5", "BTTS or over 2.5", and "BTTS in either half".
        # Those are NOT the plain full-time BTTS market and must never compete
        # with the standalone market's price.
        # Strict allow-list: only the standalone full-match BTTS market.
        # Any extra condition or another market in the label is rejected.
        allowed_btts_words = {
            "mecz", "meczu", "caly", "calym", "spotkaniu", "w",
            "obie", "druzyny", "strzela", "gola", "gol",
            "both", "teams", "to", "score", "btts",
        }
        market_words = set(market.split())
        is_combined_market = not market_words.issubset(allowed_btts_words)
        is_first_half = any(token in market for token in (
            "1 polowa", "pierwsza polowa", "first half", "1st half", "1 pol",
            "half time", "halftime",
        ))
        is_second_half = any(token in market for token in (
            "2 polowa", "druga polowa", "second half", "2nd half",
        ))
        if not is_btts or is_combined_market or is_first_half or is_second_half:
            continue

        selection = norm(first(row, *selection_keys, default=""))
        if selection not in {"tak", "yes", "true"}:
            continue

        values = []
        invalid = False
        for key in price_keys:
            raw = row.get(key)
            if raw in (None, ""):
                continue
            try:
                value = float(str(raw).replace(",", "."))
            except (TypeError, ValueError):
                invalid = True
                break
            if not 1.01 <= value <= 1000:
                invalid = True
                break
            values.append(value)
        if invalid or not values or max(values) - min(values) > 0.005:
            continue

        candidates.append({
            "odds": values[0],
            "market": market,
            "selection": "Tak",
            "market_group_id": row.get("_market_group_id"),
            "source": "Superbet",
            "updated_at": first(row.get("extra", {}), "feedPlatformTimestamp", "feedOriginTimestamp"),
        })

    # There should be exactly one full-time BTTS YES price. Duplicate feed
    # rows in the same market are collapsed; competing groups/prices are not guessed.
    grouped = {}
    for item in candidates:
        key = str(item.get("market_group_id") or item["market"])
        grouped.setdefault(key, set()).add(round(item["odds"], 3))
    valid = [(key, prices) for key, prices in grouped.items() if len(prices) == 1]
    if len(valid) == 1:
        key, prices = valid[0]
        chosen_odds = next(iter(prices))
        chosen = next(item for item in candidates
                      if str(item.get("market_group_id") or item["market"]) == key
                      and round(item["odds"], 3) == chosen_odds)
        print(
            f"Superbet BTTS FT: potwierdzony rynek {chosen['market']} "
            f"@ {chosen['odds']:.2f}, grupa={chosen.get('market_group_id')}",
            flush=True,
        )
        return chosen

    if candidates:
        print(
            "Superbet BTTS FT: niejednoznaczne aktywne oferty Tak — "
            + json.dumps([
                {"market": item["market"], "group": item.get("market_group_id"), "odds": item["odds"]}
                for item in candidates[:12]
            ], ensure_ascii=False),
            flush=True,
        )
        return None

    sample = []
    for row in rows[:12]:
        sample.append({
            "market_context": row.get("_market_context"),
            "period_context": row.get("_period_context"),
            "group": row.get("_market_group_id"),
            "selection": first(row, *selection_keys),
            "price": first(row, *price_keys),
            "status": first(row, "status", "oddStatus", "state"),
            "row_keys": sorted(key for key in row if not str(key).startswith("_")),
        })
    print(
        "Superbet BTTS FT — brak dopasowania; klucze eventu="
        + json.dumps(sorted(event_detail.keys()) if isinstance(event_detail, dict) else [], ensure_ascii=False)
        + "; próbka ofert: " + json.dumps(sample, ensure_ascii=False)[:3200],
        flush=True,
    )
    return None


def send_prematch_over_15_ht_picks(state):
    today_date = now_local().date()
    today = today_date.isoformat()
    # New picks are restricted strictly to the current Warsaw-local calendar day.
    scan_dates = [today_date]
    print(
        f"Limit Over 1.5 HT: dziś {daily_sent_match_count(state, today)}/{MAX_DAILY_OVER_15_HT_PICKS}; "
        f"zakres kursu: {MIN_OVER_15_HT_ODDS:.2f}–{MAX_OVER_15_HT_ODDS:.2f}. Skanuję wyłącznie dzisiaj.",
        flush=True,
    )
    try:
        iddaa_predictions = iddaa_over_15_ht_predictions()
    except Exception as exc:
        print(f"IddaaOranTahmin niedostępne — nie wysyłam typów bez procentów: {type(exc).__name__}: {exc}", flush=True)
        return
    superbet_events = []
    for scan_day in scan_dates:
        superbet_events.extend(superbet_prematch_event_links(scan_day))
    fixtures = scheduled_fixtures_today(superbet_events, scan_dates)
    if not fixtures:
        print("Brak przyszłych spotkań Over 1.5 HT w dzisiejszym terminarzu.", flush=True)
        return
    # No historical team-form or head-to-head statistics are used for picks.
    # Open Matchday is used only for the fixture list and scheduled kickoff.
    open_matchday_data()
    event_by_id = {
        str(event.get("event_id")): event
        for event in superbet_events
        if event.get("event_id") not in (None, "")
    }
    pre_candidates = []
    rejected_duplicate = 0
    for match in fixtures:
        home, away = teams(match)
        kickoff = kickoff_datetime(match)
        slug = match.get("_bot_slug") or match_slug(match)
        if not kickoff or not slug or "-vs-" not in slug:
            continue
        fixture_day = kickoff.date().isoformat()
        identifier = match_identifier(match) or slug
        event_id = str(match.get("id", "")).removeprefix("superbet:")
        event = event_by_id.get(event_id)
        if not event:
            continue
        league_for_identity = (
            extract_superbet_competition_name(event)
            or first(match, "competition_name", "competition", "league_name", default="")
        )
        if isinstance(league_for_identity, dict):
            league_for_identity = first(league_for_identity, "name", "title", default="")
        if same_fixture_pick_exists(
            state, identifier, home, away,
            fixture_day, OVER_15_HT_MARKET, slug=slug,
            competition=str(league_for_identity or ""),
        ):
            rejected_duplicate += 1
            continue
        iddaa = match_iddaa_ht_prediction(home, away, kickoff, iddaa_predictions)
        if not iddaa or iddaa["probability"] < MIN_IDDAA_HT_PERCENT:
            continue
        # Candidate ranking is based only on Iddaa's published percentage.
        # No H2H, recent-form, team-history or Poisson calculations.
        pre_candidates.append({
            "match": match, "event": event, "event_id": event_id,
            "home": home, "away": away, "slug": slug,
            "id": identifier, "kickoff": kickoff,
            "iddaa": iddaa,
        })

    pre_candidates.sort(key=lambda item: (
        -item["iddaa"]["probability"],
        item["kickoff"],
    ))
    DETAIL_SHORTLIST_SIZE = 20
    shortlisted = pre_candidates[:DETAIL_SHORTLIST_SIZE]
    print(
        f"Over 1.5 HT szybki wybór: terminarz={len(fixtures)}, "
        f"spełnia próg Iddaa={len(pre_candidates)}, "
        f"szczegółowa analiza maksymalnie={len(shortlisted)}, "
        f"duplikaty={rejected_duplicate}. Bez historii drużyn i H2H.",
        flush=True,
    )
    if not shortlisted:
        print("Over 1.5 HT: brak meczów spełniających próg Iddaa.", flush=True)
        return

    # The only probability used in selection and reporting is Iddaa's value.
    for item in shortlisted:
        item["estimate"] = {
            "probability": float(item["iddaa"]["probability"]) / 100.0,
            "home_sample": 0,
            "away_sample": 0,
            "method": "Iddaa only; historical team statistics disabled",
        }

    event_details = {}
    def fetch_event_detail(event_id):
        return event_id, superbet_event_detail(event_id)

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [
            executor.submit(fetch_event_detail, item["event_id"])
            for item in shortlisted
        ]
        for future in as_completed(futures):
            try:
                event_id, detail = future.result()
                event_details[str(event_id)] = detail
            except Exception as exc:
                print(
                    f"Superbet: błąd pobierania szczegółów shortlisty: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )

    print(
        f"Superbet: pobrano szczegóły {len(event_details)}/{len(shortlisted)} "
        "wybranych kandydatów (zamiast całej oferty).",
        flush=True,
    )

    def analyze_fixture(index_match):
        index, item = index_match
        match = item["match"]
        home, away = item["home"], item["away"]
        kickoff, slug = item["kickoff"], item["slug"]
        event = item["event"]
        detail = event_details.get(item["event_id"])
        if not detail:
            print(f"[{index}] Brak szczegółów Superbet: {home} - {away}", flush=True)
            return None
        try:
            quote = extract_superbet_over_15_ht(detail)
            if not quote:
                print(f"[{index}] Brak aktywnego kursu Superbet Over 1.5 HT: {home} - {away}", flush=True)
                return None
            if not MIN_OVER_15_HT_ODDS <= quote["odds"] <= MAX_OVER_15_HT_ODDS:
                print(
                    f"[{index}] Kurs Over 1.5 HT {quote['odds']:.2f} poza zakresem "
                    f"{MIN_OVER_15_HT_ODDS:.2f}–{MAX_OVER_15_HT_ODDS:.2f}: {home} - {away}.",
                    flush=True,
                )
                return None
            estimate = item["estimate"]
            league = (
                extract_superbet_competition_name(event)
                or first(match, "competition_name", "competition", "league_name", default="Liga nieznana")
            )
            if isinstance(league, dict):
                league = first(league, "name", "title", default="Liga nieznana")
            league = format_fixture_competition(str(league), home, away)
            return {
                "match": match, "home": home, "away": away, "slug": slug,
                "id": item["id"], "kickoff": kickoff,
                "league": str(league), "event": event, "quote": quote,
                "estimate": estimate, "iddaa": item["iddaa"],
            }
        except Exception as exc:
            print(f"[{index}] Analiza kursu {home} - {away}: {type(exc).__name__}: {exc}", flush=True)
            return None

    indexed_fixtures = list(enumerate(shortlisted, 1))
    analyzed = [analyze_fixture(item) for item in indexed_fixtures]
    candidates = [candidate for candidate in analyzed if candidate]
    print(
        f"Ranking Over 1.5 HT zakończony: {len(candidates)} kandydatów z aktywnym "
        f"rynkiem i kursem {MIN_OVER_15_HT_ODDS:.2f}–{MAX_OVER_15_HT_ODDS:.2f}; "
        f"bez analizy historii, sprawdzono {len(shortlisted)} z {len(fixtures)} meczów.",
        flush=True,
    )
    # Prioritize today's fixtures, then the strongest Iddaa percentage.
    # Deliver at most one pick per workflow run (cron runs every five minutes)
    # to stay below Telegram group/channel flood limits.
    candidates.sort(key=lambda item: (item["kickoff"].date(), -item["iddaa"]["probability"], -item["estimate"]["probability"]))
    for candidate in candidates:
        candidate_day = candidate["kickoff"].date().isoformat()
        day_count = daily_sent_match_count(state, candidate_day)
        if day_count >= MAX_DAILY_OVER_15_HT_PICKS:
            print(
                f"Limit {MAX_DAILY_OVER_15_HT_PICKS} Over 1.5 HT osiągnięty dla {candidate_day}; "
                f"pomijam {candidate['home']} - {candidate['away']}.",
                flush=True,
            )
            continue
        # Last-moment independent price refresh; never reuse a stale or guessed quote.
        try:
            final_detail = superbet_event_detail(candidate["event"]["event_id"])
            final_quote = extract_superbet_over_15_ht(final_detail)
        except Exception as exc:
            print(f"Końcowa kontrola Superbet nieudana: {type(exc).__name__}: {exc}", flush=True)
            continue
        if not final_quote:
            print(f"Brak aktualnego kursu Over 1.5 HT dla {candidate['home']} - {candidate['away']}; pomijam.", flush=True)
            continue
        if not MIN_OVER_15_HT_ODDS <= final_quote["odds"] <= MAX_OVER_15_HT_ODDS:
            print(f"Końcowy kurs Over 1.5 HT {final_quote['odds']:.2f} poniżej minimum {MIN_OVER_15_HT_ODDS:.2f}: {candidate['home']} - {candidate['away']}; BLOKADA wysyłki.", flush=True)
            continue
        if abs(final_quote["odds"] - candidate["quote"]["odds"]) > 0.005:
            print(f"Kurs Over 1.5 HT zmienił się dla {candidate['home']} - {candidate['away']}; pomijam i sprawdzę ponownie.", flush=True)
            continue
        estimate = candidate["estimate"]
        probability = float(candidate["iddaa"]["probability"])
        bet_url = superbet_btts_full_time_url(
            candidate["event"]["url"], final_quote
        )
        if not bet_url:
            print(
                f"Pomijam {candidate['home']} - {candidate['away']}: "
                "brak potwierdzonego linku do grupy Over 1.5 HT w Superbet.",
                flush=True,
            )
            continue
        pick = {
            "key": f"{candidate['id']}:{OVER_15_HT_MARKET}",
            "id": candidate["id"], "slug": candidate["slug"],
            "home": candidate["home"], "away": candidate["away"],
            "league": candidate["league"],
            "competition_category": fixture_category_signature(
                candidate["home"], candidate["away"], candidate["league"]
            ),
            "date": candidate_day,
            "kickoff_time": candidate["kickoff"].isoformat(),
            "market": OVER_15_HT_MARKET, "stake": STAKE,
            "odds": final_quote["odds"], "odds_source": "Superbet",
            "odds_market": final_quote["market"],
            "odds_updated_at": final_quote.get("updated_at"),
            "superbet_url": bet_url,
            "probability": float(candidate["iddaa"]["probability"]), "iddaa_probability": candidate["iddaa"]["probability"], "iddaa_source_odds": candidate["iddaa"].get("source_odds"), "probability_method": "Iddaa HT Over 1.5 only; no team-history or H2H statistics",
            "model_inputs": estimate, "iddaa_source": "https://www.iddaaorantahmin.com/en/soccer-odds-analysis/ht-over-1-5-goals-tips", "goal_line": 1.5, "settled": False,
            "delivery_status": "pending",
        }
        state.setdefault("picks", []).append(pick)
        if not isinstance(state.get("duplicate_guard"), list):
            state["duplicate_guard"] = []
        state["duplicate_guard"].append(pick)
        save_state(state)
        try:
            payout = calculate_bet_result(STAKE, final_quote["odds"])
            kickoff_text = candidate["kickoff"].strftime("%H:%M")
            message = (
                f"🕒 START GODZINA {kickoff_text} CZASU POLSKIEGO\n"
                f"🎯 OVER 1.5 GOLA W 1. POŁOWIE (HT)\n"
                f"⚽ {candidate['home']} – {candidate['away']}\n"
                f"🏆 Liga: {candidate['league']}\n"
                f"📈 Kurs Superbet: {final_quote['odds']:.2f}\n"
                f"📊 Procent iddaaorantahmin: {probability:.0f}%\n"
                f"Stawka: {STAKE:.2f} zł | Potencjalna wypłata po podatku: {payout['payout']:.2f} zł\n"
                f"Selekcja: procent Iddaa + kurs Superbet; bez statystyk historii drużyn\n"
                f"👉 OTWÓRZ OVER 1.5 HT W SUPERBET: {bet_url}\n"
                f"Dane meczowe: Open Matchday — https://github.com/oladeeayo/open-matchday"
            )
            image_cursor = int(state.get("btts_image_cursor", 0)) % len(BTTS_IMAGE_POOL)
            image_url = BTTS_IMAGE_POOL[image_cursor]
            response = telegram_btts_ft(message, image_url)
            state["btts_image_cursor"] = (image_cursor + 1) % len(BTTS_IMAGE_POOL)
            telegram_result = response.get("result", []) if isinstance(response, dict) else []
            if isinstance(telegram_result, list) and telegram_result:
                pick["telegram_message_id"] = telegram_result[0].get("message_id")
            elif isinstance(telegram_result, dict):
                pick["telegram_message_id"] = telegram_result.get("message_id")
            pick["delivery_status"] = "sent"
            pick["sent_at"] = now_local().isoformat()
            save_state(state)
            print(f"WYSŁANO Over 1.5 HT: {candidate['home']} - {candidate['away']} @ {final_quote['odds']:.2f}, P={probability}%", flush=True)
            break
        except Exception as exc:
            pick["delivery_status"] = "failed"
            pick["delivery_error"] = f"{type(exc).__name__}: {exc}"
            save_state(state)
            print(f"Telegram Over 1.5 HT nieudany: {type(exc).__name__}: {exc}", flush=True)
            # Stop after any Telegram delivery error; do not flood the channel.
            # The failed fixture remains retryable on the next scheduled scan.
            break



# Separate quota for the independent Over 1.5 HT scanner; BTTS FT keeps its own four-pick cap.
MAX_DAILY_OVER_15_HT_PICKS = 20


def btts_value_assessment(model_probability, odds, reliability=0.0):
    """Estimate a preliminary BTTS price edge; this is not a no-vig market consensus."""
    try:
        probability = float(model_probability)
        price = float(odds)
        sample_reliability = float(reliability)
    except (TypeError, ValueError):
        return None
    if not (0.0 < probability < 1.0 and price >= 1.01):
        return None
    implied_probability = 1.0 / price
    edge = probability - implied_probability
    expected_roi = probability * price - 1.0
    fair_odds = 1.0 / probability
    is_value = (
        probability >= 0.56 and edge >= 0.05
        and expected_roi >= 0.08 and sample_reliability >= 0.50
    )
    return {
        "model_probability": probability,
        "bookmaker_implied_probability": implied_probability,
        "fair_odds": fair_odds,
        "edge": edge,
        "expected_roi": expected_roi,
        "sample_reliability": sample_reliability,
        "is_value": is_value,
        "method": "single_bookmaker_yes_price_preliminary_no_vig_unavailable",
    }


def btts_value_gate(model_probability, odds, min_probability=0.56, min_edge=0.05,
                    reliability=0.50, sample_reliability=0.0):
    assessment = btts_value_assessment(model_probability, odds, sample_reliability)
    return bool(
        assessment
        and assessment["model_probability"] >= min_probability
        and assessment["edge"] >= min_edge
        and assessment["sample_reliability"] >= reliability
        and assessment["expected_roi"] >= 0.08
    )


def btts_venue_fallback(overall, venue, minimum_venue_sample=2):
    """Use overall team form when venue history is sparse, retaining the true venue sample for reliability."""
    if int(venue.get("played", 0) or 0) >= minimum_venue_sample:
        return dict(venue), False
    fallback = dict(overall)
    # Keep the actual home/away sample size so the probability model discounts
    # the estimate instead of pretending overall matches were played at this venue.
    fallback["played"] = int(venue.get("played", 0) or 0)
    return fallback, True


def btts_probability_estimate(home_all, away_all, home_venue, away_venue):
    """Conservative BTTS estimate with empirical-Bayes smoothing for small samples."""
    def clamp(value, low=0.0, high=1.0):
        return max(low, min(high, float(value)))

    def beta_rate(rate, sample, prior_rate=0.50, prior_matches=8.0):
        # A fixed prior prevents 1/1 or 0/1 samples from dominating the estimate.
        n = max(0.0, float(sample or 0))
        return (clamp(rate) * n + prior_rate * prior_matches) / (n + prior_matches)

    venue_home_n = home_venue["played"]
    venue_away_n = away_venue["played"]
    season_home_n = home_all["played"]
    season_away_n = away_all["played"]
    venue_rate = (
        beta_rate(home_venue["btts"], venue_home_n)
        + beta_rate(away_venue["btts"], venue_away_n)
    ) / 2.0
    season_rate = (
        beta_rate(home_all["btts"], season_home_n)
        + beta_rate(away_all["btts"], season_away_n)
    ) / 2.0
    home_recent = beta_rate(
        home_all["last5"] / max(1, home_all["last5_played"]),
        home_all["last5_played"], prior_matches=3.0,
    )
    away_recent = beta_rate(
        away_all["last5"] / max(1, away_all["last5_played"]),
        away_all["last5_played"], prior_matches=3.0,
    )
    recent_rate = (home_recent + away_recent) / 2.0

    def smoothed_goals(rate, sample, prior=1.20, prior_matches=5.0):
        n = max(0.0, float(sample or 0))
        return (max(0.0, float(rate or 0.0)) * n + prior * prior_matches) / (n + prior_matches)

    # Venue-specific scoring/conceding rates are blended with recent overall
    # form, but each rate is shrunk toward a conservative 1.20-goal prior.
    home_attack = 0.40 * smoothed_goals(home_venue["goals_for_avg"], venue_home_n) + 0.60 * smoothed_goals(home_all.get("last5_goals_for_avg", home_all["goals_for_avg"]), home_all["last5_played"])
    away_attack = 0.40 * smoothed_goals(away_venue["goals_for_avg"], venue_away_n) + 0.60 * smoothed_goals(away_all.get("last5_goals_for_avg", away_all["goals_for_avg"]), away_all["last5_played"])
    home_defence = 0.40 * smoothed_goals(home_venue["goals_against_avg"], venue_home_n) + 0.60 * smoothed_goals(home_all.get("last5_goals_against_avg", home_all["goals_against_avg"]), home_all["last5_played"])
    away_defence = 0.40 * smoothed_goals(away_venue["goals_against_avg"], venue_away_n) + 0.60 * smoothed_goals(away_all.get("last5_goals_against_avg", away_all["goals_against_avg"]), away_all["last5_played"])
    lambda_home = max(0.05, (home_attack + away_defence) / 2.0)
    lambda_away = max(0.05, (away_attack + home_defence) / 2.0)
    poisson_rate = (1.0 - math.exp(-lambda_home)) * (1.0 - math.exp(-lambda_away))
    raw_probability = 0.40 * venue_rate + 0.25 * season_rate + 0.20 * recent_rate + 0.15 * poisson_rate

    overall_sample = min(season_home_n, season_away_n)
    venue_sample = min(venue_home_n, venue_away_n)
    reliability = min(1.0, overall_sample / 8.0) * (0.75 + 0.25 * min(1.0, venue_sample / 5.0))
    probability = 0.50 + reliability * (raw_probability - 0.50)

    # Shot-volume data is only a tiny corroborating signal, never a substitute
    # for goals and never allowed to move the estimate by more than 1.5 pp.
    shots_sample = min(home_all["shots_sample"], away_all["shots_sample"])
    shots_on_target_sample = min(home_all["shots_on_target_sample"], away_all["shots_on_target_sample"])
    corners_sample = min(home_all["corners_sample"], away_all["corners_sample"])
    activity_adjustment = 0.0
    if shots_sample >= 3:
        average_shots = (home_all["shots_avg"] + away_all["shots_avg"]) / 2.0
        activity_adjustment += max(-0.004, min(0.004, (average_shots - 10.0) * 0.0007))
    if shots_on_target_sample >= 3:
        average_sot = (home_all["shots_on_target_avg"] + away_all["shots_on_target_avg"]) / 2.0
        activity_adjustment += max(-0.007, min(0.007, (average_sot - 3.0) * 0.003))
    if corners_sample >= 3:
        average_corners = (home_all["corners_avg"] + away_all["corners_avg"]) / 2.0
        activity_adjustment += max(-0.003, min(0.003, (average_corners - 4.5) * 0.0007))
    activity_adjustment = max(-0.015, min(0.015, activity_adjustment))
    probability = clamp(probability + activity_adjustment, 0.01, 0.90)

    return {
        "probability": probability,
        "raw_probability": clamp(raw_probability, 0.01, 0.90),
        "poisson_probability": poisson_rate,
        "lambda_home": lambda_home,
        "lambda_away": lambda_away,
        "venue_rate": venue_rate,
        "season_rate": season_rate,
        "recent_rate": recent_rate,
        "reliability": reliability,
        "shots_sample": shots_sample,
        "shots_on_target_sample": shots_on_target_sample,
        "corners_sample": corners_sample,
        "activity_adjustment": activity_adjustment,
    }


def btts_opponent_strength_adjustment(results, home, away, cutoff, season_start, league):
    """Small, bounded adjustment based on the current competition's opponents' points per game."""
    league_key = re.sub(r"[^a-z0-9]+", "", str(league or "").casefold())
    competition = []
    for row in results or []:
        try:
            played = datetime.fromisoformat(str(row.get("date", ""))[:10]).date()
            hg, ag = as_int(row.get("ft_home")), as_int(row.get("ft_away"))
        except (TypeError, ValueError):
            continue
        if not (season_start <= played < cutoff) or hg is None or ag is None:
            continue
        row_league = str(row.get("_league") or "").casefold()
        row_key = re.sub(r"[^a-z0-9]+", "", row_league + " " + str(row.get("_folder") or "").casefold())
        if league_key and not (league_key in row_key or row_key in league_key):
            continue
        h, a = str(row.get("home") or "").strip(), str(row.get("away") or "").strip()
        if h and a:
            competition.append((h, a, hg, ag))

    if len(competition) < 8:
        return {"adjustment": 0.0, "home_opponent_ppg": None,
                "away_opponent_ppg": None, "league_average_ppg": None,
                "sample_home": 0, "sample_away": 0}

    table = {}
    for h, a, hg, ag in competition:
        for name, scored, conceded, points in (
            (h, hg, ag, 3 if hg > ag else 1 if hg == ag else 0),
            (a, ag, hg, 3 if ag > hg else 1 if hg == ag else 0),
        ):
            key = re.sub(r"[^a-z0-9]+", "", name.casefold())
            entry = table.setdefault(key, {"played": 0, "points": 0, "gd": 0})
            entry["played"] += 1
            entry["points"] += points
            entry["gd"] += scored - conceded

    if len(table) < 4:
        return {"adjustment": 0.0, "home_opponent_ppg": None,
                "away_opponent_ppg": None, "league_average_ppg": None,
                "sample_home": 0, "sample_away": 0}

    ratings = {key: value["points"] / value["played"]
               for key, value in table.items() if value["played"] >= 2}
    if len(ratings) < 4:
        return {"adjustment": 0.0, "home_opponent_ppg": None,
                "away_opponent_ppg": None, "league_average_ppg": None,
                "sample_home": 0, "sample_away": 0}
    league_average = sum(ratings.values()) / len(ratings)

    def opponent_average(team):
        selected = []
        for h, a, _hg, _ag in competition:
            if team_name_similarity(h, team) >= 0.83:
                opponent = re.sub(r"[^a-z0-9]+", "", a.casefold())
            elif team_name_similarity(a, team) >= 0.83:
                opponent = re.sub(r"[^a-z0-9]+", "", h.casefold())
            else:
                continue
            if opponent in ratings:
                selected.append(ratings[opponent])
        selected = selected[-5:]
        return (sum(selected) / len(selected), len(selected)) if selected else (None, 0)

    home_ppg, home_n = opponent_average(home)
    away_ppg, away_n = opponent_average(away)
    if home_n < 3 or away_n < 3:
        adjustment = 0.0
    else:
        difference = ((home_ppg + away_ppg) / 2.0) - league_average
        adjustment = max(-0.015, min(0.015, difference * 0.025))
    return {"adjustment": adjustment, "home_opponent_ppg": home_ppg,
            "away_opponent_ppg": away_ppg, "league_average_ppg": league_average,
            "sample_home": home_n, "sample_away": away_n}


def openfootball_season_key(current=None):
    current = current or now_local()
    return f"{current.year}-{str(current.year + 1)[-2:]}" if current.month >= 7 else f"{current.year - 1}-{str(current.year)[-2:]}"

def openfootball_text_match_rows(repo, path, raw_text, season):
    """Parse OpenFootball Football.TXT fixtures with completed full-time scores."""
    rows = []
    current_day = None
    league = path.rsplit('/', 1)[-1].replace('.txt', '').replace('_', ' ')
    for line in raw_text.splitlines():
        header = re.match(r'^\s*=\s*(.+?)\s*$', line)
        if header:
            league = header.group(1).strip()
            continue
        date_match = re.match(r'^\s{2,}(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+([A-Z][a-z]{2})\s+(\d{1,2})(?:\s+(\d{4}))?\s*$', line)
        if date_match:
            month_name, day_text, year_text = date_match.groups()
            try:
                month = datetime.strptime(month_name, '%b').month
                if year_text:
                    year = int(year_text)
                elif '-' in season:
                    first_year = int(season.split('-', 1)[0])
                    year = first_year + (1 if month < 7 else 0)
                else:
                    year = int(season)
                current_day = datetime(year, month, int(day_text)).date().isoformat()
            except ValueError:
                current_day = None
            continue
        if not current_day:
            continue
        match = re.match(r'^\s{4,}(?:(\d{1,2}:\d{2})\s+)?(.+?)\s+v\s+(.+?)\s{2,}(\d+)-(\d+)(?:\s+\((\d+)-(\d+)\))?\s*$', line)
        if not match:
            continue
        _clock, home, away, home_goals, away_goals, ht_home, ht_away = match.groups()
        rows.append({
            'date': current_day,
            'home': home.strip(),
            'away': away.strip(),
            'ft_home': int(home_goals),
            'ft_away': int(away_goals),
            'ht_home': int(ht_home) if ht_home is not None else None,
            'ht_away': int(ht_away) if ht_away is not None else None,
            '_league': league,
            '_folder': f'openfootball:{repo}:{path}',
            '_source': 'OpenFootball',
        })
    return rows


def openfootball_text_results(season, force_refresh=False):
    """Load completed Football.TXT results across public OpenFootball repositories; cache for 20h."""
    global _OPENFOOTBALL_TEXT_CACHE
    if _OPENFOOTBALL_TEXT_CACHE is not None:
        return _OPENFOOTBALL_TEXT_CACHE

    cache_path = Path("data/openfootball_text_cache.json")
    cached = {}
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        fetched_at = datetime.fromisoformat(str(cached.get("fetched_at", "")).replace("Z", "+00:00"))
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - fetched_at.astimezone(timezone.utc)).total_seconds()
        if not force_refresh and cached.get("season") == season and age < 72000 and isinstance(cached.get("results"), list):
            _OPENFOOTBALL_TEXT_CACHE = cached["results"]
            print(f"OpenFootball TXT: cache {len(_OPENFOOTBALL_TEXT_CACHE)} wyników, sezon {season}.", flush=True)
            return _OPENFOOTBALL_TEXT_CACHE
    except (OSError, ValueError, TypeError, AttributeError):
        cached = {}

    jobs = []
    errors = []
    if '-' in season:
        first_year = int(season.split('-', 1)[0])
        target_seasons = (season, f'{first_year - 1}-{str(first_year)[-2:]}')
    else:
        target_seasons = (season, str(int(season) - 1))
    for repo in OPENFOOTBALL_REPOS:
        try:
            response = requests.get(
                f'https://api.github.com/repos/openfootball/{repo}/git/trees/master?recursive=1',
                headers=HEADERS,
                timeout=25,
            )
            response.raise_for_status()
            tree = response.json().get('tree', [])
            for item in tree:
                path = str(item.get('path') or '')
                if item.get('type') != 'blob' or not path.lower().endswith('.txt'):
                    continue
                matching_season = next((
                    target for target in target_seasons
                    if target in path or (
                        '-' not in target
                        and re.search(r'(^|[/_-])' + re.escape(target) + r'([/_-]|\\.)', path) is not None
                    )
                ), None)
                # Include historical Asian competitions from 2025 onward,
                # even when their season filename does not match the current
                # European season key (for example asia/japan/2025_jp1.txt).
                if matching_season is None and (
                    path.lower().startswith(('asia/', 'middle-east/'))
                ):
                    year_match = re.search(r'(20\d{2})', path)
                    if year_match and int(year_match.group(1)) >= 2025:
                        matching_season = year_match.group(1)
                if matching_season:
                    jobs.append((repo, path, matching_season))
        except Exception as exc:
            errors.append(f'{repo} tree: {type(exc).__name__}: {exc}')

    rows = []

    def fetch_one(job):
        repo, path, file_season = job
        url = f'https://raw.githubusercontent.com/openfootball/{repo}/master/{path}'
        response = requests.get(url, headers=HEADERS, timeout=25)
        response.raise_for_status()
        return openfootball_text_match_rows(repo, path, response.text, file_season)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(fetch_one, job): job for job in jobs}
        for future in as_completed(futures):
            try:
                rows.extend(future.result())
            except Exception as exc:
                repo_name, file_path, _file_season = futures[future]
                errors.append(f'{repo_name}/{file_path}: {type(exc).__name__}: {exc}')

    print(
        f'OpenFootball TXT: sprawdził {len(jobs)} plików w {len(OPENFOOTBALL_REPOS)} repozytoriach; '
        f'wyników FT: {len(rows)}.',
        flush=True,
    )
    if errors:
        print('OpenFootball TXT: część źródeł pominięta: ' + '; '.join(errors[:12]), flush=True)
    if rows:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "season": season,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "results": rows,
        }, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache_path)
    elif isinstance(cached.get("results"), list) and cached["results"]:
        rows = cached["results"]
        print(f"OpenFootball TXT: źródło niedostępne, używam cache {len(rows)} wyników.", flush=True)

    _OPENFOOTBALL_TEXT_CACHE = rows
    return rows


ASIA_RESULTS_PATH = Path("data/asia_results.json")
ASIA_RESULTS_BACKFILL_START = date(2025, 1, 1)


def is_asian_openfootball_result(row):
    folder = str(row.get("_folder") or "").casefold().replace("\\", "/")
    return (
        "openfootball:world:asia/" in folder
        or "openfootball:world:middle-east/" in folder
        or folder.startswith("asia/")
        or folder.startswith("middle-east/")
    )


def asia_result_key(row):
    try:
        day = datetime.fromisoformat(str(row.get("date", ""))[:10]).date().isoformat()
    except (TypeError, ValueError):
        return None
    home = normalized_team_name(row.get("home"))
    away = normalized_team_name(row.get("away"))
    league = re.sub(r"[^a-z0-9]+", "", str(row.get("league") or row.get("_league") or "").casefold())
    if not day or not home or not away:
        return None
    return "|".join((day, league, home, away))


def persist_asia_results_database(source_rows):
    """Persist a rolling Asian-football results history without replacing older rows."""
    cutoff = ASIA_RESULTS_BACKFILL_START
    try:
        stored = json.loads(ASIA_RESULTS_PATH.read_text(encoding="utf-8"))
        if not isinstance(stored, dict):
            stored = {}
    except (OSError, ValueError, TypeError):
        stored = {}

    merged = {}
    old_rows = stored.get("results", [])
    for row in old_rows if isinstance(old_rows, list) else []:
        if isinstance(row, dict):
            key = asia_result_key(row)
            if key:
                merged[key] = row

    added = updated = 0
    for row in source_rows or []:
        if not isinstance(row, dict) or not is_asian_openfootball_result(row):
            continue
        try:
            played = datetime.fromisoformat(str(row.get("date", ""))[:10]).date()
        except (TypeError, ValueError):
            continue
        if played < cutoff or played > now_local().date():
            continue
        key = asia_result_key(row)
        if not key:
            continue
        previous = merged.get(key)
        clean = {
            "date": played.isoformat(),
            "home": str(row.get("home") or "").strip(),
            "away": str(row.get("away") or "").strip(),
            "ft_home": as_int(row.get("ft_home")),
            "ft_away": as_int(row.get("ft_away")),
            "ht_home": as_int(row.get("ht_home")),
            "ht_away": as_int(row.get("ht_away")),
            "league": str(row.get("_league") or row.get("league") or "Azja — liga nieustalona"),
            "source": str(row.get("_source") or row.get("source") or "OpenFootball"),
            "source_path": str(row.get("_folder") or row.get("source_path") or ""),
        }
        if previous is None:
            merged[key] = clean
            added += 1
        elif (previous.get("ft_home"), previous.get("ft_away")) != (clean["ft_home"], clean["ft_away"]):
            merged[key] = clean
            updated += 1

    results = sorted(merged.values(), key=lambda item: (item.get("date", ""), item.get("league", ""), item.get("home", "")))
    ASIA_RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "provider": "OpenFootball",
        "license": "CC0-1.0",
        "backfill_start": ASIA_RESULTS_BACKFILL_START.isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "results_count": len(results),
        "results": results,
    }
    tmp = ASIA_RESULTS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ASIA_RESULTS_PATH)
    print(
        f"AZJA: baza trwała {len(results)} wyników od {ASIA_RESULTS_BACKFILL_START.isoformat()} "
        f"(nowe: {added}, korekty: {updated}).",
        flush=True,
    )
    return results


def load_asia_results_database():
    try:
        payload = json.loads(ASIA_RESULTS_PATH.read_text(encoding="utf-8"))
        rows = payload.get("results", []) if isinstance(payload, dict) else []
        return [
            {
                "date": row.get("date"), "home": row.get("home"), "away": row.get("away"),
                "ft_home": row.get("ft_home"), "ft_away": row.get("ft_away"),
                "ht_home": row.get("ht_home"), "ht_away": row.get("ht_away"),
                "_league": row.get("league"), "_folder": row.get("source_path"),
                "_source": row.get("source") or "OpenFootball Asia database",
            }
            for row in rows if isinstance(row, dict)
        ]
    except (OSError, ValueError, TypeError):
        return []


def refresh_asia_results_database():
    """Refresh public OpenFootball sources and persist the rolling Asian results database."""
    rows = openfootball_text_results(openfootball_season_key(), force_refresh=True)
    return persist_asia_results_database(rows)


def openfootball_btts_results(force_refresh=False):
    """Load CC0 OpenFootball match results for selected leagues; cache for 20h."""
    global _OPENFOOTBALL_CACHE
    if _OPENFOOTBALL_CACHE is not None and not force_refresh:
        return _OPENFOOTBALL_CACHE
    season = openfootball_season_key()
    cache_path = Path("data/openfootball_cache.json")
    cached = {}
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        fetched_at = datetime.fromisoformat(str(cached.get("fetched_at", "")).replace("Z", "+00:00"))
        if fetched_at.tzinfo is None: fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - fetched_at.astimezone(timezone.utc)).total_seconds()
        if not force_refresh and cached.get("season") == season and age < 72000 and isinstance(cached.get("results"), list):
            _OPENFOOTBALL_CACHE = cached["results"]
            print(f"OpenFootball: cache {len(_OPENFOOTBALL_CACHE)} wyników, sezon {season}.", flush=True)
            return _OPENFOOTBALL_CACHE
    except (OSError, ValueError, TypeError, AttributeError):
        cached = {}
    results, errors = [], []
    for filename in OPENFOOTBALL_FILES:
        try:
            response = requests.get(f"{OPENFOOTBALL_BASE}/{season}/{filename}", headers=HEADERS, timeout=8)
            if response.status_code == 404: continue
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("matches"), list): raise ValueError("nieprawidłowy JSON")
            league = str(payload.get("name") or filename)
            for match in payload["matches"]:
                if not isinstance(match, dict): continue
                score = match.get("score") if isinstance(match.get("score"), dict) else {}
                ft = score.get("ft")
                if not isinstance(ft, list) or len(ft) != 2: continue
                try:
                    hg, ag = int(ft[0]), int(ft[1])
                    match_day = datetime.fromisoformat(str(match.get("date", ""))[:10]).date()
                except (TypeError, ValueError): continue
                home, away = str(match.get("team1") or "").strip(), str(match.get("team2") or "").strip()
                if not home or not away or hg < 0 or ag < 0: continue
                ht = score.get("ht"); ht_home = ht_away = None
                if isinstance(ht, list) and len(ht) == 2:
                    try: ht_home, ht_away = int(ht[0]), int(ht[1])
                    except (TypeError, ValueError): pass
                results.append({"date": match_day.isoformat(), "home": home, "away": away, "ft_home": hg, "ft_away": ag, "ht_home": ht_home, "ht_away": ht_away, "_league": league, "_folder": "openfootball", "_source": "OpenFootball"})
        except Exception as exc: errors.append(f"{filename}: {type(exc).__name__}: {exc}")
    if not results:
        stale = cached.get("results") if isinstance(cached, dict) else None
        if isinstance(stale, list) and stale:
            _OPENFOOTBALL_CACHE = stale
            print(f"OpenFootball: źródło niedostępne, używam cache {len(stale)} wyników.", flush=True)
            return stale
        raise RuntimeError("OpenFootball nie zwrócił wyników: " + "; ".join(errors))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"season": season, "fetched_at": datetime.now(timezone.utc).isoformat(), "results": results}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(cache_path)
    _OPENFOOTBALL_CACHE = results
    print(f"OpenFootball: pobrano {len(results)} wyników z {len(OPENFOOTBALL_FILES)} lig (CC0), sezon {season}.", flush=True)
    if errors: print("OpenFootball: część lig pominięta: " + "; ".join(errors), flush=True)
    return results

def merge_openfootball_history(base_rows, extra_rows):
    """Append OpenFootball scores; compare only matches on adjacent dates."""
    merged = list(base_rows or [])
    by_day = {}
    for old in merged:
        try:
            day = datetime.fromisoformat(str(old.get("date", ""))[:10]).date()
        except (TypeError, ValueError):
            continue
        by_day.setdefault(day, []).append(old)

    added = 0
    for extra in extra_rows or []:
        try:
            extra_day = datetime.fromisoformat(str(extra.get("date", ""))[:10]).date()
        except (TypeError, ValueError):
            continue
        duplicate = False
        for offset in (-1, 0, 1):
            for old in by_day.get(extra_day + timedelta(days=offset), ()):
                if (
                    team_name_similarity(old.get("home"), extra.get("home")) >= 0.88
                    and team_name_similarity(old.get("away"), extra.get("away")) >= 0.88
                ):
                    duplicate = True
                    break
            if duplicate:
                break
        if not duplicate:
            merged.append(extra)
            by_day.setdefault(extra_day, []).append(extra)
            added += 1
    if added:
        print(f"BTTS: OpenFootball dodał {added} wyników do historii.", flush=True)
    return merged

# StatsBomb Open Data: bezpłatne, publiczne pliki JSON; bez API key.
# To wyłącznie pomocniczy opis tendencji do spalonych — nie zmienia oceny BTTS,
# ponieważ dane obejmują tylko wybrane, przeważnie historyczne rozgrywki.
STATSBOMB_OPEN_DATA_BASE = "https://raw.githubusercontent.com/hudl/open-data/master/data"
_STATSBOMB_CACHE = {"competitions": None, "matches": {}, "events": {}}

def statsbomb_open_json(path, timeout=30):
    response = requests.get(
        f"{STATSBOMB_OPEN_DATA_BASE}/{path.lstrip('/')}",
        headers=HEADERS, timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def statsbomb_offside_history(home, away, kickoff, league, sample_size=5):
    """Return optional recent offside counts where StatsBomb openly covers the competition."""
    try:
        if _STATSBOMB_CACHE["competitions"] is None:
            _STATSBOMB_CACHE["competitions"] = statsbomb_open_json("competitions.json", timeout=45)
        competitions = _STATSBOMB_CACHE["competitions"]
        requested = re.sub(r"[^a-z0-9]+", "", str(league or "").casefold())
        ranked = []
        for comp in competitions if isinstance(competitions, list) else []:
            comp_name = str(comp.get("competition_name") or "")
            country = str(comp.get("country_name") or "")
            comp_key = re.sub(r"[^a-z0-9]+", "", comp_name.casefold())
            country_key = re.sub(r"[^a-z0-9]+", "", country.casefold())
            score = 1.0 if requested and (requested in comp_key or comp_key in requested) else (
                difflib.SequenceMatcher(None, requested, comp_key).ratio() if requested else 0.0
            )
            if requested and country_key and country_key in requested:
                score = max(score, 0.75)
            if score >= 0.68:
                ranked.append((score, comp))
        if not ranked:
            return None
        ranked.sort(key=lambda item: item[0], reverse=True)
        comp = ranked[0][1]
        comp_id, season_id = comp.get("competition_id"), comp.get("season_id")
        if comp_id is None or season_id is None:
            return None
        cache_key = f"{comp_id}/{season_id}"
        if cache_key not in _STATSBOMB_CACHE["matches"]:
            _STATSBOMB_CACHE["matches"][cache_key] = statsbomb_open_json(
                f"matches/{comp_id}/{season_id}.json", timeout=45
            )
        matches = _STATSBOMB_CACHE["matches"][cache_key]
        try:
            cutoff = kickoff.date() if hasattr(kickoff, "date") else datetime.fromisoformat(str(kickoff)).date()
        except (TypeError, ValueError):
            return None

        team_matches = {str(home): [], str(away): []}
        for match in matches if isinstance(matches, list) else []:
            try:
                played = datetime.fromisoformat(str(match.get("match_date", ""))[:10]).date()
            except (TypeError, ValueError):
                continue
            if played >= cutoff:
                continue
            ht = str((match.get("home_team") or {}).get("home_team_name") or "")
            at = str((match.get("away_team") or {}).get("away_team_name") or "")
            mid = match.get("match_id")
            if not mid:
                continue
            for target in (str(home), str(away)):
                if team_name_similarity(ht, target) >= 0.88 or team_name_similarity(at, target) >= 0.88:
                    team_matches[target].append((played, mid))
        output = {}
        for target, rows in team_matches.items():
            rows.sort(key=lambda item: item[0], reverse=True)
            selected = rows[:sample_size]
            counts = []
            for played, match_id in selected:
                if match_id not in _STATSBOMB_CACHE["events"]:
                    _STATSBOMB_CACHE["events"][match_id] = statsbomb_open_json(
                        f"events/{match_id}.json", timeout=45
                    )
                events = _STATSBOMB_CACHE["events"][match_id]
                count = 0
                for event in events if isinstance(events, list) else []:
                    event_team = str((event.get("team") or {}).get("name") or "")
                    if team_name_similarity(event_team, target) < 0.88:
                        continue
                    event_type = str((event.get("type") or {}).get("name") or "").casefold()
                    pass_outcome = str(((event.get("pass") or {}).get("outcome") or {}).get("name") or "").casefold()
                    if event_type == "offside" or pass_outcome in {"pass offside", "offside"}:
                        count += 1
                counts.append({"date": played.isoformat(), "offsides": count})
            output["home" if target == str(home) else "away"] = {
                "matches": len(counts),
                "offsides_total": sum(item["offsides"] for item in counts),
                "offsides_avg": (sum(item["offsides"] for item in counts) / len(counts)) if counts else None,
                "last_matches": counts,
            }
        if not output.get("home", {}).get("matches") and not output.get("away", {}).get("matches"):
            return None
        return {
            "source": "StatsBomb Open Data",
            "competition": comp.get("competition_name"),
            "season": comp.get("season_name"),
            "home": output.get("home", {"matches": 0, "offsides_total": 0, "offsides_avg": None, "last_matches": []}),
            "away": output.get("away", {"matches": 0, "offsides_total": 0, "offsides_avg": None, "last_matches": []}),
            "affects_btts_score": False,
        }
    except Exception as exc:
        print(f"StatsBomb Open Data: brak danych spalonych dla {home} - {away}: {type(exc).__name__}: {exc}", flush=True)
        return None


_BTTS_ANALYSIS_RESULTS_CACHE = None


def btts_recent_form_analysis(home, away, kickoff, league="", odds=None, one_x_two=None):
    """Evaluate prematch BTTS FT using one shared, cached match-history merge."""
    global _BTTS_ANALYSIS_RESULTS_CACHE
    try:
        data = open_matchday_data()
    except Exception as exc:
        print(f"BTTS: Open Matchday niedostępny: {type(exc).__name__}: {exc}", flush=True)
        data = {"fixtures": [], "results": []}
    if _BTTS_ANALYSIS_RESULTS_CACHE is None:
        try:
            json_history = openfootball_btts_results()
            text_history = openfootball_text_results(openfootball_season_key())
            asia_history = load_asia_results_database()
            if text_history:
                persist_asia_results_database(text_history)
            merged_history = merge_openfootball_history(data.get("results", []), json_history)
            merged_history = merge_openfootball_history(merged_history, text_history)
            _BTTS_ANALYSIS_RESULTS_CACHE = merge_openfootball_history(merged_history, asia_history)
            print(
                f"BTTS: wspólna baza analizy gotowa ({len(_BTTS_ANALYSIS_RESULTS_CACHE)} wyników; "
                f"Open Matchday={len(data.get('results', []))}, OpenFootball JSON={len(json_history)}, "
                f"OpenFootball TXT={len(text_history)}); nie będzie scalana ponownie dla kolejnych meczów.",
                flush=True,
            )
        except Exception as exc:
            print(f"BTTS: OpenFootball niedostępny: {type(exc).__name__}: {exc}", flush=True)
            _BTTS_ANALYSIS_RESULTS_CACHE = list(data.get("results", []))
    data = {"fixtures": data.get("fixtures", []), "results": _BTTS_ANALYSIS_RESULTS_CACHE}

    def reject(reason):
        print(f"BTTS ANALYSIS REJECT: {home} - {away}: {reason}", flush=True)
        return None

    try:
        cutoff = kickoff.date() if hasattr(kickoff, "date") else datetime.fromisoformat(str(kickoff)).date()
    except (TypeError, ValueError):
        return reject("brak prawidłowej daty rozpoczęcia")

    # Use a rolling 365-day window rather than hard-resetting history on 1 July.
    # Many smaller leagues and reserve competitions have incomplete current-season
    # coverage in the free sources; recent prior-season matches are a safer fallback
    # than rejecting the fixture outright. The last-five form remains chronological.
    season_start = cutoff - timedelta(days=365)

    def valid_result(row):
        try:
            played = datetime.fromisoformat(str(row.get("date", ""))[:10]).date()
        except (TypeError, ValueError):
            return False
        return (
            season_start <= played < cutoff
            and as_int(row.get("ft_home")) is not None
            and as_int(row.get("ft_away")) is not None
            and row.get("home") and row.get("away")
        )

    # Keep the history in the same competition whenever the provider identifies it.
    league_rows = []
    for row in data.get("results", []):
        if not valid_result(row):
            continue
        row_league = str(row.get("_league") or "").strip().casefold()
        if row_league and row_league not in {"unknown", "liga nieznana"}:
            if (
                team_name_similarity(row.get("home"), home) >= 0.83
                or team_name_similarity(row.get("away"), home) >= 0.83
                or team_name_similarity(row.get("home"), away) >= 0.83
                or team_name_similarity(row.get("away"), away) >= 0.83
            ):
                league_rows.append(row)

    requested_league = str(league or "").strip().casefold()
    if requested_league:
        requested_key = re.sub(r"[^a-z0-9]+", "", requested_league)
        same_competition = []
        for row in league_rows:
            row_league = str(row.get("_league") or "").casefold()
            row_folder = str(row.get("_folder") or "").casefold()
            row_key = re.sub(r"[^a-z0-9]+", "", row_league + " " + row_folder)
            if (
                requested_league in row_league
                or row_league in requested_league
                or (requested_key and requested_key in row_key)
            ):
                same_competition.append(row)
    else:
        same_competition = []

    # Open Matchday's published season dataset has no dedicated UEFA Nations
    # League international-team history. Do not accidentally treat similarly
    # named club teams as national-team form; use the explicit market-only
    # fallback below for this competition instead.
    if is_uefa_nations_league_competition(league):
        print(
            f"BTTS: {league} — brak dedykowanej historii reprezentacji; "
            "odrzucam analizę statystyczną, nie używam historii klubowej.",
            flush=True,
        )
        return reject("brak zweryfikowanej historii reprezentacji dla Ligi Narodów")
    else:
        team_rows = same_competition
    if not team_rows:
        # Broader fallback: when a competition has no usable same-league history,
        # use the teams' own completed matches from other competitions. Team names
        # must still match exactly under the existing high-confidence matcher.
        team_rows = league_rows
        if team_rows:
            print(
                f"BTTS: {home} - {away}: brak pełnej historii ligowej; "
                "używam historii drużyn z innych rozgrywek jako słabszego fallbacku.",
                flush=True,
            )
        else:
            print(
                f"BTTS: {home} - {away}: brak historii w darmowych bazach; "
                "nie odrzucam meczu — stosuję neutralny profil i obniżam wiarygodność.",
                flush=True,
            )

    def matches_team(row, team, side):
        return team_name_similarity(row.get(side), team) >= 0.83

    # Uzupełniaj historię osobno dla każdej drużyny. Zdarza się, że w
    # aktualnej bazie konkretnej ligi występuje tylko jeden z zespołów;
    # nie wolno wtedy odrzucać całego meczu tylko z tego powodu.
    home_same_league = any(
        matches_team(row, home, "home") or matches_team(row, home, "away")
        for row in team_rows
    )
    away_same_league = any(
        matches_team(row, away, "home") or matches_team(row, away, "away")
        for row in team_rows
    )
    if not home_same_league or not away_same_league:
        missing = []
        if not home_same_league:
            missing.append(home)
        if not away_same_league:
            missing.append(away)
        if league_rows:
            team_rows = league_rows
            print(
                f"BTTS: {home} - {away}: brak historii ligowej dla "
                f"{', '.join(missing)}; rozszerzam bazę o wcześniejsze mecze "
                "tych drużyn z innych rozgrywek i obniżam wiarygodność.",
                flush=True,
            )

    def summarize(rows, team, venue=None):
        selected = []
        for row in rows:
            is_home = matches_team(row, team, "home")
            is_away = matches_team(row, team, "away")
            if venue == "home" and not is_home:
                continue
            if venue == "away" and not is_away:
                continue
            if not is_home and not is_away:
                continue

            fh, fa = as_int(row.get("ft_home")), as_int(row.get("ft_away"))
            if fh is None or fa is None:
                continue
            scored, conceded = (fh, fa) if is_home else (fa, fh)
            shots_for = as_int(row.get("home_shots" if is_home else "away_shots"))
            target_for = as_int(row.get("home_target" if is_home else "away_target"))
            corners_for = as_int(row.get("home_corners" if is_home else "away_corners"))
            selected.append({
                "date": str(row.get("date") or ""),
                "btts": fh > 0 and fa > 0,
                "clean_sheet": conceded == 0,
                "failed_to_score": scored == 0,
                "goals_for": scored,
                "goals_against": conceded,
                "total_goals": fh + fa,
                "shots_for": shots_for,
                "shots_on_target_for": target_for,
                "corners_for": corners_for,
            })

        selected.sort(key=lambda item: item["date"])
        if not selected:
            return {
                "played": 0, "btts": 0.0, "clean_sheets": 0.0,
                "failed_to_score": 1.0, "scored_rate": 0.0,
                "avg_goals": 0.0, "goals_for_avg": 0.0,
                "goals_against_avg": 0.0, "last5": 0,
                "last5_played": 0, "last5_clean_sheets": 0,
                "last3_btts_count": 0, "last3_btts_streak": False,
                "shots_avg": None, "shots_sample": 0,
                "shots_on_target_avg": None, "shots_on_target_sample": 0,
                "corners_avg": None, "corners_sample": 0,
            }

        # Goal rates feeding Poisson are based on at most the latest 8
        # current-season matches for this team/venue. BTTS season rates remain
        # available separately for context.
        recent8 = selected[-8:]
        last5 = recent8[-5:]
        last3 = recent8[-3:]
        shots = [item["shots_for"] for item in selected if item["shots_for"] is not None]
        shots_on_target = [
            item["shots_on_target_for"] for item in selected
            if item["shots_on_target_for"] is not None
        ]
        corners = [
            item["corners_for"] for item in selected
            if item["corners_for"] is not None
        ]
        return {
            "played": len(selected),
            "btts": sum(item["btts"] for item in selected) / len(selected),
            "clean_sheets": sum(item["clean_sheet"] for item in selected) / len(selected),
            "failed_to_score": sum(item["failed_to_score"] for item in selected) / len(selected),
            "scored_rate": sum(item["goals_for"] > 0 for item in selected) / len(selected),
            "avg_goals": sum(item["total_goals"] for item in selected) / len(selected),
            "goals_for_avg": sum(item["goals_for"] for item in recent8) / len(recent8),
            "goals_against_avg": sum(item["goals_against"] for item in recent8) / len(recent8),
            "last5": sum(item["btts"] for item in last5),
            "last5_played": len(last5),
            "last5_scored": sum(item["goals_for"] > 0 for item in last5),
            "last5_conceded": sum(item["goals_against"] > 0 for item in last5),
            "last5_goals_for_avg": sum(item["goals_for"] for item in last5) / len(last5),
            "last5_goals_against_avg": sum(item["goals_against"] for item in last5) / len(last5),
            "btts_count": sum(item["btts"] for item in selected),
            "last5_clean_sheets": sum(item["clean_sheet"] for item in last5),
            "last3_btts_count": sum(item["btts"] for item in last3),
            "last3_btts_streak": len(last3) == 3 and all(item["btts"] for item in last3),
            "shots_avg": sum(shots) / len(shots) if shots else None,
            "shots_sample": len(shots),
            "shots_on_target_avg": sum(shots_on_target) / len(shots_on_target) if shots_on_target else None,
            "shots_on_target_sample": len(shots_on_target),
            "corners_avg": sum(corners) / len(corners) if corners else None,
            "corners_sample": len(corners),
        }

    home_all = summarize(team_rows, home)
    away_all = summarize(team_rows, away)
    home_venue_raw = summarize(team_rows, home, "home")
    away_venue_raw = summarize(team_rows, away, "away")

    def neutral_history_prior():
        # Transparent league-neutral prior: no fabricated match counts or form.
        # It permits the fixture to reach the remaining checks while reliability
        # stays at zero until real team results are available.
        return {
            "played": 0, "btts": 0.50, "clean_sheets": 0.25,
            "failed_to_score": 0.25, "scored_rate": 0.75,
            "avg_goals": 2.40, "goals_for_avg": 1.20,
            "goals_against_avg": 1.20, "last5": 0, "last5_played": 0,
            "last5_scored": 0, "last5_conceded": 0,
            "last5_goals_for_avg": 1.20, "last5_goals_against_avg": 1.20,
            "btts_count": 0, "last5_clean_sheets": 0,
            "last3_btts_count": 0, "last3_btts_streak": False,
            "shots_avg": None, "shots_sample": 0,
            "shots_on_target_avg": None, "shots_on_target_sample": 0,
            "corners_avg": None, "corners_sample": 0,
        }

    if min(home_all["played"], away_all["played"]) == 0:
        print(
            f"BTTS: {home} - {away}: brak historii przynajmniej jednej drużyny; "
            "kontynuuję na neutralnym profilu, bez udawania statystyk.",
            flush=True,
        )
        if home_all["played"] == 0:
            home_all = neutral_history_prior()
        if away_all["played"] == 0:
            away_all = neutral_history_prior()

    # Sparse home/away history is not a reason to discard a fixture. Fall back
    # to each team's overall completed matches, while retaining the real venue
    # sample count so btts_probability_estimate reduces reliability accordingly.
    home_venue, home_venue_fallback = btts_venue_fallback(home_all, home_venue_raw)
    away_venue, away_venue_fallback = btts_venue_fallback(away_all, away_venue_raw)
    if home_venue_fallback or away_venue_fallback:
        print(
            f"BTTS: {home} - {away}: fallback ogólnej formy "
            f"(dom gospodarza {home_venue_raw['played']}, wyjazd gościa {away_venue_raw['played']}); "
            "obniżam wiarygodność, nie odrzucam meczu.",
            flush=True,
        )

    estimate = btts_probability_estimate(home_all, away_all, home_venue, away_venue)
    opponent_strength = btts_opponent_strength_adjustment(
        data.get("results", []), home, away, cutoff, season_start, league
    )
    probability = max(0.01, min(
        0.90, estimate["probability"] + opponent_strength["adjustment"]
    ))
    print(
        f"BTTS: siła rywali {home} - {away}: "
        f"dom={opponent_strength['home_opponent_ppg']}, "
        f"wyjazd={opponent_strength['away_opponent_ppg']}, "
        f"korekta={opponent_strength['adjustment']:+.3f}; "
        "korekta tylko przy min. 3 ocenionych rywalach na każdą drużynę.",
        flush=True,
    )
    try:
        price = float(odds)
    except (TypeError, ValueError):
        return reject("brak prawidłowego kursu BTTS")
    value_assessment = btts_value_assessment(
        probability, price, estimate.get("reliability", 0.0)
    )
    implied_probability = value_assessment["bookmaker_implied_probability"]
    edge = value_assessment["edge"]
    # Punktacja dokładnie 100 pkt łącznie z H2H.
    recent_btts = int(home_venue["last5"]) + int(away_venue["last5"])
    form_points = min(35.0, 3.5 * recent_btts)
    attack_defence_events = (
        int(home_venue["last5_scored"]) + int(home_venue["last5_conceded"])
        + int(away_venue["last5_scored"]) + int(away_venue["last5_conceded"])
    )
    attack_defence_points = min(20.0, 1.0 * attack_defence_events)
    favourite_price = None
    try:
        if isinstance(one_x_two, dict):
            favourite_price = min(float(one_x_two["home"]), float(one_x_two["away"]))
            if favourite_price <= 1.0:
                favourite_price = None
    except (KeyError, TypeError, ValueError):
        favourite_price = None
    if favourite_price is None:
        balance_points = 0.0
    elif favourite_price >= 1.75:
        balance_points = 15.0
    elif favourite_price >= 1.55:
        balance_points = 8.0
    else:
        balance_points = 0.0
    stat_matches = home_venue["last5_played"] + away_venue["last5_played"]
    stat_btts_rate = recent_btts / stat_matches if stat_matches else 0.0
    value_edge = edge
    value_points = 15.0 if value_assessment["is_value"] else 0.0
    # Brak potwierdzonego feedu absencji: brak danych = 0 pkt (nie zakładamy zdrowego składu).
    # Gdy feed zostanie podłączony: brak kluczowych absencji +10, brak kluczowego
    # strzelca -10; brak podstawowego bramkarza +5, łączny bonus maks. 10 pkt.
    injury_points = 0.0
    goalkeeper_bonus = 0.0
    # H2H is deliberately excluded: missing or historical head-to-head
    # data must never influence the current-season form/Poisson model.
    h2h_points = 0.0
    last_h2h = []
    h2h_btts = 0
    base_points = min(95.0, form_points + attack_defence_points
                      + balance_points + value_points + injury_points + goalkeeper_bonus)
    total_points = min(100.0, base_points + h2h_points)

    league_name = str(league or "").strip()
    if not league_name:
        league_name = str(team_rows[0].get("_league") or "Liga nieznana")

    metrics = {
        "home_btts": home_all["btts"],
        "away_btts": away_all["btts"],
        "home_venue_btts": home_venue["btts"],
        "away_venue_btts": away_venue["btts"],
        "home_btts_played": home_all["played"],
        "away_btts_played": away_all["played"],
        "home_venue_played": home_venue_raw["played"],
        "away_venue_played": away_venue_raw["played"],
        "home_venue_fallback": home_venue_fallback,
        "away_venue_fallback": away_venue_fallback,
        "home_recent_played": home_all["last5_played"],
        "away_recent_played": away_all["last5_played"],
        "home_recent_btts": home_all["last5"],
        "away_recent_btts": away_all["last5"],
        "home_last5_clean_sheets": home_all["last5_clean_sheets"],
        "away_last5_clean_sheets": away_all["last5_clean_sheets"],
        "home_clean_sheets": home_all["clean_sheets"],
        "away_clean_sheets": away_all["clean_sheets"],
        "home_failed_to_score": home_all["failed_to_score"],
        "away_failed_to_score": away_all["failed_to_score"],
        "home_avg_goals": home_all["avg_goals"],
        "away_avg_goals": away_all["avg_goals"],
        "home_scored_rate": home_all["scored_rate"],
        "away_scored_rate": away_all["scored_rate"],
        "home_venue_scored_rate": home_venue["scored_rate"],
        "away_venue_scored_rate": away_venue["scored_rate"],
        "home_venue_goals_for_avg": home_venue["goals_for_avg"],
        "away_venue_goals_for_avg": away_venue["goals_for_avg"],
        "home_last3_venue_btts_count": home_venue["last3_btts_count"],
        "away_last3_venue_btts_count": away_venue["last3_btts_count"],
        "model_probability": probability,
        "raw_model_probability": estimate["raw_probability"],
        "opponent_strength_adjustment": opponent_strength["adjustment"],
        "home_opponents_avg_ppg": opponent_strength["home_opponent_ppg"],
        "away_opponents_avg_ppg": opponent_strength["away_opponent_ppg"],
        "league_avg_ppg": opponent_strength["league_average_ppg"],
        "home_opponent_sample": opponent_strength["sample_home"],
        "away_opponent_sample": opponent_strength["sample_away"],
        "implied_probability": implied_probability,
        "value_edge": edge,
        "fair_odds": value_assessment["fair_odds"],
        "expected_roi": value_assessment["expected_roi"],
        "value_signal": value_assessment["is_value"],
        "value_method": value_assessment["method"],
        "poisson_probability": estimate["poisson_probability"],
        "expected_home_goals": estimate["lambda_home"],
        "expected_away_goals": estimate["lambda_away"],
        "sample_reliability": estimate["reliability"],
        "home_shots_avg": home_all["shots_avg"],
        "away_shots_avg": away_all["shots_avg"],
        "home_shots_on_target_avg": home_all["shots_on_target_avg"],
        "away_shots_on_target_avg": away_all["shots_on_target_avg"],
        "home_corners_avg": home_all["corners_avg"],
        "away_corners_avg": away_all["corners_avg"],
        "shots_sample": estimate["shots_sample"],
        "shots_on_target_sample": estimate["shots_on_target_sample"],
        "corners_sample": estimate["corners_sample"],
        "shots_stats_available": estimate["shots_on_target_sample"] >= 3,
        "shots_total_stats_available": estimate["shots_sample"] >= 3,
        "corners_stats_available": estimate["corners_sample"] >= 3,
        "league": league_name,
        "xg_available": False,
        "lineups_available": False,
    }
    # StatsBomb offside history is unrelated to BTTS scoring and can require
    # many slow event downloads. Keep this optional field empty; do not block
    # the BTTS scan on a statistic that contributes zero points to this model.
    metrics["offside_stats"] = None
    metrics["offside_stats_available"] = False
    metrics.update({
        "score_points": round(total_points, 1),
        "base_points": round(base_points, 1),
        "form_points": round(form_points, 1),
        "attack_defence_points": round(attack_defence_points, 1),
        "balance_points": round(balance_points, 1),
        "value_points": round(value_points, 1),
        "injury_points": round(injury_points, 1),
        "h2h_points": round(h2h_points, 1),
        "h2h_recent_count": len(last_h2h),
        "h2h_btts_count": h2h_btts,
        "favourite_1x2_odds": favourite_price,
        "stat_btts_rate": stat_btts_rate,
        "stat_value_edge": value_edge,
        "injury_data_available": False,
    })
    score = total_points / 100.0
    return {
        "score": score,
        "metrics": metrics,
        "samples": {
            "home": home_all["played"],
            "away": away_all["played"],
            "home_venue": home_venue["played"],
            "away_venue": away_venue["played"],
        },
        "method": "open_matchday_btts_ft_value_v5",
        "league_folder": next((
            str(row.get("_folder") or "")
            for row in team_rows
            if team_name_similarity(row.get("home"), home) >= 0.83
            or team_name_similarity(row.get("away"), home) >= 0.83
        ), ""),
    }

def log_superbet_market_diagnostics(event_detail, fixture, max_rows=100):
    """Log real Superbet market/selection labels and prices; never log credentials."""
    market_keys = (
        "marketName", "market_name", "marketGroupName", "market_group_name",
        "marketTitle", "market_title", "market", "marketGroup", "market_group",
        "title", "groupName", "group_name",
    )
    group_keys = (
        "marketGroupId", "market_group_id", "marketGroupID",
        "groupId", "group_id", "marketId", "market_id",
    )
    selection_keys = (
        "name", "selectionName", "selection_name", "oddName",
        "outcomeName", "label", "displayName",
    )
    price_keys = ("price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec")

    def label(value):
        if isinstance(value, dict):
            for key in ("name", "title", "label", "description", "displayName"):
                if value.get(key) not in (None, ""):
                    return str(value[key]).strip()
            return ""
        return str(value).strip() if value not in (None, "") else ""

    rows = []
    def walk(node, inherited_market="", inherited_group=None):
        if isinstance(node, list):
            for child in node:
                walk(child, inherited_market, inherited_group)
            return
        if not isinstance(node, dict):
            return
        local_market = " ".join(
            label(node.get(key)) for key in market_keys if node.get(key) not in (None, "")
        ).strip()
        market = local_market or inherited_market
        group_id = next((node.get(key) for key in group_keys
                         if node.get(key) not in (None, "")), inherited_group)
        selection = next((label(node.get(key)) for key in selection_keys
                          if node.get(key) not in (None, "")), "")
        metadata = node.get("metadata")
        if not selection and isinstance(metadata, dict):
            selection = label(metadata.get("name") or metadata.get("label"))
        price = next((node.get(key) for key in price_keys
                      if node.get(key) not in (None, "")), None)
        if selection and price is not None:
            rows.append({
                "market": market[:180],
                "market_group_id": group_id,
                "selection": selection[:100],
                "metadata_name": label(metadata.get("name")) if isinstance(metadata, dict) else "",
                "price": str(price)[:30],
                "status": str(first(node, "status", "oddStatus", "state", default=""))[:40],
            })
        for value in node.values():
            if isinstance(value, (dict, list)):
                walk(value, market, group_id)

    walk(event_detail)
    diagnostic = {
        "event": f"{fixture.get('home', '')} - {fixture.get('away', '')}",
        "event_id": str(fixture.get("id", "")).replace("superbet:", "", 1),
        "market_rows_count": len(rows),
        "markets": rows[:max_rows],
        "truncated": len(rows) > max_rows,
    }
    print("SUPERBET MARKET DIAGNOSTIC: " +
          json.dumps(diagnostic, ensure_ascii=False, default=str)[:12000], flush=True)




def btts_underdog_scoring_gate(one_x_two, metrics):
    """
    Assess the weaker side's chance to score from its own scoring record and
    the favourite's clean-sheet record. 1X2 odds identify the sides only;
    they never reject a match by themselves.
    """
    if not isinstance(one_x_two, dict):
        return True, {"available": False, "reason": "brak kursów 1X2"}

    try:
        home_price = float(one_x_two["home"])
        away_price = float(one_x_two["away"])
        if home_price <= 1.0 or away_price <= 1.0:
            raise ValueError("invalid 1X2")
    except (KeyError, TypeError, ValueError):
        return True, {"available": False, "reason": "brak wiarygodnych kursów 1X2"}

    if home_price > away_price:
        side = "home"
        label = "gospodarze"
        expected_goals = metrics.get("expected_home_goals")
        scored_rate = metrics.get("home_scored_rate")
        venue_rate = metrics.get("home_venue_scored_rate")
        venue_goals = metrics.get("home_venue_goals_for_avg")
        sample = metrics.get("home_btts_played", 0)
        venue_sample = metrics.get("home_venue_played", 0)
        favourite_clean_sheets = metrics.get("away_clean_sheets")
    else:
        side = "away"
        label = "goście"
        expected_goals = metrics.get("expected_away_goals")
        scored_rate = metrics.get("away_scored_rate")
        venue_rate = metrics.get("away_venue_scored_rate")
        venue_goals = metrics.get("away_venue_goals_for_avg")
        sample = metrics.get("away_btts_played", 0)
        venue_sample = metrics.get("away_venue_played", 0)
        favourite_clean_sheets = metrics.get("home_clean_sheets")

    try:
        expected_goals = float(expected_goals)
        scored_rate = float(scored_rate)
        venue_rate = float(venue_rate)
        venue_goals = float(venue_goals)
        favourite_clean_sheets = float(favourite_clean_sheets)
        sample = int(sample or 0)
        venue_sample = int(venue_sample or 0)
    except (TypeError, ValueError):
        return True, {"available": False, "side": label, "reason": "niepełne dane o zdobywaniu goli"}

    poisson_score_chance = 1.0 - math.exp(-max(0.0, expected_goals))
    # Blend modelled scoring chance with observed scoring frequency. Sparse
    # venue samples receive less weight; odds only identify which side is weaker.
    observed_weight = 0.30 if sample >= 5 else 0.15
    venue_weight = 0.20 if venue_sample >= 3 else 0.05
    poisson_weight = 1.0 - observed_weight - venue_weight
    scoring_support = (
        poisson_weight * poisson_score_chance
        + observed_weight * scored_rate
        + venue_weight * venue_rate
    )

    # Reject only when several independent warning signs agree. A short-priced
    # favourite alone, a penalty, or a single upset scenario is never sufficient.
    enough_data = sample >= 5
    weak_attack = (
        scoring_support < 0.54
        and scored_rate < 0.60
        and expected_goals < 1.05
    )
    exposed_favourite = favourite_clean_sheets >= 0.30
    reject = enough_data and weak_attack and exposed_favourite
    details = {
        "available": True,
        "underdog_side": side,
        "underdog_label": label,
        "underdog_1x2_odds": max(home_price, away_price),
        "underdog_expected_goals": round(expected_goals, 3),
        "underdog_poisson_score_chance": round(poisson_score_chance, 4),
        "underdog_scored_rate": round(scored_rate, 4),
        "underdog_venue_scored_rate": round(venue_rate, 4),
        "underdog_venue_goals_avg": round(venue_goals, 3),
        "favourite_clean_sheet_rate": round(favourite_clean_sheets, 4),
        "underdog_scoring_support": round(scoring_support, 4),
        "sample": sample,
        "venue_sample": venue_sample,
        "rejected": reject,
        "reason": (
            "słabe argumenty za golem słabszej drużyny i wysoka skuteczność czystych kont faworyta"
            if reject else "słabsza drużyna ma wystarczające lub niejednoznaczne argumenty za golem"
        ),
    }
    return not reject, details


def btts_1x2_risk_gate(one_x_two, metrics):
    """Reject heavily priced underdogs unless their scoring record supports BTTS."""
    if not isinstance(one_x_two, dict):
        return True, ""
    try:
        home_price = float(one_x_two["home"])
        away_price = float(one_x_two["away"])
    except (KeyError, TypeError, ValueError):
        return False, "nieprawidłowy rynek 1X2 — brak wiarygodnej oceny faworyta"
    if home_price <= 1.0 or away_price <= 1.0:
        return False, "nieprawidłowe kursy 1X2"

    if home_price >= away_price:
        underdog_price = home_price
        scored_rate = metrics.get("home_scored_rate")
        venue_scored_rate = metrics.get("home_venue_scored_rate")
        venue_goals_avg = metrics.get("home_venue_goals_for_avg")
        underdog_side = "gospodarze"
    else:
        underdog_price = away_price
        scored_rate = metrics.get("away_scored_rate")
        venue_scored_rate = metrics.get("away_venue_scored_rate")
        venue_goals_avg = metrics.get("away_venue_goals_for_avg")
        underdog_side = "goście"

    if underdog_price >= 8.0:
        return False, (
            f"odrzut 1X2: kurs na {underdog_side} {underdog_price:.2f} >= 8.00 — "
            "zbyt duże ryzyko, że słabsza drużyna nie strzeli gola"
        )
    if underdog_price >= 6.0:
        try:
            scored_rate = float(scored_rate)
            venue_scored_rate = float(venue_scored_rate)
            venue_goals_avg = float(venue_goals_avg)
        except (TypeError, ValueError):
            return False, f"kurs na {underdog_side} {underdog_price:.2f}; brak wystarczających danych ofensywnych"
        if scored_rate < 0.65 or venue_scored_rate < 0.65 or venue_goals_avg < 0.80:
            return False, (
                f"kurs na {underdog_side} {underdog_price:.2f}; słaba ofensywa słabszej drużyny "
                f"(strzela ogółem {scored_rate:.0%}, na swoim terenie {venue_scored_rate:.0%}, "
                f"średnia goli {venue_goals_avg:.2f})"
            )
    return True, ""


def btts_prematch_odds_gate(btts_quote):
    """Accept genuine standalone FT BTTS YES odds from 1.55 through 2.40."""
    if not isinstance(btts_quote, dict):
        return False
    try:
        btts_odds = float(btts_quote.get("odds"))
    except (TypeError, ValueError):
        return False
    return 1.55 <= btts_odds <= 2.40

def btts_competition_is_confirmed(league):
    """Require a real competition name before a BTTS FT candidate can be analyzed."""
    value = str(league or "").strip().casefold()
    if not value:
        return False
    unconfirmed_markers = (
        "unknown",
        "liga nieznana",
        "nieznana liga",
        "rozgrywki niepotwierdzone",
        "liga niepotwierdzona",
    )
    return not any(marker in value for marker in unconfirmed_markers)


def render_btts_double_graphic(pair):
    """Render BTTS doubles with hard clipping to each poster field."""
    from decimal import Decimal, ROUND_HALF_UP
    from PIL import Image, ImageDraw, ImageFont

    if len(pair) != 2:
        raise ValueError("Plakat BTTS DUBLE wymaga dokładnie dwóch meczów.")

    template_path = Path("assets/btts_original_poster.png")
    if not template_path.is_file():
        raise FileNotFoundError(f"Brak oryginalnego plakatu BTTS: {template_path}")

    with Image.open(template_path) as source:
        poster = source.convert("RGB")

    if poster.size != (720, 1640):
        raise ValueError(
            f"Oryginalny plakat BTTS ma nieoczekiwany rozmiar: {poster.width}x{poster.height}"
        )

    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    if not Path(font_path).is_file():
        font_path = "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"

    def font(size):
        return ImageFont.truetype(font_path, size)

    def draw_fit(bounds, value, high, low, color, *, stroke=0, align="center"):
        """Fit text and render it on an isolated layer: pixels cannot escape its box."""
        x1, y1, x2, y2 = bounds
        width, height = x2 - x1, y2 - y1
        if width <= 4 or height <= 4:
            raise ValueError(f"Nieprawidłowe pole plakatu: {bounds}")
        layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        layer_draw = ImageDraw.Draw(layer)
        selected = None
        text_bounds = None
        for size in range(high, low - 1, -1):
            candidate = font(size)
            candidate_bounds = layer_draw.textbbox(
                (0, 0), value, font=candidate, stroke_width=stroke
            )
            text_width = candidate_bounds[2] - candidate_bounds[0]
            text_height = candidate_bounds[3] - candidate_bounds[1]
            if text_width <= width - 8 and text_height <= height - 6:
                selected, text_bounds = candidate, candidate_bounds
                break
        if selected is None:
            raise ValueError(
                f"Tekst nie mieści się w polu plakatu nawet przy najmniejszej czcionce: {value}"
            )

        text_width = text_bounds[2] - text_bounds[0]
        text_height = text_bounds[3] - text_bounds[1]
        if align == "left":
            tx = 4 - text_bounds[0]
        else:
            tx = (width - text_width) / 2 - text_bounds[0]
        ty = (height - text_height) / 2 - text_bounds[1]
        layer_draw.text(
            (int(tx), int(ty)), value, font=selected, fill=color,
            stroke_width=stroke, stroke_fill=(12, 12, 12, 255),
        )
        # Paste only the isolated field layer. No text pixel can cross its edges.
        poster.paste(layer, (x1, y1), layer)

    # These are the two existing black match panels and the combined-odds panel.
    # Every text element is clipped to its own inset field, independently.
    match_fields = ((24, 716, 696, 846), (24, 852, 696, 982))
    total_odds_field = (24, 988, 696, 1120)
    leg_odds = []

    for index, pick in enumerate(pair):
        home = str(pick.get("home") or "").strip()
        away = str(pick.get("away") or "").strip()
        league = str(pick.get("league") or pick.get("competition") or "").strip()
        if not home or not away or not league or league.casefold() in {
            "unknown", "unknown league", "liga nieznana"
        }:
            raise ValueError(
                f"Brak prawdziwych nazw drużyn lub potwierdzonej ligi w meczu {index + 1}."
            )

        try:
            odds = Decimal(str(pick.get("odds")))
        except Exception as exc:
            raise ValueError(f"Brak prawidłowego kursu BTTS w meczu {index + 1}.") from exc
        if odds <= Decimal("1.00"):
            raise ValueError(f"Nieprawidłowy kurs BTTS w meczu {index + 1}.")
        leg_odds.append(odds)

        kickoff = kickoff_datetime({"kickoff_time": pick.get("kickoff_time")})
        if kickoff is None:
            raise ValueError(f"Brak potwierdzonej godziny rozpoczęcia meczu {index + 1}.")

        x1, y1, x2, y2 = match_fields[index]
        divider_x = x2 - 154
        # Keep the original red divider and its right-hand odds column untouched.
        left_x1, left_x2 = x1 + 22, divider_x - 12

        # Keep league and kickoff in separate parts of the original header row.
        # This prevents long league names from shrinking to unreadable 7px text.
        header_y1, header_y2 = y1 + 7, y1 + 34
        league_right = left_x2 - 104
        draw_fit(
            (left_x1 + 2, header_y1, league_right, header_y2),
            league, 20, 10, (235, 235, 235), align="left",
        )
        draw_fit(
            (league_right + 4, header_y1, left_x2 - 2, header_y2),
            kickoff.strftime('%H:%M'), 18, 13, (255, 215, 0),
        )

        # Both real team names stay on one horizontal line under the header.
        teams_text = f"{home} vs {away}"
        draw_fit(
            (left_x1 + 2, y1 + 39, left_x2 - 2, y2 - 8),
            teams_text, 27, 9, (255, 255, 255), stroke=1,
        )

        odds_text = f"{odds:.2f}"
        draw_fit(
            (divider_x + 7, y1 + 9, x2 - 9, y2 - 9),
            odds_text, 48, 20, (255, 255, 255), stroke=1,
        )

    combined = (leg_odds[0] * leg_odds[1]).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    draw_fit(
        (34, 998, 686, 1110),
        f"KURS ŁĄCZNY: {combined:.2f}",
        40, 18, (255, 255, 255), stroke=1,
    )

    output = io.BytesIO()
    poster.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output

def send_btts_double_photo(pair, double_number, total_doubles):
    """Publish one complete two-match double as one poster image."""
    lines = [f"🔥 DUBEL {double_number}/{total_doubles} — BTTS TAK (FT)"]
    for index, pick in enumerate(pair, 1):
        kickoff = kickoff_datetime({"kickoff_time": pick.get("kickoff_time")}) or now_local()
        odds = float(pick.get("odds") or 0)
        metrics = (pick.get("analysis") or {}).get("metrics", {})
        probability = metrics.get("model_probability")
        line = (
            f"{index}. {pick.get('home')} – {pick.get('away')} | "
            f"{pick.get('league')} | {kickoff.strftime('%H:%M')} | kurs {odds:.2f}"
        )
        if probability is not None:
            line += f" | model {float(probability):.0%}"
        lines.append(line)
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    response = requests.post(
        url,
        data={"chat_id": CHAT_ID, "caption": "\n".join(lines)},
        files={"photo": (f"btts-double-{double_number}.png", render_btts_double_graphic(pair), "image/png")},
        timeout=45,
    )
    if response.status_code == 429:
        try:
            retry_after = response.json().get("parameters", {}).get("retry_after", 300)
        except Exception:
            retry_after = 300
        raise RuntimeError(f"Telegram rate limit 429; retry_after={retry_after}s")
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram BTTS double sendPhoto error: {payload}")
    result = payload.get("result") or {}
    return result.get("message_id")


def publish_manual_btts_doubles(config_path="data/manual_btts_doubles.json"):
    """Publish explicitly selected, already-listed BTTS FT doubles on the original bull poster."""
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    target_day = str(config.get("date") or "").strip()
    today = now_local().date().isoformat()
    if target_day != today:
        raise RuntimeError(
            f"Ręczne duble mają datę {target_day}, a dziś w Europe/Warsaw jest {today}."
        )

    state = load_state()
    picks = state.get("picks", [])
    pairs = config.get("pairs") or []
    if len(pairs) != 4 or any(len(pair) != 2 for pair in pairs):
        raise ValueError("Konfiguracja musi zawierać dokładnie cztery duble po dwa mecze.")

    selected_pairs = []
    used_ids, used_teams = set(), set()
    for index, pair_config in enumerate(pairs, 1):
        pair = []
        for item in pair_config:
            fixture_id = str(item.get("id") or "").strip()
            matches = [
                pick for pick in picks
                if str(pick.get("id") or "") == fixture_id
                and pick.get("date") == target_day
                and pick.get("market") == BTTS_FT_MARKET
                and pick.get("delivery_status") == "sent"
            ]
            if len(matches) != 1:
                raise RuntimeError(
                    f"Dubel {index}: mecz {fixture_id} nie występuje dokładnie raz "
                    "na dzisiejszej wysłanej liście BTTS FT."
                )
            pick = dict(matches[0])
            if fixture_id in used_ids:
                raise ValueError(f"Powtórzony mecz w ręcznych dublach: {fixture_id}.")
            used_ids.add(fixture_id)
            kickoff = kickoff_datetime({"kickoff_time": pick.get("kickoff_time")})
            if kickoff is None or kickoff <= now_local():
                raise RuntimeError(
                    f"Dubel {index}: mecz {pick.get('home')} - {pick.get('away')} "
                    "już się rozpoczął albo nie ma potwierdzonej godziny."
                )
            event_id = str(pick.get("id") or "").removeprefix("superbet:")
            if not event_id:
                raise RuntimeError(f"Dubel {index}: brak identyfikatora Superbet dla {pick.get('home')} - {pick.get('away')}.")
            detail = superbet_event_detail(event_id, probe_subscription=False)
            quote = extract_superbet_btts_full_time(detail)
            if not quote or not btts_prematch_odds_gate(quote):
                raise RuntimeError(
                    f"Dubel {index}: Superbet nie potwierdził aktualnego kursu BTTS FT "
                    f"w zakresie 1.55–2.40 dla {pick.get('home')} - {pick.get('away')}."
                )
            pick["odds"] = float(quote["odds"])
            pick["odds_market"] = quote.get("market")
            pick["odds_updated_at"] = quote.get("updated_at")
            for team in (pick.get("home"), pick.get("away")):
                team_key = str(team or "").strip().casefold()
                if not team_key or team_key in used_teams:
                    raise ValueError(f"Powtórzona lub pusta drużyna w ręcznych dublach: {team}.")
                used_teams.add(team_key)
            league_override = str(item.get("league") or "").strip()
            if league_override:
                pick["league"] = league_override
            pair.append(pick)
        selected_pairs.append(pair)

    deleted_message_ids = set(str(value) for value in state.get("manual_btts_doubles_deleted_messages", []))
    for message_id in config.get("delete_message_ids", []):
        message_id = str(message_id)
        if message_id in deleted_message_ids:
            continue
        response = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/deleteMessage",
            data={"chat_id": CHAT_ID, "message_id": int(message_id)},
            timeout=20,
        )
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        description = str(payload.get("description") or "").casefold()
        if not payload.get("ok") and "message to delete not found" not in description:
            raise RuntimeError(f"Telegram nie usunął błędnej grafiki {message_id}: {payload}")
        deleted_message_ids.add(message_id)
        state["manual_btts_doubles_deleted_messages"] = sorted(deleted_message_ids)
        save_state(state)

    sent_keys = set(state.get("manual_btts_doubles_sent", []))
    pending = [
        (index, pair) for index, pair in enumerate(selected_pairs, 1)
        if f"{target_day}:{index}" not in sent_keys
    ]
    if not pending:
        print("Ręczne duble BTTS: wszystkie cztery plakaty zostały już wysłane; pomijam ponowną publikację.", flush=True)
        return

    telegram(
        "━━━━━━━━━━━━━━━━━━\n"
        "🔥 <b>DUBLE DNIA BTTS</b> 🔥\n"
        "━━━━━━━━━━━━━━━━━━",
        parse_mode="HTML",
    )
    for pending_index, (double_number, pair) in enumerate(pending):
        message_id = send_btts_double_photo(pair, double_number, len(selected_pairs))
        sent_keys.add(f"{target_day}:{double_number}")
        state["manual_btts_doubles_sent"] = sorted(sent_keys)
        for pick in pair:
            for stored in picks:
                if stored.get("key") == pick.get("key"):
                    stored["telegram_double_number"] = double_number
                    stored["telegram_double_message_id"] = message_id
                    stored["telegram_double_sent_at"] = now_local().isoformat()
                    stored["telegram_double_manual"] = True
        save_state(state)
        print(
            f"WYSŁANO RĘCZNY BTTS DUBEL {double_number}/4: "
            f"{pair[0].get('home')} - {pair[0].get('away')} + "
            f"{pair[1].get('home')} - {pair[1].get('away')}; Telegram ID={message_id}.",
            flush=True,
        )
        if pending_index + 1 < len(pending):
            send_btts_double_spacer()
            time.sleep(1.2)


def send_btts_double_spacer():
    """Send a visible separator between consecutive original BTTS double posters."""
    telegram("━━━━━━━━━━━━━━━━━━")


def publish_btts_value_opportunities(state, candidates, day_key, excluded_ids=None):
    """Publish up to five extra VALUE picks without consuming the ordinary BTTS cap."""
    excluded_ids = {str(value) for value in (excluded_ids or set())}
    sent_value = []
    for pick in state.get("picks", []):
        if pick.get("market") != BTTS_FT_MARKET or pick.get("delivery_status") != "sent":
            continue
        if pick.get("date") != day_key:
            continue
        # Count only separately published opportunity picks, never ordinary BTTS
        # picks that happen to carry a value annotation.
        if pick.get("value_opportunity") is True:
            sent_value.append(pick)
    remaining_value = max(0, 5 - len(sent_value))
    if remaining_value < 1:
        print(f"OKAZJA KURSOWA: limit 5/5 wykorzystany dla {day_key}.", flush=True)
        return
    selected = []
    seen = set(excluded_ids)
    for candidate in candidates:
        metrics = candidate.get("history_analysis", {}).get("metrics", {})
        if not metrics.get("value_signal"):
            continue
        # Dedicated OKAZJA KURSOWA pool: minimum BTTS YES odds 1.90.
        try:
            candidate_odds = float((candidate.get("quote") or {}).get("odds") or 0)
        except (TypeError, ValueError):
            continue
        if candidate_odds < 1.90:
            continue
        fixture_id = str(candidate.get("id") or "")
        if not fixture_id or fixture_id in seen:
            continue
        # A fixture already recorded as an ordinary BTTS pick must not be sent twice.
        if same_fixture_pick_exists(
            state, fixture_id, candidate.get("home", ""), candidate.get("away", ""),
            day_key, BTTS_FT_MARKET, competition=candidate.get("league", ""),
        ):
            continue
        seen.add(fixture_id)
        selected.append(candidate)
        if len(selected) >= remaining_value:
            break
    if not selected:
        print("OKAZJA KURSOWA: brak dodatkowych kandydatów spełniających filtr poza zwykłą listą BTTS.", flush=True)
        return
    value_picks = []
    for candidate in selected:
        try:
            detail = superbet_event_detail(candidate["event_id"], probe_subscription=False)
            quote = extract_superbet_btts_full_time(detail)
        except Exception as exc:
            print(f"OKAZJA KURSOWA: ponowna kontrola kursu nieudana dla {candidate['home']} - {candidate['away']}: {exc}", flush=True)
            continue
        if (not quote or not btts_prematch_odds_gate(quote)
                or float(quote.get("odds") or 0) < 1.90
                or abs(float(quote.get("odds") or 0) - float(candidate["quote"].get("odds") or 0)) > 0.005):
            print(f"OKAZJA KURSOWA: kurs zmienił się lub rynek zniknął — pomijam {candidate['home']} - {candidate['away']}.", flush=True)
            continue
        kickoff = candidate["kickoff"]
        pick = {
            "key": f"{candidate['id']}:{BTTS_FT_MARKET}:VALUE",
            "id": candidate["id"], "slug": candidate["match"].get("_bot_slug") or "",
            "home": candidate["home"], "away": candidate["away"],
            "league": candidate["league"],
            "competition_category": fixture_category_signature(
                candidate["home"], candidate["away"], candidate["league"]
            ),
            "date": day_key, "kickoff_time": kickoff.isoformat(),
            "market": BTTS_FT_MARKET, "stake": STAKE,
            "odds": float(quote["odds"]), "odds_source": "Superbet",
            "odds_market": quote.get("market"), "odds_updated_at": quote.get("updated_at"),
            "bet_url": superbet_btts_full_time_url(candidate["event"].get("url"), quote)
                or candidate["event"].get("url") or "",
            "analysis": candidate["history_analysis"], "settled": False,
            "risk_tier": candidate.get("risk_tier", "MAIN"),
            "delivery_status": "pending", "pick_number": len(value_picks) + 1,
            "telegram_batch_message": True, "telegram_format_version": 1,
            "value_opportunity": True, "counts_toward_daily_limit": False,
        }
        state.setdefault("picks", []).append(pick)
        if not isinstance(state.get("duplicate_guard"), list):
            state["duplicate_guard"] = []
        state["duplicate_guard"].append(pick)
        value_picks.append(pick)
        save_state(state)
    if not value_picks:
        return
    try:
        message = format_btts_ft_pick_list(
            value_picks, day_key, heading="💎 <b>OKAZJE KURSOWE — BTTS FT</b>"
        )
        response = telegram(message, parse_mode="HTML")
        result = response.get("result", {}) if isinstance(response, dict) else {}
        if isinstance(result, list):
            result = result[0] if result else {}
        message_id = result.get("message_id")
        if not message_id:
            raise RuntimeError("Telegram nie zwrócił message_id dla listy OKAZJI KURSOWYCH.")
        sent_at = now_local().isoformat()
        for pick in value_picks:
            pick["telegram_message_id"] = message_id
            pick["telegram_list_message_id"] = message_id
            pick["delivery_status"] = "sent"
            pick["sent_at"] = sent_at
        save_state(state)
        print(f"WYSŁANO OKAZJE KURSOWE: {len(value_picks)}/5; Telegram ID={message_id}.", flush=True)
    except Exception as exc:
        for pick in value_picks:
            if pick.get("delivery_status") != "sent":
                pick["delivery_status"] = "failed"
                pick["delivery_error"] = f"{type(exc).__name__}: {exc}"
        save_state(state)
        print(f"OKAZJA KURSOWA — wysyłka nieudana: {type(exc).__name__}: {exc}", flush=True)


def _send_prematch_superbet_btts_picks_for_date(state, scan_date, overnight_only=False):
    """Scan Superbet football offer and publish verified standalone BTTS FT prices."""
    target_day = scan_date
    day_key = target_day.isoformat()
    dry_run = os.getenv("BTTS_DRY_RUN", "").strip().lower() in {"1", "true", "yes", "on"}
    if not dry_run and day_key in set(state.get("daily_btts_closers_sent", [])):
        print(f"BTTS FT: dzień {day_key} ma już grafikę zamknięcia; nie dokładam nowych typów.", flush=True)
        return

    sent_today = btts_ft_sent_picks_on_day(state, day_key)
    remaining = 10 if dry_run else max(0, MAX_DAILY_BTTS_FT_PICKS - len(sent_today))
    if not dry_run and remaining < 1:
        print(
            f"Limit puli {MAX_DAILY_BTTS_DOUBLES} dubli BTTS FT (8 meczów) osiągnięty dla {day_key}; "
            "kontynuuję skan wyłącznie w poszukiwaniu dodatkowych OKAZJI KURSOWYCH (limit 5).",
            flush=True,
        )

    # Use the existing public, date-scoped Superbet event feed; no BSD token/API required.
    events = superbet_prematch_event_links(target_day)
    fixtures = scheduled_fixtures_today(events, [target_day])
    if overnight_only:
        fixtures = [m for m in fixtures if btts_is_overnight_kickoff(kickoff_datetime(m))]
        print(f"BTTS FT NOC: po filtrze godzin 00:00–05:59 pozostało {len(fixtures)} meczów.", flush=True)
    if not fixtures:
        print(f"Superbet BTTS FT: brak przyszłych meczów na {day_key}.", flush=True)
        return

    event_by_id = {
        str(event.get("event_id")): event for event in events
        if event.get("event_id") not in (None, "")
    }
    shortlist = []
    for match in fixtures:
        home, away = teams(match)
        kickoff = kickoff_datetime(match)
        event_id = str(match.get("id", "")).removeprefix("superbet:")
        event = event_by_id.get(event_id)
        if not event or not kickoff:
            print(f"BTTS DRY DIAG: odrzut fixture {home} - {away}: brak eventu Superbet lub godziny rozpoczęcia.", flush=True)
            continue
        league_source = (
            extract_superbet_competition_name(event)
            or first(match, "competition_name", "competition", "league_name", default="")
        )
        if isinstance(league_source, dict):
            league_source = first(league_source, "name", "title", default="")
        if is_israeli_btts_competition(league_source, event):
            print(
                f"BTTS FT: pomijam ligę Izraela — {home} - {away} "
                f"({league_source or 'kraj z metadanych'}).",
                flush=True,
            )
            continue
        if is_jamaican_btts_competition(league_source, event):
            print(
                f"BTTS FT: pomijam ligę Jamajki — {home} - {away} "
                f"({league_source or 'Jamajka z metadanych'}).",
                flush=True,
            )
            continue
        if is_south_african_btts_competition(league_source, event):
            print(
                f"BTTS FT: pomijam rozgrywki RPA — {home} - {away} "
                f"({league_source or 'kraj z metadanych'}).",
                flush=True,
            )
            continue
        if is_italian_btts_competition(league_source, event):
            print(
                f"BTTS FT: pomijam włoskie rozgrywki poza Serie A — {home} - {away} "
                f"({league_source or 'Serie B z kraju IT'}).",
                flush=True,
            )
            continue
        # Missing competition metadata is NOT a reason to discard a fixture.
        # Use a verified label when available; otherwise mark it explicitly and
        # analyze each team's broader verified match history (without guessing a league).
        league, league_source_name = resolve_btts_competition(
            home, away, kickoff, preferred=league_source
        )
        league_confirmed = btts_competition_is_confirmed(league)
        if not league_confirmed:
            print(
                f"Superbet BTTS FT: pomijam {home} - {away}: brak potwierdzonej nazwy rozgrywek.",
                flush=True,
            )
            continue
        identifier = str(match.get("id") or match_identifier(match) or match.get("_bot_slug") or "")
        if same_fixture_pick_exists(
            state, identifier, home, away, day_key, BTTS_FT_MARKET,
            slug=match.get("_bot_slug"), competition=league,
        ):
            print(f"BTTS DRY DIAG: odrzut {home} - {away}: duplikat już zapisany dla {day_key}.", flush=True)
            continue
        shortlist.append({
            "match": match, "event": event, "event_id": event_id,
            "id": identifier, "home": home, "away": away,
            "kickoff": kickoff, "league": league,
            "analysis_league": league if league_confirmed else "",
            "league_confirmed": league_confirmed,
        })

    if not shortlist:
        print("Superbet BTTS FT: brak nowych spotkań po filtrze ligi i duplikatów.", flush=True)
        return

    # Fetch actual Superbet event markets in parallel. Only the standalone full-time
    # BTTS YES selection is accepted; combination and half-time markets are rejected.
    event_details = {}
    def fetch_detail(item):
        return item["event_id"], superbet_event_detail(item["event_id"], probe_subscription=False)

    print(f"Superbet BTTS FT: sprawdzam rynki dla {len(shortlist)} spotkań równolegle.", flush=True)
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(fetch_detail, item) for item in shortlist]
        for future in as_completed(futures):
            try:
                event_id, detail = future.result()
                event_details[str(event_id)] = detail
            except Exception as exc:
                print(f"BTTS DRY DIAG: błąd pobierania rynku: {type(exc).__name__}: {exc}", flush=True)

    eligible = []
    market_quotes_in_range = 0
    history_rejected = 0
    for item in shortlist:
        detail = event_details.get(item["event_id"])
        if not detail:
            print(f"BTTS DRY DIAG: odrzut {item['home']} - {item['away']}: brak szczegółów rynku Superbet.", flush=True)
            continue
        quote = extract_superbet_btts_full_time(detail)
        if not quote:
            print(f"BTTS DRY DIAG: odrzut {item['home']} - {item['away']}: brak rynku BTTS TAK FT.", flush=True)
            continue
        if not btts_prematch_odds_gate(quote):
            print(f"BTTS DRY DIAG: odrzut {item['home']} - {item['away']}: kurs {quote.get('odds')} poza zakresem 1.60–2.40.", flush=True)
            continue
        market_quotes_in_range += 1
        one_x_two = extract_superbet_1x2_full_time(detail)
        # Kurs 1X2 jest kryterium punktowym, a nie twardym filtrem.
        # Brak danych 1X2 oznacza 0 punktów w tym kryterium.
        history_analysis = btts_recent_form_analysis(
            item["home"], item["away"], item["kickoff"],
            league=item.get("analysis_league", item["league"]),
            odds=quote.get("odds"), one_x_two=one_x_two,
        )
        if not history_analysis:
            # Brak H2H lub małej próbki nie blokuje meczu. Gdy nie ma danych
            # formy z bieżącego sezonu, zachowujemy zweryfikowany kurs jako
            # neutralną ocenę rynkową; nie udajemy analizy statystycznej.
            market_odds = float(quote.get("odds"))
            market_probability = 1.0 / market_odds
            market_score = round(market_probability * 100.0, 1)
            market_metrics = {
                "score_points": market_score, "model_probability": market_probability,
                "raw_model_probability": market_probability, "poisson_probability": market_probability,
                "sample_reliability": 0.0, "market_quote_verified": True,
                "market_implied_probability": market_probability, "value_edge": 0.0,
                "stat_value_edge": 0.0, "value_signal": False, "form_points": 0.0,
                "attack_defence_points": 0.0, "balance_points": 0.0, "value_points": 0.0,
                "h2h_points": 0.0, "home_btts_played": 0, "away_btts_played": 0,
            }
            history_analysis = {
                "score": market_score, "metrics": market_metrics,
                "samples": {"home": 0, "away": 0, "home_venue": 0, "away_venue": 0},
                "method": "verified_market_fallback_no_history_block",
                "league_folder": "",
            }
            print(
                f"BTTS FT: brak wystarczającej próbki dla {item['home']} - {item['away']}; "
                "H2H nie blokuje meczu, zastosowano neutralny fallback rynkowy.",
                flush=True,
            )
        metrics = history_analysis.get("metrics", {})
        print(
            f"BTTS FT OCENA: {item['home']} - {item['away']}: "
            f"{metrics.get('score_points', 0)}/100 "
            f"(forma={metrics.get('form_points', 0)}, "
            f"atak/obrona={metrics.get('attack_defence_points', 0)}, "
            f"1X2={metrics.get('balance_points', 0)}, "
            f"value={metrics.get('value_points', 0)}, "
            f"H2H={metrics.get('h2h_points', 0)}); "
            f"kurs BTTS={quote.get('odds')}.",
            flush=True,
        )
        eligible.append({
            **item, "quote": quote, "one_x_two": one_x_two,
            "history_analysis": history_analysis,
        })

    # Ranking dnia: wynik punktowy 0–100.
    ranked_candidates = sorted(eligible, key=lambda item: (
        -float(item["history_analysis"].get("metrics", {}).get("score_points") or 0),
        -float(item["history_analysis"].get("metrics", {}).get("stat_value_edge") or 0),
        item["kickoff"], item["home"], item["away"],
    ))
    # Publish the normal BTTS FT ranking regardless of VALUE status.
    # A passing VALUE assessment adds a separate Polish annotation to that pick.
    eligible = ranked_candidates[:min(10, remaining)] if not dry_run else ranked_candidates[:10]
    for candidate in eligible:
        points = float(candidate["history_analysis"]["metrics"].get("score_points") or 0)
        candidate["risk_tier"] = (
            "MAIN" if points >= 60
            else "LOW_DAY" if points >= 40
            else "WATCH"
        )
    print(
        f"BTTS FT: lista dnia — {len(eligible)}/10 najwyżej ocenionych, "
        "przeanalizowanych kandydatów; poziom ryzyka oznaczony przy każdym.",
        flush=True,
    )


    print(
        f"Superbet BTTS FT DIAGNOSTYKA: terminarz={len(fixtures)}, "
        f"ligowe spotkania po filtrach={len(shortlist)}, "
        f"potwierdzone kursy BTTS FT 1.55–2.40={market_quotes_in_range}, "
        f"odrzuty z braku historii={history_rejected}, "
        f"z historią do oceny={len(ranked_candidates)}, "
        f"wybrane zwykłe BTTS FT={len(eligible)}, "
        f"z dodatkową etykietą OKAZJA KURSOWA={sum(1 for item in eligible if item['history_analysis'].get('metrics', {}).get('value_signal'))}; "
        f"źródło kursów=Superbet public feed (bez BSD_API_TOKEN).",
        flush=True,
    )

    if os.getenv("BTTS_DRY_RUN", "").strip().lower() in {"1", "true", "yes", "on"}:
        print("BTTS DRY RUN: zakończono skan. Nie zapisuję typów do state.json i nic nie wysyłam na Telegram.", flush=True)
        for rank, candidate in enumerate(eligible, 1):
            metrics = candidate["history_analysis"].get("metrics", {})
            print(
                f"DRY RUN #{rank}: {candidate['home']} - {candidate['away']} | "
                f"{candidate['league']} | {candidate['kickoff'].isoformat()} | "
                f"Superbet BTTS={candidate['quote'].get('odds')} | "
                f"Poisson={metrics.get('poisson_probability')} | "
                f"lambda={metrics.get('expected_home_goals')}/{metrics.get('expected_away_goals')} | "
                f"score={metrics.get('score_points')} | H2H=OFF",
                flush=True,
            )
        return

    sent_today = btts_ft_sent_picks_on_day(state, day_key)
    sent_count = len(sent_today)
    next_number = max((int(p.get("pick_number") or 0) for p in sent_today), default=0) + 1
    batch_picks = []
    # Daily list is independent of doubles: keep every qualifying single,
    # including an odd final pick. Doubles are built separately from the first four.
    eligible = eligible[:remaining]
    for candidate in eligible:
        if sent_count + len(batch_picks) >= MAX_DAILY_BTTS_FT_PICKS:
            break
        # Reuse the verified event detail fetched in the parallel market pass.
        # A second serial request per candidate made the scan needlessly slow.
        final_detail = event_details.get(candidate["event_id"])
        if not final_detail:
            print(f"Końcowa kontrola Superbet BTTS FT: brak pobranych danych dla {candidate['home']} - {candidate['away']}.", flush=True)
            continue
        final_quote = extract_superbet_btts_full_time(final_detail)
        final_1x2 = extract_superbet_1x2_full_time(final_detail)
        if (not final_quote or not btts_prematch_odds_gate(final_quote)
                or abs(float(final_quote["odds"]) - float(candidate["quote"]["odds"])) > 0.005):
            print(f"Superbet BTTS FT: kurs zmienił się lub rynek zniknął — pomijam {candidate['home']} - {candidate['away']}.", flush=True)
            continue
        if same_fixture_pick_exists(
            state, candidate["id"], candidate["home"], candidate["away"],
            day_key, BTTS_FT_MARKET, competition=candidate["league"],
        ):
            continue

        quote = final_quote
        kickoff = candidate["kickoff"]
        bet_url = superbet_btts_full_time_url(candidate["event"].get("url"), quote)
        pick = {
            "key": f"{candidate['id']}:{BTTS_FT_MARKET}",
            "id": candidate["id"], "slug": candidate["match"].get("_bot_slug") or "",
            "home": candidate["home"], "away": candidate["away"],
            "league": candidate["league"],
            "competition_category": fixture_category_signature(
                candidate["home"], candidate["away"], candidate["league"]
            ),
            "date": day_key, "kickoff_time": kickoff.isoformat(),
            "market": BTTS_FT_MARKET, "stake": STAKE,
            "odds": float(quote["odds"]), "odds_source": "Superbet",
            "odds_market": quote.get("market"),
            "odds_updated_at": quote.get("updated_at"),
            "bet_url": bet_url or candidate["event"].get("url") or "",
            "analysis": candidate["history_analysis"], "settled": False,
            "risk_tier": candidate.get("risk_tier", "MAIN"),
            "value_opportunity": bool(candidate["history_analysis"].get("metrics", {}).get("value_signal")),
            "counts_toward_daily_limit": True,
            "delivery_status": "pending", "pick_number": next_number,
            "telegram_batch_message": True,
            "telegram_format_version": 2,
        }
        state.setdefault("picks", []).append(pick)
        if not isinstance(state.get("duplicate_guard"), list):
            state["duplicate_guard"] = []
        state["duplicate_guard"].append(pick)
        batch_picks.append(pick)
        next_number += 1
        save_state(state)

    # Only BTTS doubles are published. Never send a singles list or a separate
    # value-opportunity message.
    if not batch_picks:
        print("BTTS DUBLE: brak nowych kandydatów do publikacji.", flush=True)
        return

    # Count already published doubles for this Warsaw-local day. Each Telegram
    # poster has one message id shared by the two fixtures in that pair.
    sent_double_ids = {
        str(pick.get("telegram_double_message_id"))
        for pick in state.get("picks", [])
        if pick.get("date") == day_key
        and pick.get("market") == BTTS_FT_MARKET
        and pick.get("telegram_double_message_id")
    }
    counted_double_ids = {
        str(pick.get("telegram_double_message_id"))
        for pick in btts_ft_sent_picks_on_day(state, day_key)
        if pick.get("telegram_double_message_id")
    }
    double_number_offset = len(sent_double_ids)
    remaining_doubles = max(0, MAX_DAILY_BTTS_DOUBLES - len(counted_double_ids))
    if remaining_doubles == 0:
        print(
            f"BTTS DUBLE: limit {MAX_DAILY_BTTS_DOUBLES}/{MAX_DAILY_BTTS_DOUBLES} wykorzystany "
            f"dla {day_key}; pomijam kolejne publikacje.",
            flush=True,
        )
        for pick in batch_picks:
            if pick.get("delivery_status") != "sent":
                pick["delivery_status"] = "not_published_daily_double_limit"
        save_state(state)
        return

    def double_quality(pick):
        metrics = (pick.get("analysis") or {}).get("metrics", {})
        score = float(metrics.get("score_points") or 0)
        probability = float(metrics.get("model_probability") or 0)
        edge = float(metrics.get("value_edge") or 0)
        reliability = float(metrics.get("sample_reliability") or 0)

        # In market-only mode there is deliberately no historical sample.
        # Admit a leg only when its standalone Superbet BTTS FT market is
        # verified and its implied probability is at least 52% (odds <= 1.923).
        # For legacy/statistical records retain the stricter sample-based gate.
        market_only = (
            (pick.get("analysis") or {}).get("method")
            in {
                "verified_market_only_no_team_history",
                "verified_market_fallback_no_history_block",
            }
        )
        if market_only:
            passed = (
                metrics.get("market_quote_verified") is True
                and score >= 52.0
                and probability >= 0.52
            )
        else:
            passed = (
                score >= 50.0
                and probability >= 0.54
                and reliability >= 0.50
            )
        return passed, score, probability, edge, reliability

    double_pool = []
    for pick in batch_picks:
        passed, score, probability, edge, reliability = double_quality(pick)
        print(
            f"BTTS DUBLE GATE: {pick.get('home')} - {pick.get('away')}: "
            f"{'PASS' if passed else 'REJECT'}; score={score:.1f}, "
            f"P={probability:.1%}, edge={edge:.1%}, reliability={reliability:.2f}.",
            flush=True,
        )
        if passed:
            double_pool.append(pick)

    double_picks = sorted(
        double_pool,
        key=lambda pick: (
            -float((pick.get("analysis") or {}).get("metrics", {}).get("score_points") or 0),
            -float((pick.get("analysis") or {}).get("metrics", {}).get("model_probability") or 0),
            -float((pick.get("analysis") or {}).get("metrics", {}).get("value_edge") or 0),
            kickoff_datetime({"kickoff_time": pick.get("kickoff_time")}) or now_local(),
        ),
    )[:remaining_doubles * 2]
    total_doubles = len(double_picks) // 2
    if total_doubles == 0:
        print(
            f"BTTS DUBLE: tylko {len(double_picks)}/2 wymaganych kandydatów przeszło próg jakości; "
            "nie wysyłam niepełnego dubla.",
            flush=True,
        )
        for pick in batch_picks:
            if pick.get("delivery_status") != "sent":
                pick["delivery_status"] = "not_selected_for_double"
        save_state(state)
        return

    # Zapisz identyfikator dubla dla aplikacji PRZED jakąkolwiek próbą Telegrama.
    # Feed mobilny nie może zależeć od tego, czy Telegram przyjmie wiadomość.
    for double_index in range(total_doubles):
        pair = double_picks[double_index * 2:double_index * 2 + 2]
        absolute_double_number = double_number_offset + double_index + 1
        mobile_key = f"{day_key}:{absolute_double_number}"
        for pick in pair:
            pick["mobile_double_key"] = mobile_key
            pick["mobile_double_number"] = absolute_double_number
            pick["mobile_publishable"] = True
        save_state(state)

    # Publish the prepared doubles to the Android feed before any Telegram call.
    # The later workflow step retries publication if Cloudflare is temporarily unavailable.
    try:
        from scripts.publish_mobile_feed import build_feed, publish
        publish(build_feed(state))
    except Exception as exc:
        print(f"BTTS mobile feed: publikacja przed Telegramem nieudana, wykona ją krok workflow: {type(exc).__name__}: {exc}", flush=True)

    if total_doubles:
        try:
            telegram(
                "━━━━━━━━━━━━━━━━━━\\n"
                "🔥 <b>DUBLE DNIA BTTS</b> 🔥\\n"
                "━━━━━━━━━━━━━━━━━━",
                parse_mode="HTML",
            )
            print("WYSŁANO NAGŁÓWEK: DUBLE DNIA BTTS.", flush=True)
        except Exception as exc:
            print(f"Telegram: nagłówek dubli pominięty, aplikacja publikuje niezależnie: {type(exc).__name__}: {exc}", flush=True)

    for double_index in range(total_doubles):
        pair = double_picks[double_index * 2:double_index * 2 + 2]
        try:
            absolute_double_number = double_number_offset + double_index + 1
            series_total = double_number_offset + total_doubles
            if not TELEGRAM_TOKEN or not CHAT_ID:
                raise RuntimeError("Brak konfiguracji Telegram — dubel pozostaje dostępny w aplikacji.")
            double_message_id = send_btts_double_photo(
                pair, absolute_double_number, series_total
            )
            sent_at = now_local().isoformat()
            for pick in pair:
                pick["telegram_double_number"] = absolute_double_number
                pick["telegram_double_message_id"] = double_message_id
                pick["telegram_double_sent_at"] = sent_at
                pick["delivery_status"] = "sent"
                pick["sent_at"] = sent_at
            save_state(state)
            print(
                f"WYSŁANO BTTS DUBEL {absolute_double_number}/"
                f"{series_total}: {pair[0].get('home')} - {pair[0].get('away')} + "
                f"{pair[1].get('home')} - {pair[1].get('away')}; Telegram ID={double_message_id}.",
                flush=True,
            )
            if double_index + 1 < total_doubles:
                send_btts_double_spacer()
                time.sleep(1.2)
        except Exception as exc:
            for pick in pair:
                pick["delivery_status"] = "failed"
                pick["delivery_error"] = f"{type(exc).__name__}: {exc}"
            save_state(state)
            print(f"BTTS DUBLE — wysyłka dubla nieudana: {type(exc).__name__}: {exc}", flush=True)
            break


def send_prematch_superbet_btts_picks(state):
    """Scan today's remaining fixtures plus the next overnight window (00:00–05:59)."""
    current = now_local().astimezone(TZ)
    today = current.date()
    tomorrow = today + timedelta(days=1)
    print(
        f"BTTS FT: skan dnia {today.isoformat()} oraz nocnego okna "
        f"{tomorrow.isoformat()} 00:00–05:59 (Europe/Warsaw); "
        f"publikacja wyłącznie dubli, maks. {MAX_DAILY_BTTS_DOUBLES}/dzień.",
        flush=True,
    )
    # Today's remaining fixtures keep their own daily cap and date.
    _send_prematch_superbet_btts_picks_for_date(state, today, overnight_only=False)
    # Include the overnight period after midnight as part of the night slate.
    # These are explicitly tomorrow-dated fixtures, limited to 00:00–05:59;
    # all other matches tomorrow remain excluded.
    _send_prematch_superbet_btts_picks_for_date(state, tomorrow, overnight_only=True)


def send_manual_archive_resend(state):
    """Send a queued manual pick with the day signature as a separate message."""
    item = state.get("manual_archive_resend")
    if not item:
        return
    home, away = item["home"], item["away"]
    if item.get("kind") == "btts_ft_pick":
        # Send the day marker in its own Telegram message, once only.
        if not item.get("standalone_header_sent"):
            header_result = telegram("🔥 KOLEJNY DZIEŃ Z BTTS!")
            header_message = header_result.get("result", {}) if isinstance(header_result, dict) else {}
            if isinstance(header_message, list):
                header_message = header_message[0] if header_message else {}
            item["standalone_header_sent"] = True
            item["standalone_header_message_id"] = header_message.get("message_id")
            save_state(state)
        message = format_btts_ft_pick_message(item, int(item.get("pick_number") or 1))
    else:
        message = (
            "🧪 ARCHIWALNY TEST WYSYŁKI — MECZ ZAKOŃCZONY\n"
            f"⚽ {home} – {away}\n"
            f"🏆 Liga: {item.get('league', 'Brazylia')}\n"
            f"🎯 Rynek: {item.get('market', 'typ archiwalny')}\n"
            f"📈 Kurs z wcześniejszego typu: {float(item.get('odds', 0)):.2f}\n"
            f"🏁 Wynik końcowy: {item.get('result', 'brak')}\n"
            "To wyłącznie test wysyłki i herbów — nie jest aktualnym typem."
        )
    response = telegram(message)
    result = response.get("result", []) if isinstance(response, dict) else []
    message_id = None
    if isinstance(result, list) and result:
        message_id = result[0].get("message_id")
    elif isinstance(result, dict):
        message_id = result.get("message_id")
    state.pop("manual_archive_resend", None)
    state["last_manual_archive_resend"] = {
        "home": home, "away": away, "sent_at": now_local().isoformat(),
        "telegram_message_id": message_id,
        "header_message_id": item.get("standalone_header_message_id"),
    }
    save_state(state)
    print(f"WYSŁANO ARCHIWALNY TEST: {home} - {away}; message_id={message_id}", flush=True)

def repair_manual_archive_caption(state):
    """Move the next-day BTTS signature above the already resent pick."""
    pending = state.get("manual_archive_caption_repair_pending")
    if not pending:
        return
    message_id = pending.get("telegram_message_id")
    pick_key = pending.get("pick_key")
    pick = next((p for p in state.get("picks", []) if p.get("key") == pick_key), None)
    if not pick or not message_id:
        raise ValueError("Brak typu lub message_id do poprawienia podpisu kolejnego dnia.")
    # The day signature is its own Telegram text message, never part of a pick.
    if not pending.get("standalone_header_message_id"):
        header_result = telegram("🔥 KOLEJNY DZIEŃ Z BTTS!")
        header_message = header_result.get("result", {}) if isinstance(header_result, dict) else {}
        if isinstance(header_message, list):
            header_message = header_message[0] if header_message else {}
        pending["standalone_header_message_id"] = header_message.get("message_id")
        save_state(state)
    message = format_btts_ft_pick_message(pick, int(pick.get("pick_number") or 1))
    telegram_edit_btts_pick(message, message_id)
    state.pop("manual_archive_caption_repair_pending", None)
    state["manual_archive_caption_repaired_at"] = now_local().isoformat()
    state["manual_archive_caption_repaired_message_id"] = message_id
    save_state(state)
    print(f"ODDZIELONO NAGŁÓWEK DNIA OD TYPU BTTS; pick_message_id={message_id}", flush=True)


def repair_manual_pick_number_captions(state):
    """Edit specific manually resent Telegram picks to their requested numbers."""
    pending = state.get("manual_pick_number_repairs", [])
    if not pending:
        return
    remaining = []
    for item in pending:
        pick_key = item.get("pick_key")
        message_id = item.get("message_id")
        number = int(item.get("pick_number") or 0)
        pick = next((p for p in state.get("picks", []) if p.get("key") == pick_key), None)
        if not pick or not message_id or number < 1:
            remaining.append(item)
            continue
        try:
            telegram_edit_btts_pick(format_btts_ft_pick_message(pick, number), message_id)
            pick["pick_number"] = number
            pick["pick_number_override"] = number
            print(f"POPRAWIONO NUMER RĘCZNIE W TELEGRAMIE: {pick.get('home')} - {pick.get('away')} → TYP NR. {number}; message_id={message_id}", flush=True)
        except Exception as exc:
            remaining.append(item)
            print(f"Nie udało się poprawić ręcznego numeru: {type(exc).__name__}: {exc}", flush=True)
    state["manual_pick_number_repairs"] = remaining
    save_state(state)

def repair_sent_btts_league_captions(state):
    """Edit published Telegram captions with verified Polish leagues and corrected sequential pick numbers."""
    number_fixes = {
        ("aguila", "municipal limeno"): 3,
        ("atletico balboa", "cd inca"): 4,
        ("academia puerto cabello", "monagas"): 5,
        ("aurora fc", "mixco"): 6,
    }
    fixes = {
        ("aguila", "municipal limeno"): "Salwadorska Primera División",
        ("atletico balboa", "cd inca"): "Salwadorska Primera División",
        ("academia puerto cabello", "monagas"): "Wenezuelska Primera División — Clausura, grupa B",
        ("aurora fc", "mixco"): "Gwatemalska Liga Narodowa",
        ("colon santa fe (r)", "central cordoba (r)"): "Argentyńska Liga Rezerw — Torneo Proyección",
        ("ceara b", "atletico ce"): "Brazylijski Puchar Fares Lopes",
        ("albirex niigata (k)", "sanfrecce hiroshima (k)"): "Japońska WE League — kobiety",
    }
    for pick in state.get("picks", []):
        if pick.get("market") != BTTS_FT_MARKET or pick.get("delivery_status") != "sent":
            continue
        if pick.get("telegram_batch_message"):
            continue
        if not pick.get("telegram_message_id") or not pick.get("league_caption_repair_pending"):
            continue
        key = (str(pick.get("home") or "").strip().casefold(),
               str(pick.get("away") or "").strip().casefold())
        league = fixes.get(key)
        corrected_number = number_fixes.get(key)
        if not league or not corrected_number:
            continue
        # Enforce the requested sequence on every repair run; do not trust stale state.
        pick["pick_number"] = corrected_number
        pick["league"] = league
        pick.setdefault("analysis", {}).setdefault("metrics", {})["league"] = league
        try:
            message = format_btts_ft_pick_message(pick, int(pick.get("pick_number") or 1))
            telegram_edit_btts_pick(message, pick["telegram_message_id"])
            pick["league_caption_repair_pending"] = False
            pick["league_caption_repaired_at"] = now_local().isoformat()
            save_state(state)
            print(f"POPRAWIONO LIGĘ W TELEGRAMIE: {pick.get('home')} - {pick.get('away')} → {league}; message_id={pick.get('telegram_message_id')}", flush=True)
        except Exception as exc:
            print(f"Nie udało się poprawić ligi w Telegramie dla {pick.get('home')} - {pick.get('away')}: {type(exc).__name__}: {exc}", flush=True)


def btts_new_day_scan_gate(state, current=None):
    """Allow BTTS scans at any hour; unresolved prior-day picks never block new scans."""
    current = current or now_local()
    current = current.astimezone(TZ) if current.tzinfo else current.replace(tzinfo=TZ)

    previous_day = (current.date() - timedelta(days=1)).isoformat()
    previous_picks = [
        pick for pick in state.get("picks", [])
        if pick.get("market") == BTTS_FT_MARKET
        and pick.get("delivery_status", "sent") == "sent"
        and not pick.get("exclude_from_settlement")
        and str(pick.get("date") or "")[:10] == previous_day
    ]
    if not previous_picks:
        return True, "brak typów z poprzedniego dnia"

    pending = [
        pick for pick in previous_picks
        if not pick.get("settled")
        or not pick.get("telegram_message_id")
        or pick.get("settlement_notification_retry")
    ]
    if pending:
        # An unresolved result from a previous date must remain pending and
        # visible in its own daily report, but must not freeze all future
        # BTTS scans indefinitely. New picks keep today's date and quota.
        print(
            f"BTTS FT: UWAGA — poprzedni dzień {previous_day} ma "
            f"{len(pending)} nierozliczonych typów; nie blokuję dzisiejszego skanu.",
            flush=True,
        )

    closed_days = set(state.get("daily_btts_closers_sent", []))
    if previous_day not in closed_days:
        if pending:
            return True, (
                f"poprzedni dzień {previous_day} ma nierozliczone typy; "
                "pozostają w kolejce, ale dzisiejszy skan jest odblokowany"
            )
        return False, f"poprzedni dzień {previous_day} nie ma jeszcze wysłanego zamknięcia"
    if pending:
        return True, (
            f"poprzedni dzień {previous_day} ma nierozliczone typy; "
            "dzisiejszy skan odblokowany, rozliczenia pozostają osobno"
        )
    return True, f"poprzedni dzień {previous_day} rozliczony i zamknięty"



_SUPERBET_OFFSIDES_MARKET_IDS = None

def superbet_offsides_market_catalog():
    """Resolve numeric Superbet marketIds to their public market labels."""
    global _SUPERBET_OFFSIDES_MARKET_IDS
    if _SUPERBET_OFFSIDES_MARKET_IDS is not None:
        return _SUPERBET_OFFSIDES_MARKET_IDS
    _SUPERBET_OFFSIDES_MARKET_IDS = {}
    base = "https://production-superbet-offer-pl.freetls.fastly.net"
    headers = {
        **HEADERS, "Origin": "https://superbet.pl",
        "Referer": "https://superbet.pl/",
        "Accept": "application/json, text/plain, */*",
    }
    urls = (
        f"{base}/v2/pl-PL/struct",
        f"{base}/subscription/v2/pl-PL/structure",
    )
    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        labels = []
        for key in ("marketName", "market_name", "name", "label", "title",
                    "description", "displayName", "marketTitle"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                labels.append(value.strip())
        label = " ".join(labels)
        normalized = label.lower().replace("ł", "l")
        if any(term in normalized for term in ("spalone", "offside")):
            for key in ("marketId", "market_id", "id", "code"):
                value = node.get(key)
                if value not in (None, "") and not isinstance(value, (dict, list)):
                    _SUPERBET_OFFSIDES_MARKET_IDS[str(value)] = label
            # Some catalogues use the numeric market id as the object's key.
            for key, value in node.items():
                if str(key).isdigit():
                    _SUPERBET_OFFSIDES_MARKET_IDS.setdefault(str(key), label)
        for key, value in node.items():
            if isinstance(value, dict):
                # A keyed catalogue may store market records as { "123": {...} }.
                if str(key).isdigit():
                    child_labels = [
                        str(value.get(k)) for k in ("marketName", "market_name", "name", "label", "title")
                        if value.get(k) not in (None, "")
                    ]
                    child_label = " ".join(child_labels)
                    if any(term in child_label.lower().replace("ł", "l") for term in ("spalone", "offside")):
                        _SUPERBET_OFFSIDES_MARKET_IDS[str(key)] = child_label
                walk(value)
            elif isinstance(value, list):
                walk(value)
    for url in urls:
        try:
            response = requests.get(url, headers=headers, timeout=18)
            response.raise_for_status()
            walk(response.json())
        except Exception as exc:
            print(f"Superbet market catalog {url.rsplit('/', 1)[-1]}: {type(exc).__name__}: {exc}", flush=True)
    print(f"Superbet market catalog: rozpoznane identyfikatory spalonych: {_SUPERBET_OFFSIDES_MARKET_IDS}", flush=True)
    return _SUPERBET_OFFSIDES_MARKET_IDS


def extract_superbet_match_offsides_over(event_detail):
    """Extract a real open full-match total-offsides Over 2.5 quote."""
    def norm(value):
        value = str(value or "").replace("ł", "l").replace("Ł", "L")
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
        value = re.sub(r"(?<=\d),(?=\d)", ".", value)
        return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.]+", " ", value)).strip()

    def valid_price(raw):
        try:
            value = float(str(raw).replace(",", "."))
        except (TypeError, ValueError):
            return None
        return value if 1.60 <= value <= 3.00 else None

    # Superbet's event endpoint returns the actual market rows in a FLAT
    # "odds" array (marketName/name/info/price), not in "markets".
    # Parse that native shape first; the old recursive parser missed it.
    flat_rows = event_detail.get("odds") if isinstance(event_detail, dict) else None
    flat_matches = {}
    if isinstance(flat_rows, list):
        for row in flat_rows:
            if not isinstance(row, dict):
                continue
            market_name = str(first(row, "marketName", "market_name", "marketGroupName", "market_group_name", default=""))
            market_id = str(first(row, "marketId", "market_id", default=""))
            catalog_label = superbet_offsides_market_catalog().get(market_id, "")
            market_label = catalog_label or market_name
            selection_name = str(first(row, "name", "selectionName", "selection_name", "code", default=""))
            info = str(first(row, "info", "description", "selectionInfo", default=""))
            market_text = norm(market_label)
            combined = norm(" ".join((market_label, market_name, selection_name, info)))
            if not any(token in combined for token in ("spalone", "offsides", "offside")):
                continue
            # Only the match total: reject team, half, minute and extra-time markets.
            if any(token in market_text for token in (
                "druzyn", "team", "gospodarz", "gosci", "home", "away",
                "1 pol", "pierwsza polowa", "first half", "1st half",
                "2 pol", "druga polowa", "second half", "2nd half",
                "minute", "minuta", "dogryw", "extra time",
            )):
                continue
            # When the market label itself is generic, reject team/half qualifiers
            # anywhere in the market's descriptive text as well.
            if any(token in combined for token in (
                "spalone druzyny", "spalone gospodarza", "spalone gosci",
                "team offsides", "home offsides", "away offsides",
                "first half", "second half", "1 polowa", "2 polowa",
            )):
                continue
            status = str(first(row, "status", "oddStatus", "state", default="")).strip().lower()
            if status and status not in {"active", "opened", "open", "1", "true", "available"}:
                continue
            if not status and first(row, "offerStateId", default=1) not in (1, "1", True):
                continue

            line_raw = first(
                row, "specialBetValue", "special_bet_value", "line", "total",
                "handicap", "specifier", "value", default=None,
            )
            selection_text = norm(" ".join((selection_name, info, str(line_raw or ""))))
            over_match = re.search(r"\b(?:over|powyzej|wiecej niz|more than)\s*(\d+(?:\.\d+)?)\b", selection_text)
            line = float(over_match.group(1)) if over_match else None
            if line is None and line_raw not in (None, ""):
                try:
                    line = float(str(line_raw).replace(",", "."))
                except (TypeError, ValueError):
                    line = None
            if line is None or abs(line - 2.5) > 0.001:
                continue
            if not re.search(r"\b(?:over|powyzej|wiecej niz|more than)\b", selection_text):
                continue
            price = valid_price(row.get("price"))
            if price is None:
                continue
            flat_matches.setdefault(line, set()).add(price)

    valid = [(line, next(iter(prices))) for line, prices in flat_matches.items() if len(prices) == 1]
    if valid:
        line, odds = sorted(valid, key=lambda item: item[0])[0]
        return {
            "line": line, "odds": odds,
            "market": "Suma spalonych — cały mecz FT", "source": "Superbet",
        }

    # Compatibility fallback for nested market payloads used by other versions.
    candidates = []
    market_keys = (
        "marketName", "market_name", "marketGroupName", "market_group_name",
        "marketTitle", "market_title", "market", "marketGroup", "market_group",
        "title", "name", "label", "displayName",
    )
    price_keys = ("price", "odds", "oddValue", "odd_value", "oddsValue", "odds_dec")

    def walk(node, inherited_market="", inherited_status=""):
        if isinstance(node, list):
            for child in node:
                walk(child, inherited_market, inherited_status)
            return
        if not isinstance(node, dict):
            return
        local_labels = [
            str(node.get(key)) for key in market_keys
            if node.get(key) not in (None, "") and not isinstance(node.get(key), (dict, list))
        ]
        local_market = " ".join(x for x in (inherited_market, " ".join(local_labels)) if x)
        status_value = first(node, "status", "oddStatus", "state", "isActive", default=None)
        status = str(status_value).strip().lower() if status_value is not None else inherited_status
        if any(node.get(k) not in (None, "") for k in price_keys):
            metadata = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
            selection = first(node, "selectionName", "selection_name", "oddName",
                              "outcomeName", "label", "displayName", "name", default=None)
            if selection in (None, ""):
                selection = first(metadata, "name", "info", "label", default="")
            specifiers = metadata.get("specifiers") if isinstance(metadata.get("specifiers"), dict) else {}
            line_raw = first(node, "line", "total", "handicap", "specifier", "specialBetValue", default=None)
            if line_raw in (None, ""):
                line_raw = first(specifiers, "total", "line", "handicap", default=None)
            candidates.append({
                "market": local_market, "status": status, "selection": str(selection or ""),
                "line_raw": line_raw,
                "price_values": [node.get(key) for key in price_keys if node.get(key) not in (None, "")],
                "metadata": metadata, "display": first(node, "display", "isDisplayed", default=metadata.get("display")),
            })
        for child in node.values():
            if isinstance(child, (dict, list)):
                walk(child, local_market, status)

    walk(event_detail)
    found = {}
    for row in candidates:
        status = row["status"]
        display = row.get("display")
        if status and status not in {"active", "opened", "open", "1", "true", "available"}:
            continue
        if not status and display not in (True, 1, "1", "true", "True"):
            continue
        market = norm(row["market"])
        if not any(token in market for token in ("spalone", "offsides", "offside")):
            continue
        if any(token in market for token in (
            "druzyn", "team", "gospodarz", "gosci", "home", "away",
            "1 pol", "pierwsza polowa", "first half", "1st half",
            "2 pol", "druga polowa", "second half", "2nd half",
            "minute", "minuta", "dogryw", "extra time",
        )):
            continue
        selection = norm(row["selection"])
        match = re.search(r"\b(?:over|powyzej)\s*(\d+(?:\.\d+)?)\b", selection)
        line = float(match.group(1)) if match else None
        if line is None and row["line_raw"] not in (None, ""):
            try:
                line = float(str(row["line_raw"]).replace(",", "."))
            except (TypeError, ValueError):
                line = None
        if line is None or abs(line - 2.5) > 0.001 or not re.search(r"\b(?:over|powyzej)\b", selection):
            continue
        prices = [valid_price(raw) for raw in row["price_values"]]
        if not prices or any(price is None for price in prices) or max(prices) - min(prices) > 0.005:
            continue
        found.setdefault(line, set()).add(prices[0])

    valid = [(line, next(iter(prices))) for line, prices in found.items() if len(prices) == 1]
    if not valid:
        return None
    line, odds = sorted(valid, key=lambda item: item[0])[0]
    return {"line": line, "odds": odds, "market": "Suma spalonych — cały mecz FT", "source": "Superbet"}

def send_daily_offsides_list(state):
    """Publish up to ten verified full-time match offsides Over quotes as one list."""
    current = now_local().astimezone(TZ)
    # Scan today's remaining fixtures in Europe/Warsaw, never tomorrow.
    target_day = current.date()
    day = target_day.isoformat()
    sent_days = state.setdefault("offsides_list_sent_days", [])
    if day in sent_days:
        print(f"SPALONE FT: lista na {day} została już wysłana.", flush=True)
        return

    # User requested today's remaining matches (Warsaw calendar date).
    events_by_id = {}
    for event in superbet_prematch_event_links(target_date=target_day):
        event_id = str(event.get("event_id") or "")
        if event_id:
            events_by_id[event_id] = event
    events = list(events_by_id.values())
    candidates = []
    seen = set()
    for event in events:
        kickoff = superbet_event_kickoff({"fixture": {"utc_date": event.get("time")}})
        if not kickoff or kickoff.date() != target_day or kickoff <= current:
            continue
        home, away = event.get("home", ""), event.get("away", "")
        event_id = str(event.get("event_id") or "")
        fixture_key = re.sub(r"\W+", "", (home + away).lower())
        if not event_id or not fixture_key or fixture_key in seen:
            continue
        seen.add(fixture_key)
        candidates.append((event, kickoff, home, away, event_id))

    candidates.sort(key=lambda item: item[1])
    print(f"SPALONE FT: {len(candidates)} meczów na dziś ({target_day.isoformat()}) z rozpoczęciem po bieżącej godzinie do sprawdzenia.", flush=True)
    picks = []
    details_checked = 0

    # Today-only search: inspect the complete remaining fixture list in one run.
    # Requests are parallelized below; never silently skip 600+ matches.
    scan_batch = list(enumerate(candidates))
    next_cursor = 0

    def fetch_quote(indexed_candidate):
        index, candidate = indexed_candidate
        event, kickoff, home, away, event_id = candidate
        try:
            detail = superbet_event_detail(event_id)
            quote = extract_superbet_match_offsides_over(detail)
            debug = None
            if index < 2:
                markets = detail.get("markets") if isinstance(detail, dict) else None
                sample_market = markets[0] if isinstance(markets, list) and markets else {}
                sample_odds = sample_market.get("odds") if isinstance(sample_market, dict) else None
                sample_odd = sample_odds[0] if isinstance(sample_odds, list) and sample_odds else {}
                debug = (
                    "event_keys=" + str(list(detail.keys())) +
                    "; market_keys=" + str(list(sample_market.keys())[:18] if isinstance(sample_market, dict) else []) +
                    "; market_name=" + str(sample_market.get("name") if isinstance(sample_market, dict) else None) +
                    "; odd_keys=" + str(list(sample_odd.keys())[:18] if isinstance(sample_odd, dict) else []) +
                    "; odd_metadata=" + str(sample_odd.get("metadata") if isinstance(sample_odd, dict) else None) +
                    "; marketCount=" + str(detail.get("marketCount")) +
                    "; odds_type=" + type(detail.get("odds")).__name__ +
                    "; odds_sample=" + repr(detail.get("odds"))[:1200] +
                    "; oddsResults_type=" + type(detail.get("oddsResults")).__name__ +
                    "; oddsResults_sample=" + repr(detail.get("oddsResults"))[:1600] +
                    "; offsides_rows=" + repr([row for row in (detail.get("odds") or []) if isinstance(row, dict) and re.search(r"spalon|offside", str(row.get("marketName", "") + " " + row.get("info", "")).lower())][:8])
                )
            return candidate, quote, debug, None
        except Exception as exc:
            return candidate, None, None, f"{type(exc).__name__}: {exc}"

    for offset in range(0, len(scan_batch), 20):
        if len(picks) >= 10:
            break
        batch = scan_batch[offset:offset + 20]
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(fetch_quote, batch))
        for candidate, quote, debug, error in results:
            event, kickoff, home, away, event_id = candidate
            details_checked += 1
            if debug:
                print("SPALONE FT DEBUG: " + debug, flush=True)
            if error:
                print(f"SPALONE FT {home} - {away}: {error}", flush=True)
                continue
            if not quote:
                continue
            picks.append({
                "home": home, "away": away, "kickoff": kickoff,
                "line": quote["line"], "odds": quote["odds"],
                "league": event.get("competition_name") or "",
                "url": event.get("url") or "",
            })
            if len(picks) >= 10:
                break

    state["offsides_scan_cursor"] = next_cursor
    print(
        f"SPALONE FT: sprawdzono {details_checked}/{len(candidates)} meczów "
        f"w tej turze; kolejny fragment od pozycji {next_cursor}.",
        flush=True,
    )

    if not picks:
        print(
            f"SPALONE FT: sprawdzono {details_checked}/{len(candidates)} pozostałych meczów na dziś; "
            "brak potwierdzonych, otwartych kursów na sumę spalonych. Nie wysyłam fikcyjnych typów.",
            flush=True,
        )
        return

    lines = ["⚽ SPALONE — CAŁY MECZ (FT)", f"📅 MECZE NA {target_day.strftime('%d.%m.%Y')}", ""]
    for idx, pick in enumerate(picks, 1):
        lines.append(
            f"{idx}. **{pick['home']} – {pick['away']}**\n"
            f"📅 {pick['kickoff'].strftime('%d.%m.%Y')}  🕒 {pick['kickoff'].strftime('%H:%M')}\n"
            f"➡️ Over {pick['line']:g} spalonych | kurs {pick['odds']:.2f}"
        )
        if pick.get("url"):
            lines.append(f"🔗 {pick['url']}")
        lines.append("")

    telegram("\n".join(lines))
    # telegram() does not return a reliable success flag; persist the attempt
    # only when the call completed without raising, preventing duplicate posts.
    sent_days.append(day)
    state["offsides_daily_sent_count"] = len(picks)
    state["offsides_last_list"] = [
        {**p, "kickoff": p["kickoff"].isoformat()} for p in picks
    ]
    save_state(state)
    print(f"SPALONE FT: wysłano listę {len(picks)}/10 typów.", flush=True)



def repair_sent_btts_batch_league_caption(state):
    """Repair the combined Telegram BTTS list after verifying all competition names."""
    message_id = 672
    leagues = {
        ("asteras tripolis (k)", "paok saloniki (k)"): "Grecka Division A Kobiet",
        ("bangu rj u20", "madureira u20"): "Brazylijska Carioca U20 — Série A1",
        ("ac milan u23", "tritium"): "Włoska Serie D — grupa B",
        ("brescia (k)", "san marino ac (k)"): "Włoska Serie B Kobiet",
        ("union sportive cap d ail u19", "bastia u19"): "Francuska U19 National",
        ("getafe u19", "r. majadahonda u19"): "Hiszpańska División de Honor Juvenil — grupa 5",
        ("uniao de leiria u19", "casa pia u19"): "Portugalskie Campeonato Nacional U19",
        ("tenerife (k)", "madryt ccf (k)"): "Hiszpańska Liga F Moeve",
        ("rayo ci alcobendas u19", "leganes u19"): "Hiszpańska División de Honor Juvenil — grupa 5",
        ("fc porto (k)", "sporting lizbona (k)"): "Portugalska Liga BPI",
    }
    picks = [
        p for p in state.get("picks", [])
        if p.get("market") == BTTS_FT_MARKET
        and p.get("telegram_batch_message")
        and int(p.get("telegram_message_id") or 0) == message_id
    ]
    if len(picks) != 10:
        print(f"Naprawa listy BTTS 672: oczekiwano 10 pozycji, znaleziono {len(picks)}; pomijam.", flush=True)
        return
    for pick in picks:
        key = (str(pick.get("home") or "").strip().casefold(),
               str(pick.get("away") or "").strip().casefold())
        league = leagues.get(key)
        if not league:
            print(f"Naprawa listy BTTS 672: brak potwierdzonej ligi dla {key}; nie edytuję.", flush=True)
            return
        pick["league"] = league
        pick["competition"] = league
    picks.sort(key=lambda p: int(p.get("pick_number") or 0))
    message = format_btts_ft_pick_list(picks, picks[0].get("date") or now_local().date().isoformat())
    telegram_edit_btts_pick(message, message_id)
    for pick in picks:
        pick["league_caption_repaired_at"] = now_local().isoformat()
    state["btts_batch_league_repair_672_done"] = now_local().isoformat()
    save_state(state)
    print("POPRAWIONO LISTĘ BTTS NA TELEGRAMIE: wszystkie 10 lig; message_id=672", flush=True)



def repair_sent_btts_batch_league_caption_671(state):
    """Repair verified competition names in the first combined BTTS Telegram list."""
    message_id = 671
    leagues = {
        ("corinthians (k)", "rb bragantino (k)"): "Brazylijski Campeonato Paulista Feminino",
        ("charlton athletic (k)", "aston villa (k)"): "Angielska FA Women's Super League",
        ("everton (k)", "brighton (k)"): "Angielska Barclays Women's Super League",
        ("ipswich (k)", "southampton (k)"): "Angielski Subway Players Cup — kobiety",
        ("newcastle (k)", "nottingham (k)"): "Angielski Subway Players Cup — kobiety",
        ("cruzeiro (k)", "atletico mg (k)"): "Brazylijski Campeonato Mineiro Sicoob Feminino",
        ("valadares gaia (k)", "torreense (k)"): "Portugalska 1ª Divisão Feminina",
        ("guadalajara u21", "cruz azul u21"): "Meksykańska Liga MX U21 — Apertura",
        ("braga b (k)", "rio tinto (k)"): "Portugalskie Campeonato Nacional II Feminino",
        ("feirense u19", "braga u19"): "Portugalskie Campeonato Nacional Juniores A U19",
    }
    picks = [
        p for p in state.get("picks", [])
        if p.get("market") == BTTS_FT_MARKET
        and p.get("telegram_batch_message")
        and int(p.get("telegram_message_id") or 0) == message_id
    ]
    if len(picks) != 10:
        print(f"Naprawa listy BTTS 671: oczekiwano 10 pozycji, znaleziono {len(picks)}; pomijam.", flush=True)
        return
    for pick in picks:
        key = (str(pick.get("home") or "").strip().casefold(),
               str(pick.get("away") or "").strip().casefold())
        league = leagues.get(key)
        if not league:
            print(f"Naprawa listy BTTS 671: brak potwierdzonej ligi dla {key}; nie edytuję.", flush=True)
            return
        pick["league"] = league
        pick["competition"] = league
    picks.sort(key=lambda p: int(p.get("pick_number") or 0))
    message = format_btts_ft_pick_list(picks, picks[0].get("date") or now_local().date().isoformat())
    telegram_edit_btts_pick(message, message_id)
    for pick in picks:
        pick["league_caption_repaired_at"] = now_local().isoformat()
    state["btts_batch_league_repair_671_done"] = now_local().isoformat()
    save_state(state)
    print("POPRAWIONO LISTĘ BTTS NA TELEGRAMIE: wszystkie 10 lig; message_id=671", flush=True)


def retry_failed_btts_double(state):
    """Retry one complete failed BTTS double after rechecking kickoff and live Superbet prices."""
    today = now_local().date().isoformat()
    now = now_local()
    failed = [
        p for p in state.get("picks", [])
        if p.get("market") == BTTS_FT_MARKET
        and p.get("date") == today
        and p.get("delivery_status") == "failed"
        and not p.get("telegram_message_id")
    ]
    failed.sort(key=lambda p: p.get("kickoff_time") or "")
    verified = []
    for pick in failed:
        kickoff = kickoff_datetime({"kickoff_time": pick.get("kickoff_time")})
        if not kickoff or kickoff <= now:
            print(
                f"BTTS FT retry: pomijam rozpoczęty/przeterminowany mecz "
                f"{pick.get('home')} - {pick.get('away')}.",
                flush=True,
            )
            continue
        event_id = str(pick.get("id") or "").removeprefix("superbet:")
        if not event_id:
            continue
        try:
            detail = superbet_event_detail(event_id, probe_subscription=False)
            quote = extract_superbet_btts_full_time(detail)
            if not quote or not btts_prematch_odds_gate(quote):
                print(
                    f"BTTS FT retry: brak aktualnego rynku/kursu w zakresie dla "
                    f"{pick.get('home')} - {pick.get('away')}.",
                    flush=True,
                )
                continue
            pick["odds"] = float(quote["odds"])
            pick["odds_market"] = quote.get("market")
            pick["odds_updated_at"] = quote.get("updated_at")
            verified.append(pick)
        except Exception as exc:
            print(
                f"BTTS FT retry: kontrola kursu nieudana dla {pick.get('home')} - "
                f"{pick.get('away')}: {type(exc).__name__}: {exc}",
                flush=True,
            )
    if len(verified) < 2:
        print(f"BTTS FT retry: potwierdzono tylko {len(verified)}/2 mecze; nie wysyłam niepełnego dubla.", flush=True)
        return
    pair = verified[:2]
    try:
        message_id = send_btts_double_photo(pair, 1, 1)
    except Exception as exc:
        for pick in pair:
            pick["delivery_status"] = "failed"
            pick["delivery_error"] = f"{type(exc).__name__}: {exc}"
        save_state(state)
        print(f"BTTS FT retry: ponowna wysyłka nieudana: {type(exc).__name__}: {exc}", flush=True)
        return
    sent_at = now_local().isoformat()
    for pick in pair:
        pick["telegram_message_id"] = message_id
        pick["telegram_double_number"] = 1
        pick["telegram_format_version"] = 3
        pick["delivery_status"] = "sent"
        pick["sent_at"] = sent_at
        pick.pop("delivery_error", None)
    save_state(state)
    print(
        f"BTTS FT retry: WYSŁANO DUBEL 1/1: {pair[0].get('home')} - "
        f"{pair[0].get('away')} + {pair[1].get('home')} - {pair[1].get('away')}; "
        f"Telegram ID={message_id}.",
        flush=True,
    )


def run_btts_ft():
    """Run the independent pre-match BTTS FT scanner and settlement only."""
    print(f"=== TyperGOLE-OVERY PRE-MATCH BTTS FT START {now_local().isoformat()} ===", flush=True)
    dry_run = os.getenv("BTTS_DRY_RUN", "").strip().lower() in {"1", "true", "yes", "on"}
    if dry_run:
        print("BTTS DRY RUN: tryb bez Telegrama i bez zmian w historii typów.", flush=True)
        state = load_state()
        send_prematch_superbet_btts_picks(state)
        return
    print(
        f"Telegram secrets: token={'OK' if TELEGRAM_TOKEN else 'BRAK'}, "
        f"chat_id={'OK' if CHAT_ID else 'BRAK'}; publikacja aplikacji działa niezależnie.",
        flush=True,
    )
    state = load_state()
    # Do not automatically republish old BTTS batches. The former repair routine
    # sent a fresh Telegram message for the same picks on scheduled scans, including
    # fixtures whose kickoff had already passed. Keep existing Telegram posts intact.
    print("BTTS FT: automatyczne ponowne publikowanie starych list wyłączone.", flush=True)
    try:
        settle_picks(state, allowed_markets={BTTS_FT_MARKET})
    except Exception as exc:
        print(f"BTTS FT settlement error: {type(exc).__name__}: {exc}", flush=True)
    try:
        retry_pending_settlement_notifications(state)
    except Exception as exc:
        print(f"BTTS FT pending settlement notification error: {type(exc).__name__}: {exc}", flush=True)
    try:
        retry_failed_btts_double(state)
    except Exception as exc:
        print(f"BTTS FT retry error: {type(exc).__name__}: {exc}", flush=True)
    try:
        send_prematch_superbet_btts_picks(state)
    except Exception as exc:
        print(f"BTTS FT scanner error: {type(exc).__name__}: {exc}", flush=True)
    try:
        send_monthly_reports(state)
    except Exception as exc:
        print(f"BTTS FT monthly report error: {type(exc).__name__}: {exc}", flush=True)
    save_state(state)
    print("=== TyperGOLE-OVERY PRE-MATCH BTTS FT END ===", flush=True)


def main():
    """Run only the Over Live scanner; BTTS FT has its own scheduled workflow."""
    print(f"=== TyperGOLE-OVERY OVER LIVE START {now_local().isoformat()} ===", flush=True)
    print(
        f"Telegram secrets: token={'OK' if TELEGRAM_TOKEN else 'BRAK'}, "
        f"chat_id={'OK' if CHAT_ID else 'BRAK'}",
        flush=True,
    )
    try:
        from over_live import run as run_over_live
        run_over_live()
    except Exception as exc:
        print(f"OVER LIVE scanner error: {type(exc).__name__}: {exc}", flush=True)
        raise
    print("=== TyperGOLE-OVERY OVER LIVE END ===", flush=True)


if __name__ == "__main__":
    main()
# Manual live scan trigger: 2026-11-06
# Manual Telegram caption repair trigger: 2026-11-12-2
# Exact BTTS numbering repair: 3-6
# Pin manual pick_number_override values for Telegram sequence repair
# Duplicate guard reset: fresh picks only; historical settlement records retained.
# Daily counter reset: sent historical picks flagged false do not consume today's cap.
# Trigger a fresh scan after resetting BTTS caps for both scan dates.

# Trigger live workflow to process queued manual BTTS settlement (3-1).

# Trigger manually researched Dijon-Orleans BTTS Telegram post (2026-11-13).
# Separate standalone BTTS day header fix: 2026-11-13

# Trigger queued Telegram resend: Leganes-Burgos BTTS FT 2026-11-13.
# Trigger manual Telegram resend for Dijon-Orleans BTTS FT pick 2026-11-13.
# Trigger manual Telegram numbering correction: Leganes 1, Dijon-Orleans 2 (2026-11-13).

# Manual Telegram close-day trigger: 2026-11-13
# Manual live BTTS FT scan trigger: 2026-11-20

# BTTS history reset: start fresh from the cleared persistent state.

# BTTS FT: ręczne uruchomienie skanu po resecie historii 2026-11-25.

# MANUAL_BTTS_DOUBLE_REPUBLISH_TRIGGER_2026_11_27

# Manual BTTS double republish request 2026-11-27 (four pairs).
