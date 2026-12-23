"""MusicBrainz에서 무작위로 추첨하고 Spotify에서 일치하는 곡을 찾아 매일 재생목록을 교체합니다."""
from __future__ import annotations

import os
import random
import re
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache

import requests

KST = timezone(timedelta(hours=9), "KST")
SPOTIFY = "https://api.spotify.com/v1"
TOKEN_URL = "https://accounts.spotify.com/api/token"
MB = "https://musicbrainz.org/ws/2"
SPOTIFY_PAGE = 10
MB_PAGE = 25
MB_RESULT_LIMIT = 500
MB_MAX_OFFSET = MB_RESULT_LIMIT - MB_PAGE  # MusicBrainz 검색 API 하드 제한: offset + limit <= 500
MB_MIN_INTERVAL = 2.0
RETRIES = 5
TIMEOUT = (10, 30)

# 대륙·언어권별 고른 분포를 위한 ISO 3166-1 alpha-2 국가 코드 + 전 세계(XW) / 유럽(XE)
COUNTRIES = (
    "XW", "XE",
    "US", "GB", "CA", "AU", "NZ", "IE",
    "DE", "FR", "IT", "ES", "NL", "BE", "SE", "NO", "DK", "FI", "IS",
    "PL", "CZ", "AT", "CH", "PT", "GR", "HU", "RO", "UA", "RU", "TR",
    "JP", "KR", "TW", "HK", "CN", "IN", "TH", "ID", "PH", "VN", "MY", "SG",
    "BR", "MX", "AR", "CL", "CO", "PE", "CU", "JM",
    "ZA", "NG", "EG", "MA", "KE", "GH", "ET", "SN",
    "IL", "LB", "IR",
)

# MusicBrainz Solr 검색 서버(503) 과부하 시 폴백용 다국어 무작위 검색 문자군
TOKENS = (
    "abcdefghijklmnopqrstuvwxyz",
    "0123456789",
    "가나다라마바사아자차카타파하너우리사랑별꿈달빛바다여름겨울밤노래향기길눈비꽃",
    "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん",
    "春夏秋冬月日星空人山川風花雨夜夢心愛海光水天大音歌時小我你他她的在来去世界生中人生情恋家道",
    "áàâãäåæçčďéèêëěíìîïłñńóòôöõøřšşúùûüýžğățőű",
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґ",
    "ابتثجحخدذرزسشصضطظعغفقكلمنهويأإةى",
)

UUID_RE = re.compile(r"[a-fA-F0-9-]{36}")
ISRC_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}")
AI_TAG = re.compile(
    r"(?<![a-z0-9])(?:a[.\s]*i|gen\s*ai|aigc|suno|udio|boomy|aiva|soundraw|"
    r"generative\s*ai|artificial\s+intelligence)(?![a-z0-9])|"
    r"\bai(?:generated|music|vocals|cover|voice|artist|song)s?\b|인공지능|人工知能|人工智能"
)


class Failure(RuntimeError):
    """사용자에게 보여도 되는 오류. 인증 요청이나 응답 전체는 출력하지 않습니다."""


class TransientMBFailure(Failure):
    """MusicBrainz 일시 과부하(503 등) 또는 일시 네트워크 지연. 전체 실행을 중단하지 않고 배치 전환에 사용."""


def now_kst():
    return datetime.now(KST)


def required(key):
    value = os.getenv(key, "").strip()
    if not value:
        raise Failure(f"{key} 값을 설정하세요.")
    return value


def number(key, default, minimum, maximum=None):
    try:
        value = int(os.getenv(key, "").strip() or default)
    except ValueError:
        raise Failure(f"{key} 값은 정수여야 합니다.") from None
    if value < minimum or (maximum is not None and value > maximum):
        raise Failure(f"{key} 값의 범위를 확인하세요.")
    return value


