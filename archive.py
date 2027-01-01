"""매일 추첨된 순수 MusicBrainz 플레이리스트 기록을 docs/data/archive.json에 누적 저장합니다."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9), "KST")
MAX_ARCHIVE_DAYS = 3650
ISO_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
YEAR_RE = re.compile(r"(1[89]\d{2}|20\d{2})")


def extract_year(detail=None, track=None) -> int | None:
    candidates = []
    if isinstance(detail, dict):
        candidates.append(detail.get("first-release-date"))
        for rel in detail.get("releases") or []:
            if isinstance(rel, dict) and str(rel.get("status") or "").casefold() == "official":
                candidates.append(rel.get("date"))
        for rel in detail.get("releases") or []:
            if isinstance(rel, dict):
                candidates.append(rel.get("date"))
    if isinstance(track, dict):
        album = track.get("album") or {}
        if isinstance(album, dict):
            candidates.append(album.get("release_date"))
    for raw in candidates:
        if not raw:
            continue
        m = YEAR_RE.search(str(raw))
        if m:
            return int(m.group(1))
    return None


def extract_country(detail=None, isrc: str = "", fallback_country: str = "") -> str:
    if isinstance(detail, dict):
        for rel in detail.get("releases") or []:
            if isinstance(rel, dict) and str(rel.get("status") or "").casefold() == "official":
                code = str(rel.get("country") or "").strip().upper()
                if ISO_COUNTRY_RE.fullmatch(code) and code not in {"XW", "XE"}:
                    return code
        for rel in detail.get("releases") or []:
            if isinstance(rel, dict):
                code = str(rel.get("country") or "").strip().upper()
                if ISO_COUNTRY_RE.fullmatch(code):
                    return code
    if isrc and len(isrc) >= 2:
        prefix = isrc[:2].upper()
        if ISO_COUNTRY_RE.fullmatch(prefix) and prefix not in {"QM", "QT", "QZ", "ZZ"}:
            return prefix
        if prefix in {"QM", "QT", "QZ"}:
            return "US"
    fb = str(fallback_country or "").strip().upper()
    if ISO_COUNTRY_RE.fullmatch(fb):
        return fb
    return "XW"


def extract_tags(detail=None, limit: int = 5) -> list[str]:
    if not isinstance(detail, dict):
        return []
    scored = []
    for key in ("genres", "tags"):
        for item in detail.get(key) or []:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip().lower()
                count = int(item.get("count") or 0)
            else:
                name = str(item or "").strip().lower()
                count = 0
            if name and len(name) <= 32:
                scored.append((count, name))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    result = []
    for _, name in scored:
        if name not in result:
            result.append(name)
        if len(result) >= limit:
            break
    return result


def pick_cover(track: dict) -> str:
    album = track.get("album") or {}
    images = album.get("images") if isinstance(album, dict) else None
    if not isinstance(images, list) or not images:
        return ""
    valid = [img for img in images if isinstance(img, dict) and img.get("url")]
    if not valid:
        return ""
    # 300px 이상 중 가장 가벼운 커버(보통 300x300) 우선, 없으면 첫 번째 이미지
    medium = [img for img in valid if (img.get("width") or 0) >= 250]
    if medium:
        medium.sort(key=lambda img: img.get("width") or 9999)
        return str(medium[0]["url"])
    return str(valid[0]["url"])


def build_track_record(
    track: dict,
    *,
    detail: dict | None = None,
    mbid: str = "",
    isrc: str = "",
    fallback_country: str = "",
) -> dict:
    tid = str(track.get("id") or "")
    uri = str(track.get("uri") or (f"spotify:track:{tid}" if tid else ""))
    ext_url = (track.get("external_urls") or {}).get("spotify") if isinstance(track.get("external_urls"), dict) else ""
    url = str(ext_url or (f"https://open.spotify.com/track/{tid}" if tid else ""))
    artists = [
        str(a.get("name")).strip()
        for a in (track.get("artists") or [])
        if isinstance(a, dict) and a.get("name")
    ]
    album_obj = track.get("album") if isinstance(track.get("album"), dict) else {}
    album_name = str(album_obj.get("name") or "").strip()
    release_date = str(
        (detail.get("first-release-date") if isinstance(detail, dict) else "")
        or album_obj.get("release_date")
        or ""
    ).strip()
    resolved_isrc = str(
        isrc or ((track.get("external_ids") or {}).get("isrc") if isinstance(track.get("external_ids"), dict) else "")
    ).strip().upper()
    resolved_mbid = str(mbid or (detail.get("id") if isinstance(detail, dict) else "") or "").strip()
    popularity = track.get("popularity")
    duration_ms = int(track.get("duration_ms") or 0)

    return {
        "id": tid,
        "uri": uri,
        "url": url,
        "name": str(track.get("name") or "").strip(),
        "artists": artists,
        "album": album_name,
        "cover": pick_cover(track),
        "year": extract_year(detail=detail, track=track),
        "release_date": release_date,
        "country": extract_country(detail=detail, isrc=resolved_isrc, fallback_country=fallback_country),
        "isrc": resolved_isrc,
        "mbid": resolved_mbid,
        "duration_ms": duration_ms,
        "popularity": int(popularity) if isinstance(popularity, (int, float)) else None,
        "tags": extract_tags(detail),
    }


def load_archive(path: Path) -> dict:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("days"), list):
                return data
        except (OSError, ValueError):
            pass
    return {"version": 2, "updated_at_kst": "", "days": []}


def has_day(archive_path: str | Path, date_str: str) -> bool:
    """해당 날짜(YYYY-MM-DD, KST)의 선곡 기록이 이미 아카이브에 있는지 확인합니다(스키마 변경 없음)."""
    data = load_archive(Path(archive_path))
    return any(
        isinstance(day, dict) and day.get("date") == date_str and day.get("tracks")
        for day in data.get("days", [])
    )


def upsert_day(
    archive_path: str | Path,
    date_str: str,
    tracks: list[dict],
    *,
    source: str = "MusicBrainz 100% Random Draw",
    updated_at: datetime | None = None,
) -> dict:
    path = Path(archive_path)
    now = updated_at or datetime.now(KST)
    iso_now = now.astimezone(KST).isoformat(timespec="seconds")

    data = load_archive(path)
    days = [d for d in data.get("days", []) if isinstance(d, dict) and d.get("date") != date_str]
    days.append({
        "date": date_str,
        "updated_at_kst": iso_now,
        "source": source,
        "count": len(tracks),
        "tracks": tracks,
    })
    days.sort(key=lambda d: str(d.get("date") or ""), reverse=True)
    days = days[:MAX_ARCHIVE_DAYS]

    payload = {
        "version": 2,
        "updated_at_kst": iso_now,
        "days": days,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return payload