@dataclass(frozen=True)
class Settings:
    playlist: str
    count: int
    year_min: int
    year_max: int
    duration: int
    popularity: int
    followers: int
    batches: int
    dry_run: bool

    @classmethod
    def load(cls):
        playlist = required("SPOTIFY_PLAYLIST_ID")
        if not re.fullmatch(r"[A-Za-z0-9]{22}", playlist):
            raise Failure("SPOTIFY_PLAYLIST_ID는 링크 중 22자리 ID만 입력하세요.")
        count = number("TARGET_TRACK_COUNT", 30, 1, 10000)
        current = now_kst().year
        first = number("YEAR_MIN", 1920, 1, current)
        last = number("YEAR_MAX", current, first, current)
        dry = os.getenv("DRY_RUN", "true").strip().lower()
        if dry not in {"true", "false"}:
            raise Failure("DRY_RUN에는 true 또는 false를 지정하세요.")
        return cls(
            playlist,
            count,
            first,
            last,
            number("MIN_DURATION_MS", 45000, 0),
            number("MIN_POPULARITY", 0, 0, 100),
            number("MIN_FOLLOWERS", 0, 0),
            number("MAX_BATCHES", max(100, count * 12), count),
            dry == "true",
        )


def retry_delay(response, attempt):
    header = response.headers.get("Retry-After", "").strip()
    if header.isdigit():
        return max(1, int(header))
    if header:
        try:
            return max(1.0, parsedate_to_datetime(header).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            pass
    return min(45, 2 ** (attempt + 1))


def request(session, method, url, *, before=None, retries=RETRIES, **kwargs):
    """429/5xx는 명시적 거절이므로 재시도. 불확실한 쓰기 요청은 중복 실행하지 않음."""
    is_mb = url.startswith(MB)
    service = "MusicBrainz" if is_mb else "Spotify"
    for attempt in range(retries + 1):
        if before:
            before()
        status = None
        try:
            response = session.request(method, url, timeout=TIMEOUT, allow_redirects=False, **kwargs)
        except requests.RequestException:
            if method != "GET" or attempt == retries:
                err_cls = TransientMBFailure if (is_mb and method == "GET") else Failure
                raise err_cls(f"{service} {method} 통신 실패. 네트워크와 처리 결과를 확인하세요.") from None
            wait = min(45, 2 ** (attempt + 1))
        else:
            status = response.status_code
            if status != 429 and not (method == "GET" and status in (500, 502, 503, 504)):
                return response
            if attempt == retries:
                err_cls = TransientMBFailure if (is_mb and method == "GET") else Failure
                raise err_cls(f"{service} HTTP {status}. 재시도 한도를 초과했습니다.")
            wait = retry_delay(response, attempt)
        if before:
            wait = max(MB_MIN_INTERVAL * (attempt + 1), wait)
        if attempt >= 1 or not is_mb:
            code = f"HTTP {status}" if status else "통신"
            print(f"{service} {code} 일시적 오류. {wait:.2f}초 뒤 재시도 {attempt+1}/{retries}", flush=True)
        time.sleep(wait)
    raise Failure("재시도 한도 초과")


def json_object(response, label):
    if not 200 <= response.status_code < 300:
        raise Failure(f"{label} HTTP {response.status_code}. 권한, 앱 상태, 입력값을 확인하세요.")
    try:
        data = response.json()
    except ValueError:
        raise Failure(f"{label} JSON을 읽을 수 없습니다.") from None
    if not isinstance(data, dict):
        raise Failure(f"{label} 응답 형식이 잘못됐습니다.")
    return data


def token_request(session, client_id, secret, fields):
    r = request(session, "POST", TOKEN_URL, auth=(client_id, secret), data=fields)
    if r.status_code in (400, 401):
        raise Failure("Spotify 인증 실패. 앱 ID, Secret, Redirect URI를 확인하고 필요하면 재인증하세요.")
    data = json_object(r, "Spotify 인증")
    if not data.get("access_token"):
        raise Failure("Spotify가 액세스 토큰을 반환하지 않았습니다.")
    return data


def normalize_isrc(value):
    code = re.sub(r"[\s-]", "", str(value or "")).upper()
    return code if ISRC_RE.fullmatch(code) else ""


def extract_isrcs(rec):
    raw = rec.get("isrcs") or []
    codes = []
    for item in raw:
        val = item.get("id") if isinstance(item, dict) else item
        code = normalize_isrc(val)
        if code and code not in codes:
            codes.append(code)
    return codes


def has_official_release(rec):
    return any(
        str(rel.get("status") or "").casefold() == "official"
        for rel in rec.get("releases") or []
        if isinstance(rel, dict)
    )


def too_low(value, minimum):
    return isinstance(value, (int, float)) and value < minimum


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def clean_key(text):
    return re.sub(r"[^\w\s]", "", normalized(text or "")).strip()


def strip_edition(text):
    s = re.sub(r"\s*[\(\[].*?[\)\]]\s*$", "", text or "")
    s = re.sub(
        r"\s*-\s*(?:remaster(?:ed)?|mono|stereo|single|album|version|edit|mix|live|\d{4}\b).*$",
        "",
        s,
        flags=re.I,
    )
    return clean_key(s)


def titles_match(a, b):
    ka, kb = clean_key(a), clean_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    sa, sb = strip_edition(a), strip_edition(b)
    return bool(sa and sb and sa == sb)


def artists_match(mb_artist, sp_artists):
    target = clean_key(mb_artist)
    if not target:
        return False
    for art in sp_artists or []:
        if not isinstance(art, dict):
            continue
        cand = clean_key(art.get("name"))
        if cand and cand == target:
            return True
    return False


def extract_artist_name(rec):
    for item in rec.get("artist-credit") or []:
        if isinstance(item, dict):
            name = (item.get("name") or (item.get("artist") or {}).get("name") or "").strip()
            if name and normalized(name) not in {"various artists", "[unknown]", "[anonymous]"}:
                return name
    return ""


def safe_query_term(text):
    cleaned = re.sub(r'["\\:]', " ", text or "")
    return " ".join(cleaned.split())[:80]


class Spotify:
    def __init__(self, session):
        self.session = session
        self.client_id = required("SPOTIFY_CLIENT_ID")
        self.secret = required("SPOTIFY_CLIENT_SECRET")
        self.refresh_token = required("SPOTIFY_REFRESH_TOKEN")
        self.until = 0
        self.rotated = False

    def refresh(self):
        data = token_request(self.session, self.client_id, self.secret, {
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token,
        })
        self.access = data["access_token"]
        self.until = time.monotonic() + int(data.get("expires_in", 3600)) - 60
        new = data.get("refresh_token")
        if new and new != self.refresh_token:
            self.refresh_token = new
            self.rotated = True
            print("::warning::Spotify가 refresh token을 교체했습니다. 다음 실행 전에 PC에서 재인증 후 SPOTIFY_REFRESH_TOKEN을 갱신하세요.")

    def api(self, method, path, *, params=None, body=None, missing=False):
        for attempt in range(2):
            if attempt or time.monotonic() >= self.until:
                self.refresh()
            r = request(
                self.session,
                method,
                SPOTIFY + path,
                headers={"Authorization": "Bearer " + self.access},
                params=params,
                json=body,
            )
            if r.status_code != 401 or attempt:
                break
        if missing and r.status_code == 404:
            return None
        if r.status_code == 401:
            raise Failure("Spotify 인증이 만료됐습니다. PC에서 토큰을 다시 발급하세요.")
        if r.status_code == 403:
            raise Failure("Spotify HTTP 403. Premium, 앱 접근 권한, 소유자와 승인 범위를 확인하세요.")
        if 200 <= r.status_code < 300 and not r.content:
            return {}
        return json_object(r, "Spotify " + method + " " + path.split("/")[1])

    def search(self, query, offset=0):
        data = self.api("GET", "/search", params={
            "q": query,
            "type": "track",
            "limit": SPOTIFY_PAGE,
            "offset": offset,
        }).get("tracks")
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise Failure("Spotify 검색 응답에 tracks.items가 없습니다.")
        return data

    @lru_cache(maxsize=4096)
    def followers(self, artist_id):
        artist = self.api("GET", "/artists/" + artist_id, missing=True) or {}
        return (artist.get("followers") or {}).get("total")

    def _valid_track(self, track, cfg):
        if not isinstance(track, dict) or track.get("is_local") or track.get("is_playable") is False:
            return None
        tid = track.get("id")
        artists = track.get("artists") or []
        if not tid or not artists or not isinstance(artists[0], dict):
            return None
        artist = artists[0]
        aid = artist.get("id")
        if not aid or not artist.get("name"):
            return None
        if (track.get("duration_ms") or 0) < cfg.duration:
            return None
        if too_low(track.get("popularity"), cfg.popularity):
            return None
        return tid, aid

    def find_by_isrc(self, isrc, cfg, rng):
        """ISRC로 Spotify 트랙을 1:1 정확 일치 조회."""
        items = list(self.search(f"isrc:{isrc}", 0)["items"])
        rng.shuffle(items)
        for track in items:
            valid = self._valid_track(track, cfg)
            if not valid:
                continue
            tid, aid = valid
            found = normalize_isrc((track.get("external_ids") or {}).get("isrc"))
            if not found:
                detail = self.api("GET", "/tracks/" + tid, missing=True) or {}
                if too_low(detail.get("popularity"), cfg.popularity):
                    continue
                found = normalize_isrc((detail.get("external_ids") or {}).get("isrc"))
            if found != isrc:
                continue
            if cfg.followers and too_low(self.followers(aid), cfg.followers):
                continue
            return track
        return None

    def find_by_metadata(self, title, artist_name, mb_length, cfg, rng):
        """ISRC가 없는 MusicBrainz 곡을 정확한 곡명·아티스트·재생시간 일치로 Spotify에서 조회."""
        q_title = safe_query_term(title)
        q_artist = safe_query_term(artist_name)
        if not q_title or not q_artist:
            return None
        try:
            items = list(self.search(f'track:"{q_title}" artist:"{q_artist}"', 0)["items"])
        except Failure:
            return None
        rng.shuffle(items)
        for track in items:
            valid = self._valid_track(track, cfg)
            if not valid:
                continue
            _, aid = valid
            if not titles_match(title, track.get("name")):
                continue
            if not artists_match(artist_name, track.get("artists")):
                continue
            if isinstance(mb_length, (int, float)) and mb_length > 0:
                dur = track.get("duration_ms") or 0
                if abs(dur - mb_length) > max(15000, mb_length * 0.15):
                    continue
            if cfg.followers and too_low(self.followers(aid), cfg.followers):
                continue
            return track
        return None


def has_ai_tag(value):
    if isinstance(value, list):
        return any(has_ai_tag(item) for item in value)
    if not isinstance(value, dict):
        return False
    for key in ("tags", "genres", "user-tags"):
        for tag in value.get(key) or []:
            name = tag.get("name") if isinstance(tag, dict) else tag
            text = unicodedata.normalize("NFKC", str(name or "")).casefold().replace("_", " ")
            if AI_TAG.search(text):
                return True
    return any(has_ai_tag(v) for v in value.values() if isinstance(v, (list, dict)))


class MusicBrainz:
    def __init__(self, session, agent):
        if not agent.isascii() or not agent.isprintable() or not re.search(r"\S+/\S+\s+\(.+\)", agent):
            raise Failure("MB_USER_AGENT에는 영문 앱명/버전 (본인 이메일 또는 연락 URL)을 입력하세요.")
        self.session = session
        self.agent = agent
        self.last_end = None

    def throttle(self):
        if self.last_end is not None:
            remaining = self.last_end + MB_MIN_INTERVAL - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)

    def search_recordings(self, query, *, limit=MB_PAGE, offset=0):
        # MusicBrainz 검색 서버 하드 한도(offset + limit <= 500) 보장
        safe_limit = min(limit, MB_RESULT_LIMIT)
        safe_offset = max(0, min(offset, MB_RESULT_LIMIT - safe_limit))
        r = request(
            self.session,
            "GET",
            MB + "/recording",
            before=self.throttle,
            retries=3,
            params={"query": query, "fmt": "json", "limit": safe_limit, "offset": safe_offset},
            headers={"User-Agent": self.agent, "Accept": "application/json"},
        )
        self.last_end = time.monotonic()
        if r.status_code == 400:
            print(f"MusicBrainz 검색 HTTP 400 · query={query} · offset={safe_offset}", flush=True)
            return {"count": 0, "recordings": []}
        return json_object(r, "MusicBrainz 검색")

    @lru_cache(maxsize=4096)
    def lookup_recording(self, rid):
        r = request(
            self.session,
            "GET",
            MB + "/recording/" + rid,
            before=self.throttle,
            params={"fmt": "json", "inc": "isrcs artist-credits releases tags"},
            headers={"User-Agent": self.agent, "Accept": "application/json"},
        )
        self.last_end = time.monotonic()
        if r.status_code in (400, 404):
            return None
        return json_object(r, "MusicBrainz 상세")

    @lru_cache(maxsize=4096)
    def lookup_isrc(self, isrc):
        """PostgreSQL 직접 인덱스 조회(/ws/2/isrc)로 정식 발매 및 AI 태그 없는 녹음 ID 집합 반환."""
        r = request(
            self.session,
            "GET",
            MB + "/isrc/" + isrc,
            before=self.throttle,
            params={"fmt": "json", "inc": "artist-credits releases tags"},
            headers={"User-Agent": self.agent, "Accept": "application/json"},
        )
        self.last_end = time.monotonic()
        if r.status_code in (400, 404):
            return frozenset()
        data = json_object(r, "MusicBrainz ISRC")
        if normalize_isrc(data.get("isrc")) != isrc or has_ai_tag(data):
            return frozenset()
        eligible = set()
        for rec in data.get("recordings") or []:
            if not isinstance(rec, dict) or rec.get("video"):
                continue
            rid = rec.get("id", "")
            if not UUID_RE.fullmatch(rid):
                continue
            if has_ai_tag(rec):
                return frozenset()
            if not rec.get("releases") or "tags" not in rec:
                detail = self.lookup_recording(rid)
                if not detail or detail.get("id") != rid:
                    continue
                if has_ai_tag(detail):
                    return frozenset()
                rec = detail
            if has_official_release(rec):
                eligible.add(rid)
        return frozenset(eligible)


def pick_mb_batch(mb, cfg, rng):
    """MusicBrainz에서 무작위 연도·국가 조건으로 녹음 후보 1배치 추첨 (offset + limit <= 500 준수)."""
    year = rng.randint(cfg.year_min, cfg.year_max)
    if year >= 1970 and rng.random() < 0.75:
        country = rng.choice(COUNTRIES)
        query = f"firstreleasedate:{year} AND country:{country} AND status:official"
    else:
        query = f"firstreleasedate:{year} AND status:official"

    first = mb.search_recordings(query, limit=MB_PAGE, offset=0)
    count = first.get("count") or 0
    if count <= 0:
        return []

    if count <= MB_PAGE:
        recs = list(first.get("recordings") or [])
    else:
        max_offset = min(count - MB_PAGE, MB_MAX_OFFSET)
        offset = rng.randint(0, max(0, max_offset))
        if offset == 0:
            recs = list(first.get("recordings") or [])
        else:
            page = mb.search_recordings(query, limit=MB_PAGE, offset=offset)
            recs = list(page.get("recordings") or [])

    rng.shuffle(recs)
    return recs


def pick_spotify_fallback_track(sp, mb, cfg, rng, seen, rejected):
    """MusicBrainz Solr 검색 서버(503) 과부하 시 Spotify 다국어 무작위 검색 + MusicBrainz ISRC 직접 검증."""
    token = rng.choice(rng.choice(TOKENS))
    year = rng.randint(cfg.year_min, cfg.year_max)
    query = f"{token} year:{year}"
    first = sp.search(query, 0)
    total = first.get("total")
    if type(total) is not int or total <= 0:
        rejected["Spotify 검색결과 없음"] += 1
        return None
    offset = rng.randint(0, max(0, min(total - SPOTIFY_PAGE, 990)))
    tracks = list(first["items"]) if offset == 0 else list(sp.search(query, offset)["items"])
    rng.shuffle(tracks)

    isrc_checks = 0
    for track in tracks:
        valid = sp._valid_track(track, cfg)
        if not valid:
            continue
        tid, aid = valid
        artist = track["artists"][0]
        base_keys = {("track", tid), ("artist", aid), ("artist-name", normalized(artist["name"]))}
        linked = (track.get("linked_from") or {}).get("id")
        if linked:
            base_keys.add(("track", linked))
        if seen & base_keys:
            continue

        code = normalize_isrc((track.get("external_ids") or {}).get("isrc"))
        if not code:
            detail = sp.api("GET", "/tracks/" + tid, missing=True) or {}
            if too_low(detail.get("popularity"), cfg.popularity):
                continue
            code = normalize_isrc((detail.get("external_ids") or {}).get("isrc"))
        if not code:
            rejected["ISRC 없음"] += 1
            continue
        if ("isrc", code) in seen:
            continue
        if cfg.followers and too_low(sp.followers(aid), cfg.followers):
            continue

        if isrc_checks >= 4:
            break
        isrc_checks += 1
        mbids = mb.lookup_isrc(code)
        if not mbids:
            rejected["발매 미확인 또는 AI 태그"] += 1
            continue
        all_keys = base_keys | {("isrc", code)} | {("mbid", rid) for rid in mbids}
        if seen & all_keys:
            continue
        seen.update(all_keys)
        return "spotify:track:" + tid
    return None


def track_keys(rid, track, isrc=""):
    tid = track["id"]
    artist = track["artists"][0]
    aid = artist["id"]
    keys = {
        ("mbid", rid),
        ("track", tid),
        ("artist", aid),
        ("artist-name", normalized(artist["name"])),
    }
    code = isrc or normalize_isrc((track.get("external_ids") or {}).get("isrc"))
    if code:
        keys.add(("isrc", code))
    linked = (track.get("linked_from") or {}).get("id")
    if linked:
        keys.add(("track", linked))
    return keys


def candidates(sp, mb, cfg, rng):
    result, seen = [], set()
    rejected = Counter()
    mb_search_cooldown = 0

    for batch in range(1, cfg.batches + 1):
        # MusicBrainz Solr 검색이 연속 503 과부하 상태일 때는 일정 배치 동안 ISRC 직접 조회 폴백 사용
        if mb_search_cooldown > 0:
            mb_search_cooldown -= 1
            try:
                uri = pick_spotify_fallback_track(sp, mb, cfg, rng, seen, rejected)
            except TransientMBFailure:
                rejected["MB 서버 혼잡"] += 1
                time.sleep(5.0)
                continue
            if uri:
                result.append(uri)
                print(f"검색 {batch}회 (ISRC 직접검증 폴백) · 선곡 {len(result)}/{cfg.count}곡", flush=True)
                if len(result) == cfg.count:
                    rng.shuffle(result)
                    return result
            elif batch % 5 == 0:
                print(f"진행 중 · 배치 {batch}회 · 선곡 {len(result)}/{cfg.count}곡 · 제외 {dict(rejected)}", flush=True)
            continue

        try:
            recs = pick_mb_batch(mb, cfg, rng)
        except TransientMBFailure as err:
            rejected["MB 검색 과부하"] += 1
            mb_search_cooldown = 6
            print(f"MusicBrainz 검색 과부하 감지({err}) · 다음 6배치 동안 ISRC 직접 검증 모드로 전환합니다.", flush=True)
            continue

        if not recs:
            rejected["MB 결과 없음"] += 1
            if batch % 5 == 0:
                print(f"진행 중 · 배치 {batch}회 · 선곡 {len(result)}/{cfg.count}곡 · 제외 {dict(rejected)}", flush=True)
            continue

        matched = False
        meta_checks = 0
        for rec in recs:
            if not isinstance(rec, dict) or rec.get("video"):
                continue
            rid = rec.get("id", "")
            if not UUID_RE.fullmatch(rid) or ("mbid", rid) in seen:
                continue
            if has_ai_tag(rec):
                rejected["AI 태그"] += 1
                continue
            if rec.get("releases") and not has_official_release(rec):
                rejected["비공식 발매"] += 1
                continue
            length = rec.get("length")
            if isinstance(length, (int, float)) and length < cfg.duration:
                continue

            track = None
            matched_isrc = ""
            isrcs = extract_isrcs(rec)
            if isrcs:
                rng.shuffle(isrcs)
                for code in isrcs:
                    if ("isrc", code) in seen:
                        continue
                    found = sp.find_by_isrc(code, cfg, rng)
                    if found:
                        track = found
                        matched_isrc = code
                        break
                    rejected["Spotify 미수록"] += 1
            else:
                if meta_checks >= 12:
                    continue
                title = (rec.get("title") or "").strip()
                artist_name = extract_artist_name(rec)
                if not title or not artist_name:
                    continue
                meta_checks += 1
                track = sp.find_by_metadata(title, artist_name, length, cfg, rng)
                if not track:
                    rejected["Spotify 미수록"] += 1

            if not track:
                continue

            keys = track_keys(rid, track, matched_isrc)
            if seen & keys:
                continue

            # Spotify 매칭에 성공한 최종 후보만 MusicBrainz 상세 조회로 Official·AI 태그 재확인
            try:
                detail = mb.lookup_recording(rid)
            except TransientMBFailure:
                rejected["MB 상세 과부하"] += 1
                break
            if not detail or has_ai_tag(detail) or not has_official_release(detail):
                rejected["발매 미확인 또는 AI 태그"] += 1
                continue

            seen.update(keys)
            result.append("spotify:track:" + track["id"])
            print(f"검색 {batch}회 · 선곡 {len(result)}/{cfg.count}곡", flush=True)
            matched = True
            break

        if len(result) == cfg.count:
            rng.shuffle(result)
            return result

        if not matched and batch % 5 == 0:
            print(f"진행 중 · 배치 {batch}회 · 선곡 {len(result)}/{cfg.count}곡 · 제외 {dict(rejected)}", flush=True)

    raise Failure(
        f"{cfg.batches}회 검색 후 {len(result)}/{cfg.count}곡. 목록을 변경하지 않았습니다. "
        f"MAX_BATCHES 또는 연도 범위를 늘려 보세요. 제외 집계 {dict(rejected)}"
    )


def read_items(sp, path):
    uris = []
    while True:
        page = sp.api("GET", path + "/items", params={"limit": 50, "offset": len(uris)})
        items = page.get("items")
        total = page.get("total")
        if not isinstance(items, list) or type(total) is not int:
            raise Failure("기존 재생목록을 정확히 읽을 수 없습니다.")
        for row in items:
            item = (row.get("item") or row.get("track")) if isinstance(row, dict) else None
            uri = item.get("uri") if isinstance(item, dict) else None
            if not uri or not uri.startswith("spotify:track:") or item.get("is_local"):
                raise Failure("복구할 수 없는 로컬 곡, 삭제된 곡 또는 에피소드가 있습니다. 전용 목록을 사용하세요.")
            uris.append(uri)
        if len(uris) == total:
            return uris
        if not items or len(uris) > total:
            raise Failure("플레이리스트 페이지와 총 곡 수가 일치하지 않습니다.")


def write_items(sp, path, uris):
    sp.api("PUT", path + "/items", body={"uris": uris[:100]})
    for start in range(100, len(uris), 100):
        sp.api("POST", path + "/items", body={"uris": uris[start:start + 100]})


def _wait_until(predicate, delays=(1.5, 2.5, 4.0, 6.0)):
    for delay in delays:
        time.sleep(delay)
        if predicate():
            return True
    return False


def publish(sp, path, old_info, new_uris):
    if not new_uris or len(set(new_uris)) != len(new_uris):
        raise Failure("비어 있거나 중복된 선곡입니다. 기존 목록을 유지합니다.")
    old = read_items(sp, path)
    previous = old_info.get("description") or ""
    latest = sp.api("GET", path)
    if not old_info.get("snapshot_id") or latest.get("snapshot_id") != old_info["snapshot_id"] or (
            latest.get("description") or "") != previous:
        raise Failure("선곡 도중 목록이 수정됐습니다. 충돌을 피하기 위해 중단합니다.")
    description = (
        f"완전 랜덤 플레이리스트 · 최근 갱신 {now_kst():%Y-%m-%d} (KST) · "
        f"{len(new_uris)}곡 · MusicBrainz 우선 추첨 및 AI 태그 필터 적용"
    )
    try:
        write_items(sp, path, new_uris)
        if not _wait_until(lambda: read_items(sp, path) == new_uris):
            raise Failure("교체 후 곡 목록 검증 실패")
        sp.api("PUT", path, body={"description": description})
        if not _wait_until(lambda: sp.api("GET", path).get("description") == description):
            raise Failure("설명 변경 검증 실패")
    except Failure as error:
        try:
            current = read_items(sp, path)
            active_description = sp.api("GET", path).get("description") or ""
            if active_description not in (previous, description):
                raise Failure("다른 설명 변경을 발견했습니다.")
            if current != old:
                if not current or current != new_uris[:len(current)]:
                    raise Failure("예상 밖의 목록 변경을 발견했습니다.")
                write_items(sp, path, old)
            if active_description != previous:
                sp.api("PUT", path, body={"description": previous})
            time.sleep(1.5)
            if read_items(sp, path) != old or (sp.api("GET", path).get("description") or "") != previous:
                raise Failure("복구 결과가 일치하지 않습니다.")
        except Failure as recovery:
            raise Failure(f"{error} / 자동 복구 미확인. Spotify에서 확인하세요. {recovery}") from None
        raise Failure(f"{error} / 기존 곡과 설명을 유지하거나 복구했습니다.") from None
    print(description)


def run(sp, mb, cfg, rng):
    path = "/playlists/" + cfg.playlist
    me = sp.api("GET", "/me")
    info = sp.api("GET", path)
    if not me.get("id") or me["id"] != (info.get("owner") or {}).get("id"):
        raise Failure("로그인한 사용자가 만든 플레이리스트인지 확인하세요.")
    if not info.get("snapshot_id"):
        raise Failure("목록의 snapshot_id를 확인할 수 없습니다.")
    new_uris = candidates(sp, mb, cfg, rng)
    if cfg.dry_run:
        read_items(sp, path)
        print(f"DRY_RUN 완료. {len(new_uris)}곡을 선곡하고 목록 읽기를 확인했습니다. 쓰기 요청은 보내지 않았습니다.")
        return
    publish(sp, path, info, new_uris)


def main():
    cfg = Settings.load()
    with requests.Session() as session:
        sp = Spotify(session)
        mb = MusicBrainz(session, required("MB_USER_AGENT"))
        run(sp, mb, cfg, random.SystemRandom())
        if sp.rotated:
            print("::warning::다음 실행 전에 SPOTIFY_REFRESH_TOKEN을 다시 등록하세요.")


if __name__ == "__main__":
    try:
        main()
    except Failure as e:
        sys.exit(f"실행 중단 · {e}")
