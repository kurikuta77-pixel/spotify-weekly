"""순수 MusicBrainz 100% 추첨(500건 한도 준수·qdur 세분화·3단계 국가 폴백·503 쿨다운·상세 조회 폴백),
Spotify 자유 검색 차단·페이싱·일시 오류 복구, 멱등성 가드, 아카이브 저장 테스트."""
from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import archive
import update_playlist as app

PLAYLIST_ID = "0123456789ABCDEFGHIJKL"
ISRC = "USABC2200001"
ISRC_2 = "KRXYZ2300002"
MBID_1 = "11111111-1111-1111-1111-111111111111"
MBID_2 = "22222222-2222-2222-2222-222222222222"
MBID_3 = "33333333-3333-3333-3333-333333333333"


class FakeResponse:
    def __init__(self, status_code: int, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.content = b"" if payload is None else b"{}"

    def json(self):
        return self._payload


def make_cfg(**overrides):
    defaults = dict(
        playlist=PLAYLIST_ID,
        count=1,
        year_min=2000,
        year_max=2025,
        duration=45000,
        popularity=0,
        followers=0,
        batches=5,
        dry_run=True,
        archive_path="",
    )
    defaults.update(overrides)
    return app.Settings(**defaults)


def make_track(tid: str, aid: str, artist_name: str, isrc: str, duration_ms: int = 180000):
    return {
        "id": tid,
        "uri": "spotify:track:" + tid,
        "name": "Track " + tid,
        "is_local": False,
        "is_playable": True,
        "duration_ms": duration_ms,
        "popularity": 10,
        "external_ids": {"isrc": isrc},
        "external_urls": {"spotify": "https://open.spotify.com/track/" + tid},
        "album": {
            "name": "Album " + tid,
            "release_date": "2019-05-01",
            "images": [{"url": "https://i.scdn.co/image/test300", "width": 300}],
        },
        "artists": [{"id": aid, "name": artist_name}],
    }


class PlaylistTests(unittest.TestCase):
    def test_settings_load_and_validation(self):
        env = {
            "SPOTIFY_PLAYLIST_ID": PLAYLIST_ID,
            "TARGET_TRACK_COUNT": "15",
            "YEAR_MIN": "1990",
            "YEAR_MAX": "2020",
            "DRY_RUN": "false",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = app.Settings.load()
        self.assertEqual(cfg.playlist, PLAYLIST_ID)
        self.assertEqual(cfg.count, 15)
        self.assertEqual(cfg.year_min, 1990)
        self.assertEqual(cfg.year_max, 2020)
        self.assertFalse(cfg.dry_run)
        self.assertEqual(cfg.archive_path, app.DEFAULT_ARCHIVE_PATH)
        self.assertEqual(cfg.batches, max(200, 15 * 20))

        with patch.dict(os.environ, {"SPOTIFY_PLAYLIST_ID": "https://open.spotify.com/playlist/" + PLAYLIST_ID}, clear=True):
            with self.assertRaises(app.Failure):
                app.Settings.load()

        with patch.dict(os.environ, {"SPOTIFY_PLAYLIST_ID": PLAYLIST_ID, "DRY_RUN": "invalid"}, clear=True):
            with self.assertRaises(app.Failure):
                app.Settings.load()

    def test_spotify_search_blocks_discovery_queries_to_prevent_taste_bias(self):
        env = {
            "SPOTIFY_CLIENT_ID": "cid",
            "SPOTIFY_CLIENT_SECRET": "sec",
            "SPOTIFY_REFRESH_TOKEN": "ref",
        }
        with patch.dict(os.environ, env, clear=True):
            sp = app.Spotify(MagicMock())
        sp.api = MagicMock(return_value={"tracks": {"items": []}})

        for bad_query, bad_offset in [
            ("a year:2020", 0),
            ("사랑 year:2023", 0),
            ("year:2010", 0),
            (f"isrc:{ISRC}", 10),
        ]:
            with self.assertRaises(app.Failure):
                sp.search(bad_query, bad_offset)
        sp.api.assert_not_called()

        sp.search(f"isrc:{ISRC}", 0)
        sp.search('track:"Hello" artist:"World"', 0)
        self.assertEqual(sp.api.call_count, 2)

    def test_isrc_normalization_and_extraction(self):
        self.assertEqual(app.normalize_isrc("us-abc-22-00001"), ISRC)
        self.assertEqual(app.normalize_isrc("not-an-isrc"), "")
        rec = {"isrcs": ["us-abc-22-00001", {"id": ISRC}, ISRC_2, "bad"]}
        self.assertEqual(app.extract_isrcs(rec), [ISRC, ISRC_2])

    def test_ai_tag_and_official_release_filters(self):
        self.assertTrue(app.has_ai_tag({"tags": [{"name": "AI Generated"}]}))
        self.assertTrue(app.has_ai_tag({"genres": [{"name": "suno"}]}))
        self.assertTrue(app.has_ai_tag({"tags": [{"name": "인공지능"}]}))
        self.assertFalse(app.has_ai_tag({"tags": [{"name": "jazz"}, {"name": "folk"}]}))

        self.assertTrue(app.has_official_release({"releases": [{"status": "Official"}]}))
        self.assertFalse(app.has_official_release({"releases": [{"status": "Bootleg"}]}))

    def test_musicbrainz_user_agent_validation(self):
        mb = app.MusicBrainz(MagicMock(), "WeeklyRandomPlaylist/1.0 (user@example.com)")
        self.assertEqual(mb.agent, "WeeklyRandomPlaylist/1.0 (user@example.com)")
        with self.assertRaises(app.Failure):
            app.MusicBrainz(MagicMock(), "잘못된에이전트")

    def test_mb_offset_never_exceeds_500_and_uses_qdur_slicing(self):
        seen_calls = []

        def fake_search(query, *, limit=app.MB_PAGE, offset=0):
            seen_calls.append((query, offset, limit))
            return {
                "count": 1_285_993,
                "recordings": [{"id": MBID_1, "length": 180000, "isrcs": [ISRC]}],
            }

        mb = MagicMock()
        mb.search_recordings.side_effect = fake_search
        rng = random.Random(42)
        for _ in range(50):
            app.pick_mb_batch(mb, make_cfg(), rng)

        self.assertTrue(len(seen_calls) >= 50)
        self.assertTrue(any("qdur:" in q for q, _, _ in seen_calls))
        for _, offset, limit in seen_calls:
            self.assertLessEqual(offset + limit, app.MB_RESULT_LIMIT)

    def test_find_by_isrc_requires_exact_match(self):
        env = {
            "SPOTIFY_CLIENT_ID": "cid",
            "SPOTIFY_CLIENT_SECRET": "sec",
            "SPOTIFY_REFRESH_TOKEN": "ref",
        }
        with patch.dict(os.environ, env, clear=True):
            sp = app.Spotify(MagicMock())

        wrong_track = make_track("t_wrong", "a1", "Other", "USZZZ9900001")
        short_track = make_track("t_short", "a2", "Short", ISRC, duration_ms=10000)
        exact_track = make_track("t_exact", "a3", "Exact", ISRC)

        sp.search = MagicMock(return_value={"items": [wrong_track, short_track, exact_track]})
        found = sp.find_by_isrc(ISRC, make_cfg(), random.Random(0))
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], "t_exact")

        sp.search = MagicMock(return_value={"items": [wrong_track]})
        self.assertIsNone(sp.find_by_isrc(ISRC, make_cfg(), random.Random(0)))

    def test_candidates_filters_ai_and_non_official(self):
        mb = MagicMock()
        mb.search_recordings.return_value = {
            "count": 3,
            "recordings": [
                {"id": MBID_1, "length": 180000, "isrcs": [ISRC], "tags": [{"name": "suno"}]},
                {"id": MBID_2, "length": 180000, "isrcs": [ISRC]},
                {"id": MBID_3, "length": 180000, "isrcs": [ISRC_2]},
            ],
        }

        def lookup(rid):
            if rid == MBID_2:
                return {"id": rid, "isrcs": [ISRC], "releases": [{"status": "Bootleg"}], "tags": []}
            return {"id": rid, "isrcs": [ISRC_2], "releases": [{"status": "Official", "country": "KR"}], "tags": [{"name": "indie", "count": 2}]}

        mb.lookup_recording.side_effect = lookup

        sp = MagicMock()
        sp.find_by_isrc.side_effect = lambda code, cfg, rng: (
            make_track("trk_bootleg", "art_b", "Bootleg Artist", ISRC)
            if code == ISRC
            else make_track("trk_ok", "art_ok", "Real Artist", ISRC_2)
        )

        uris, records = app.candidates_with_records(sp, mb, make_cfg(count=1), random.Random(0))
        self.assertEqual(uris, ["spotify:track:trk_ok"])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["country"], "KR")
        self.assertEqual(records[0]["tags"], ["indie"])

    @patch("update_playlist.time.sleep", return_value=None)
    def test_candidates_waits_and_retries_mb_on_503_without_spotify_discovery(self, mock_sleep):
        calls = {"mb": 0}

        def flaky_search(query, *, limit=app.MB_PAGE, offset=0):
            calls["mb"] += 1
            if calls["mb"] <= 2:
                raise app.TransientMBFailure("MusicBrainz HTTP 503. 재시도 한도를 초과했습니다.")
            return {
                "count": 1,
                "recordings": [{"id": MBID_1, "length": 180000, "isrcs": [ISRC]}],
            }

        mb = MagicMock()
        mb.search_recordings.side_effect = flaky_search
        mb.lookup_recording.return_value = {"id": MBID_1, "releases": [{"status": "Official"}], "tags": []}

        sp = MagicMock()
        sp.find_by_isrc.return_value = make_track("trk_mb_only", "art_1", "Pure MB Artist", ISRC)

        selected = app.candidates(sp, mb, make_cfg(count=1, batches=1), random.Random(0))
        self.assertEqual(selected, ["spotify:track:trk_mb_only"])
        self.assertEqual(calls["mb"], 3)
        self.assertEqual(mock_sleep.call_count, 2)
        sp.search.assert_not_called()

    def test_candidates_blocks_duplicate_artist(self):
        mb = MagicMock()
        mb.search_recordings.return_value = {
            "count": 3,
            "recordings": [
                {"id": MBID_1, "length": 180000, "isrcs": [ISRC]},
                {"id": MBID_2, "length": 180000, "isrcs": ["USABC2200009"]},
                {"id": MBID_3, "length": 180000, "isrcs": [ISRC_2]},
            ],
        }
        mb.lookup_recording.side_effect = lambda rid: {
            "id": rid,
            "releases": [{"status": "Official"}],
            "tags": [],
        }

        track_map = {
            ISRC: make_track("trk_1", "art_same", "Same Artist", ISRC),
            "USABC2200009": make_track("trk_2", "art_same", "Same Artist", "USABC2200009"),
            ISRC_2: make_track("trk_3", "art_other", "Other Artist", ISRC_2),
        }
        sp = MagicMock()
        sp.find_by_isrc.side_effect = lambda code, cfg, rng: track_map.get(code)

        selected = app.candidates(sp, mb, make_cfg(count=2, batches=5), random.Random(0))
        self.assertEqual(len(selected), 2)
        self.assertIn("spotify:track:trk_3", selected)
        self.assertEqual(len({"spotify:track:trk_1", "spotify:track:trk_2"} & set(selected)), 1)

    @patch("update_playlist.time.sleep", return_value=None)
    def test_transport_queries_mb_recording_and_spotify_isrc(self, _sleep):
        seen_urls = []
        seen_queries = []

        def transport(method, url, timeout=None, allow_redirects=False, **kwargs):
            seen_urls.append(url)
            if url == app.TOKEN_URL:
                return FakeResponse(200, {"access_token": "tok", "expires_in": 3600})
            if url == app.MB + "/recording":
                return FakeResponse(200, {
                    "count": 1,
                    "recordings": [{"id": MBID_1, "length": 180000, "isrcs": [ISRC]}],
                })
            if url == app.MB + "/recording/" + MBID_1:
                return FakeResponse(200, {
                    "id": MBID_1,
                    "isrcs": [ISRC],
                    "releases": [{"status": "Official"}],
                    "tags": [],
                })
            if url == app.SPOTIFY + "/search":
                q = kwargs["params"]["q"]
                seen_queries.append(q)
                return FakeResponse(200, {
                    "tracks": {"items": [make_track("trk_e2e", "art_1", "Singer", ISRC)]}
                })
            raise AssertionError(f"Unexpected request: {method} {url}")

        session = MagicMock()
        session.request.side_effect = transport

        env = {
            "SPOTIFY_CLIENT_ID": "cid",
            "SPOTIFY_CLIENT_SECRET": "sec",
            "SPOTIFY_REFRESH_TOKEN": "ref",
        }
        with patch.dict(os.environ, env, clear=True):
            sp = app.Spotify(session)
        mb = app.MusicBrainz(session, "WeeklyRandomPlaylist/1.0 (user@example.com)")

        selected = app.candidates(sp, mb, make_cfg(count=1), random.Random(0))
        self.assertEqual(selected, ["spotify:track:trk_e2e"])
        self.assertIn(app.MB + "/recording", seen_urls)
        self.assertIn(app.MB + "/recording/" + MBID_1, seen_urls)
        self.assertEqual(seen_queries, [f"isrc:{ISRC}"])

    @patch("update_playlist.time.sleep", return_value=None)
    def test_publish_and_snapshot_conflict_and_eventual_consistency(self, _sleep):
        state = {
            "uris": ["spotify:track:old1"],
            "description": "old desc",
            "snapshot_id": "snap1",
            "desc_reads_after_put": 0,
        }

        def fake_api(method, path, *, params=None, body=None, missing=False):
            if method == "GET" and path == f"/playlists/{PLAYLIST_ID}":
                if state["desc_reads_after_put"] == 1:
                    state["desc_reads_after_put"] += 1
                    return {"snapshot_id": state["snapshot_id"], "description": "old desc"}
                return {"snapshot_id": state["snapshot_id"], "description": state["description"]}
            if method == "GET" and path == f"/playlists/{PLAYLIST_ID}/items":
                return {
                    "total": len(state["uris"]),
                    "items": [{"item": {"uri": u, "is_local": False}} for u in state["uris"]],
                }
            if method == "PUT" and path == f"/playlists/{PLAYLIST_ID}/items":
                state["uris"] = list(body["uris"])
                return {}
            if method == "PUT" and path == f"/playlists/{PLAYLIST_ID}":
                state["description"] = body["description"]
                state["desc_reads_after_put"] = 1
                return {}
            raise AssertionError(f"Unexpected api call: {method} {path}")

        sp = MagicMock()
        sp.api.side_effect = fake_api

        with self.assertRaises(app.Failure):
            app.publish(
                sp,
                f"/playlists/{PLAYLIST_ID}",
                {"snapshot_id": "different_snap", "description": "old desc"},
                ["spotify:track:new1"],
            )
        self.assertEqual(state["uris"], ["spotify:track:old1"])

        app.publish(
            sp,
            f"/playlists/{PLAYLIST_ID}",
            {"snapshot_id": "snap1", "description": "old desc"},
            ["spotify:track:new1"],
        )
        self.assertEqual(state["uris"], ["spotify:track:new1"])
        self.assertIn("MusicBrainz 100% 추첨", state["description"])

    def test_archive_record_and_upsert_sorting(self):
        track = make_track("trk_jp", "art_jp", "Yamashita", "JPXYZ9800001")
        detail = {
            "id": MBID_1,
            "first-release-date": "1998-07-15",
            "releases": [{"status": "Official", "country": "JP", "date": "1998-07-15"}],
            "genres": [{"name": "city pop", "count": 5}],
            "tags": [{"name": "jazz", "count": 2}, {"name": "city pop", "count": 1}],
        }
        rec = archive.build_track_record(track, detail=detail, isrc="JPXYZ9800001")
        self.assertEqual(rec["year"], 1998)
        self.assertEqual(rec["country"], "JP")
        self.assertEqual(rec["tags"], ["city pop", "jazz"])
        self.assertEqual(rec["cover"], "https://i.scdn.co/image/test300")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "archive.json"
            t1 = datetime(2026, 12, 24, 9, 17, tzinfo=archive.KST)
            t2 = datetime(2026, 12, 25, 9, 17, tzinfo=archive.KST)
            archive.upsert_day(p, "2026-12-24", [rec], updated_at=t1)
            archive.upsert_day(p, "2026-12-25", [rec, rec], updated_at=t2)
            # 동일 날짜 재저장 시 덮어쓰기(중복 날짜 금지)
            archive.upsert_day(p, "2026-12-25", [rec], updated_at=t2)

            saved = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual([d["date"] for d in saved["days"]], ["2026-12-25", "2026-12-24"])
            self.assertEqual(saved["days"][0]["count"], 1)

    def test_sync_live_archive_reads_playlist_without_writing_spotify(self):
        t1 = make_track("trk_live", "art_1", "Live Artist", ISRC_2)

        def fake_api(method, path, *, params=None, body=None, missing=False):
            self.assertEqual(method, "GET")
            if path == "/me":
                return {"id": "owner1"}
            if path == f"/playlists/{PLAYLIST_ID}":
                return {
                    "owner": {"id": "owner1"},
                    "description": "완전 랜덤 플레이리스트 · 최근 갱신 2026-12-25 (KST) · 1곡",
                }
            if path == f"/playlists/{PLAYLIST_ID}/items":
                return {"total": 1, "items": [{"item": t1}]}
            raise AssertionError(f"Unexpected call: {method} {path}")

        sp = MagicMock()
        sp.api.side_effect = fake_api
        mb = MagicMock()
        mb.lookup_isrc.return_value = {
            "id": MBID_3,
            "releases": [{"status": "Official", "country": "KR"}],
            "genres": [{"name": "electronic", "count": 3}],
        }

        with tempfile.TemporaryDirectory() as td:
            arch_file = Path(td) / "docs" / "data" / "archive.json"
            cfg = make_cfg(dry_run=False, archive_path=str(arch_file))
            app.sync_live_archive(sp, mb, cfg)
            saved = json.loads(arch_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["days"][0]["date"], "2026-12-25")
            self.assertEqual(saved["days"][0]["tracks"][0]["country"], "KR")
            self.assertEqual(saved["days"][0]["tracks"][0]["tags"], ["electronic"])


SPOTIFY_ENV = {
    "SPOTIFY_CLIENT_ID": "cid",
    "SPOTIFY_CLIENT_SECRET": "sec",
    "SPOTIFY_REFRESH_TOKEN": "ref",
}
MB_AGENT = "WeeklyRandomPlaylist/1.0 (user@example.com)"


def make_spotify(session=None):
    with patch.dict(os.environ, SPOTIFY_ENV, clear=True):
        return app.Spotify(session or MagicMock())


def country_rng(seed=7):
    """pick_mb_batch가 항상 국가 버킷(3단계 폴백) 경로를 타도록 random()만 고정한 RNG."""
    rng = random.Random(seed)
    rng.random = lambda: 0.1
    return rng


class StabilityTests(unittest.TestCase):
    # 1. 확장된 국가 목록
    def test_countries_expanded_to_150_plus_valid_unique_iso_codes(self):
        codes = app.COUNTRIES
        self.assertGreaterEqual(len(codes), 150)
        self.assertEqual(len(codes), len(set(codes)), "중복 국가 코드가 있습니다")
        for code in codes:
            self.assertRegex(code, r"^[A-Z]{2}$")
        self.assertIn("XW", codes)
        self.assertIn("XE", codes)
        # 기존 61개국은 모두 유지
        for old in ("US", "GB", "JP", "KR", "BR", "NG", "IR", "IL", "LB", "SN", "ET", "JM", "CU"):
            self.assertIn(old, codes)
        # 아프리카·중동·중앙/남/동남아시아·동유럽·발칸·발트·중남미·카리브해·오세아니아
        for region_sample in (
            "AO", "CD", "ML", "MG", "TZ",  # 아프리카
            "OM", "JO", "IQ", "YE", "PS",  # 중동
            "KZ", "UZ", "KG", "TJ", "TM",  # 중앙아시아
            "NP", "BD", "LK", "PK", "BT",  # 남아시아
            "LA", "KH", "MM", "BN", "TL",  # 동남아시아
            "BY", "MD", "SK", "BG",        # 동유럽
            "RS", "BA", "ME", "MK", "AL",  # 발칸
            "EE", "LV", "LT",              # 발트
            "VE", "EC", "BO", "UY", "GT",  # 중남미
            "TT", "HT", "DO", "BB", "PR",  # 카리브해
            "FJ", "PG", "WS", "TO", "VU",  # 오세아니아
        ):
            self.assertIn(region_sample, codes)

    # 2. 3단계 국가 폴백 + MB_PAGE=100 offset 경계
    def test_pick_mb_batch_three_tier_country_fallback(self):
        calls = []
        recs = [{"id": MBID_1}, {"id": MBID_2}, {"id": MBID_3}]

        def fake_search(query, *, limit=app.MB_PAGE, offset=0):
            calls.append((query, limit, offset))
            if query.startswith("firstreleasedate:["):
                return {"count": 3, "recordings": list(recs)}
            return {"count": 0, "recordings": []}

        mb = MagicMock()
        mb.search_recordings.side_effect = fake_search
        cfg = make_cfg(year_min=1980, year_max=2024)

        picked = app.pick_mb_batch(mb, cfg, country_rng())
        self.assertEqual({r["id"] for r in picked}, {MBID_1, MBID_2, MBID_3})
        self.assertEqual(len(calls), 3)

        q1, q2, q3 = (c[0] for c in calls)
        m = re.fullmatch(
            r"firstreleasedate:(\d{4}) AND country:([A-Z]{2}) AND qdur:\[(\d+) TO (\d+)\] AND status:official", q1
        )
        self.assertIsNotNone(m, q1)
        year, country, lo, hi = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
        self.assertIn(country, app.COUNTRIES)
        self.assertEqual(hi - lo, 14)  # 30초 qdur 구간
        self.assertEqual(q2, f"firstreleasedate:{year} AND country:{country} AND status:official")
        self.assertEqual(q3, f"firstreleasedate:[1980 TO 2024] AND country:{country} AND status:official")
        for _, limit, offset in calls:
            self.assertEqual(limit, 100)
            self.assertEqual(offset, 0)

        # 2단계에서 결과가 나오면 3단계는 호출하지 않음
        calls.clear()
        mb.search_recordings.side_effect = lambda query, *, limit=app.MB_PAGE, offset=0: (
            calls.append((query, limit, offset))
            or ({"count": 0, "recordings": []} if "qdur:" in query else {"count": 1, "recordings": [recs[0]]})
        )
        self.assertEqual([r["id"] for r in app.pick_mb_batch(mb, cfg, country_rng())], [MBID_1])
        self.assertEqual(len(calls), 2)

        # 3단계까지 0건이면 빈 버킷
        calls.clear()
        mb.search_recordings.side_effect = lambda query, *, limit=app.MB_PAGE, offset=0: (
            calls.append((query, limit, offset)) or {"count": 0, "recordings": []}
        )
        self.assertEqual(app.pick_mb_batch(mb, cfg, country_rng()), [])
        self.assertEqual(len(calls), 3)

    def test_mb_page_100_offset_boundary_and_first_page_reuse(self):
        self.assertEqual(app.MB_PAGE, 100)
        self.assertEqual(app.MB_MAX_OFFSET, 400)
        self.assertEqual(app.MB_MAX_OFFSET + app.MB_PAGE, app.MB_RESULT_LIMIT)

        for count in (101, 150, 250, 499, 500, 501, 1_285_993):
            calls = []

            def fake_search(query, *, limit=app.MB_PAGE, offset=0, _count=count):
                calls.append((offset, limit))
                return {"count": _count, "recordings": [{"id": MBID_1}]}

            mb = MagicMock()
            mb.search_recordings.side_effect = fake_search
            rng = random.Random(count)
            batches = 200
            for _ in range(batches):
                app.pick_mb_batch(mb, make_cfg(), rng)
            for offset, limit in calls:
                self.assertEqual(limit, 100)
                self.assertLessEqual(offset + limit, app.MB_RESULT_LIMIT)
                self.assertLessEqual(offset, app.MB_MAX_OFFSET)
                self.assertEqual(offset % app.MB_PAGE, 0)
                self.assertLess(offset, max(count, 1))
            # offset 0(1차 응답 재사용)도 후보이므로 2차 호출은 배치 수보다 적어야 함
            self.assertLess(len(calls) - batches, batches)
            if count >= 150:
                self.assertGreater(len(calls) - batches, 0)

        # count <= MB_PAGE 이면 2차 offset 요청 없음
        calls = []
        mb = MagicMock()
        mb.search_recordings.side_effect = lambda query, *, limit=app.MB_PAGE, offset=0: (
            calls.append(offset) or {"count": 100, "recordings": [{"id": MBID_1}]}
        )
        rng = random.Random(3)
        for _ in range(50):
            app.pick_mb_batch(mb, make_cfg(), rng)
        self.assertEqual(len(calls), 50)
        self.assertTrue(all(o == 0 for o in calls))

    @patch("update_playlist.time.sleep", return_value=None)
    def test_empty_buckets_do_not_consume_batch_count(self, _sleep):
        rec = {"id": MBID_1, "length": 180000, "isrcs": [ISRC]}
        mb = MagicMock()
        mb.lookup_recording.return_value = {"id": MBID_1, "releases": [{"status": "Official"}], "tags": []}
        sp = MagicMock()
        sp.find_by_isrc.return_value = make_track("trk_small", "art_s", "Small Country Artist", ISRC)

        with patch.object(app, "pick_mb_batch", side_effect=[[], [], [], [], [rec]]) as picker:
            uris = app.candidates(sp, mb, make_cfg(count=1, batches=1), random.Random(0))
        self.assertEqual(uris, ["spotify:track:trk_small"])
        self.assertEqual(picker.call_count, 5)

    # 3. lookup_recording 503 → 검색 메타데이터 폴백
    @patch("update_playlist.time.sleep", return_value=None)
    def test_lookup_503_keeps_track_with_search_metadata(self, mock_sleep):
        search_rec = {
            "id": MBID_1,
            "title": "Aguas de Marco",
            "length": 200000,
            "isrcs": [ISRC],
            "first-release-date": "1985-03-01",
            "releases": [{"status": "Official", "country": "BR", "date": "1985-03-01"}],
            "tags": [{"name": "mpb", "count": 3}],
        }
        lookup_calls = []

        def transport(method, url, timeout=None, allow_redirects=False, **kwargs):
            if url == app.TOKEN_URL:
                return FakeResponse(200, {"access_token": "tok", "expires_in": 3600})
            if url == app.MB + "/recording":
                return FakeResponse(200, {"count": 1, "recordings": [search_rec]})
            if url == app.MB + "/recording/" + MBID_1:
                lookup_calls.append(url)
                return FakeResponse(503, {"error": "busy"})
            if url == app.SPOTIFY + "/search":
                return FakeResponse(200, {"tracks": {"items": [make_track("trk_br", "art_br", "Elis", ISRC)]}})
            raise AssertionError(f"Unexpected request: {method} {url}")

        session = MagicMock()
        session.request.side_effect = transport
        sp = make_spotify(session)
        mb = app.MusicBrainz(session, MB_AGENT)

        uris, records = app.candidates_with_records(sp, mb, make_cfg(count=1, year_min=1985, year_max=1985), random.Random(0))
        self.assertEqual(uris, ["spotify:track:trk_br"])
        self.assertEqual(len(lookup_calls), 1 + app.MB_REQUEST_RETRIES)  # 내부 재시도는 2회로 축소
        rec = records[0]
        self.assertEqual(rec["mbid"], MBID_1)
        self.assertEqual(rec["country"], "BR")
        self.assertEqual(rec["year"], 1985)
        self.assertEqual(rec["tags"], ["mpb"])
        self.assertEqual(rec["isrc"], ISRC)
        # 안쪽 재시도 대기는 짧게(상한 + 지터) 유지
        inner_waits = [c.args[0] for c in mock_sleep.call_args_list if c.args and c.args[0] > app.MB_MIN_INTERVAL + 1]
        self.assertTrue(all(w <= app.MB_RETRY_WAIT_CAP + 2.0 for w in inner_waits), inner_waits)

    @patch("update_playlist.time.sleep", return_value=None)
    def test_lookup_transient_failure_does_not_drop_matched_track(self, _sleep):
        mb = MagicMock()
        mb.search_recordings.return_value = {
            "count": 1,
            "recordings": [{"id": MBID_1, "length": 180000, "isrcs": [ISRC]}],
        }
        mb.lookup_recording.side_effect = app.TransientMBFailure("MusicBrainz HTTP 503")
        sp = MagicMock()
        sp.find_by_isrc.return_value = make_track("trk_fb", "art_fb", "Fallback", ISRC)
        uris, records = app.candidates_with_records(sp, mb, make_cfg(count=1, batches=1), random.Random(0))
        self.assertEqual(uris, ["spotify:track:trk_fb"])
        self.assertEqual(records[0]["mbid"], MBID_1)

    # 4. Spotify 일시 오류(429) 복구
    @patch("update_playlist.time.sleep", return_value=None)
    def test_find_by_isrc_recovers_from_transient_429(self, mock_sleep):
        state = {"search": 0}
        seen_limits = []

        def transport(method, url, timeout=None, allow_redirects=False, **kwargs):
            if url == app.TOKEN_URL:
                return FakeResponse(200, {"access_token": "tok", "expires_in": 3600})
            if url == app.SPOTIFY + "/search":
                state["search"] += 1
                seen_limits.append(kwargs["params"]["limit"])
                if state["search"] <= 1 + app.SPOTIFY_GET_RETRIES:
                    return FakeResponse(429, {"error": "rate"}, headers={"Retry-After": "2"})
                return FakeResponse(200, {"tracks": {"items": [make_track("trk_ok", "art_ok", "Okay", ISRC)]}})
            raise AssertionError(f"Unexpected request: {method} {url}")

        session = MagicMock()
        session.request.side_effect = transport
        sp = make_spotify(session)

        found = sp.find_by_isrc(ISRC, make_cfg(), random.Random(0))
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], "trk_ok")
        self.assertEqual(state["search"], 2 + app.SPOTIFY_GET_RETRIES)
        self.assertTrue(all(limit <= 5 for limit in seen_limits))
        cooldowns = [c.args[0] for c in mock_sleep.call_args_list if c.args and c.args[0] >= app.SPOTIFY_OVERLOAD_WAITS[0]]
        self.assertEqual(len(cooldowns), 1)

    @patch("update_playlist.time.sleep", return_value=None)
    def test_find_by_metadata_recovers_from_transient_5xx(self, _sleep):
        sp = make_spotify()
        track = make_track("trk_meta", "art_m", "Meta Artist", "", duration_ms=200000)
        track["name"] = "Hello World"
        sp.search = MagicMock(side_effect=[
            app.TransientSpotifyFailure("Spotify HTTP 502", status=502),
            {"items": [track]},
        ])
        found = sp.find_by_metadata("Hello World", "Meta Artist", 200000, make_cfg(), random.Random(0))
        self.assertEqual(found["id"], "trk_meta")
        self.assertEqual(sp.search.call_count, 2)

    @patch("update_playlist.time.sleep", return_value=None)
    def test_candidates_continue_after_persistent_spotify_transient(self, _sleep):
        mb = MagicMock()
        mb.search_recordings.return_value = {
            "count": 1,
            "recordings": [{"id": MBID_1, "length": 180000, "isrcs": [ISRC]}],
        }
        mb.lookup_recording.return_value = {"id": MBID_1, "releases": [{"status": "Official"}], "tags": []}
        sp = MagicMock()
        sp.find_by_isrc.side_effect = [
            app.TransientSpotifyFailure("Spotify HTTP 429", retry_after=5, status=429),
            make_track("trk_after", "art_a", "After Cooldown", ISRC),
        ]
        uris = app.candidates(sp, mb, make_cfg(count=1, batches=3), random.Random(0))
        self.assertEqual(uris, ["spotify:track:trk_after"])
        self.assertEqual(sp.find_by_isrc.call_count, 2)

    @patch("update_playlist.time.sleep", return_value=None)
    def test_long_spotify_retry_after_fails_fast_instead_of_sleeping(self, mock_sleep):
        def transport(method, url, timeout=None, allow_redirects=False, **kwargs):
            if url == app.TOKEN_URL:
                return FakeResponse(200, {"access_token": "tok", "expires_in": 3600})
            return FakeResponse(429, {"error": "rate"}, headers={"Retry-After": "7200"})

        session = MagicMock()
        session.request.side_effect = transport
        sp = make_spotify(session)
        with self.assertRaises(app.FatalSpotifyFailure):
            sp.find_by_isrc(ISRC, make_cfg(), random.Random(0))
        self.assertTrue(all(c.args[0] < 60 for c in mock_sleep.call_args_list if c.args))

    def test_spotify_auth_errors_are_fatal_not_transient(self):
        session = MagicMock()
        session.request.side_effect = lambda method, url, **kw: (
            FakeResponse(200, {"access_token": "tok", "expires_in": 3600})
            if url == app.TOKEN_URL
            else FakeResponse(403, {"error": "forbidden"})
        )
        sp = make_spotify(session)
        with self.assertRaises(app.FatalSpotifyFailure) as ctx:
            sp.find_by_metadata("Song", "Artist", 180000, make_cfg(), random.Random(0))
        self.assertNotIsInstance(ctx.exception, app.TransientFailure)

    @patch("update_playlist.time.sleep", return_value=None)
    def test_spotify_lookups_per_batch_are_capped(self, _sleep):
        recs = [
            {"id": f"{i:08d}-0000-0000-0000-000000000000", "length": 180000, "isrcs": [f"USABC22{i:05d}"]}
            for i in range(100)
        ]
        mb = MagicMock()
        mb.search_recordings.return_value = {"count": 100, "recordings": recs}
        sp = MagicMock()
        sp.find_by_isrc.return_value = None
        with self.assertRaises(app.Failure):
            app.candidates(sp, mb, make_cfg(count=1, batches=1), random.Random(0))
        self.assertEqual(sp.find_by_isrc.call_count, app.SPOTIFY_LOOKUPS_PER_BATCH)

    def test_spotify_throttle_enforces_min_interval(self):
        sp = make_spotify()
        self.assertGreaterEqual(app.SPOTIFY_MIN_INTERVAL, 0.25)
        with patch("update_playlist.time.monotonic", side_effect=[100.0, 100.05, 100.3]), \
                patch("update_playlist.time.sleep") as mock_sleep:
            sp.throttle()  # 첫 호출은 대기 없음
            mock_sleep.assert_not_called()
            sp.throttle()
            self.assertEqual(mock_sleep.call_count, 1)
            self.assertAlmostEqual(mock_sleep.call_args.args[0], app.SPOTIFY_MIN_INTERVAL - 0.05, places=6)

    # 5. 멱등성 가드
    def _guard_env(self, arch_path, **extra):
        env = {
            "SPOTIFY_PLAYLIST_ID": PLAYLIST_ID,
            "DRY_RUN": "false",
            "ARCHIVE_PATH": str(arch_path),
            "MB_USER_AGENT": MB_AGENT,
            **SPOTIFY_ENV,
        }
        env.update(extra)
        return env

    def _write_today(self, arch_path):
        track = make_track("trk_today", "art_t", "Today", ISRC)
        archive.upsert_day(arch_path, app.today_kst(), [archive.build_track_record(track, isrc=ISRC)])

    def test_idempotency_guard_skips_when_today_archived_and_force_refresh_reruns(self):
        with tempfile.TemporaryDirectory() as td:
            arch = Path(td) / "docs" / "data" / "archive.json"
            self._write_today(arch)
            self.assertTrue(archive.has_day(arch, app.today_kst()))

            with patch.dict(os.environ, self._guard_env(arch), clear=True), \
                    patch.object(app, "run") as run, patch.object(app, "Spotify") as sp_cls, \
                    patch.object(app, "MusicBrainz"):
                self.assertFalse(app.main([]))
                run.assert_not_called()
                sp_cls.assert_not_called()

            with patch.dict(os.environ, self._guard_env(arch, FORCE_REFRESH="true"), clear=True), \
                    patch.object(app, "run") as run, patch.object(app, "Spotify") as sp_cls, \
                    patch.object(app, "MusicBrainz"):
                sp_cls.return_value.rotated = False
                self.assertTrue(app.main([]))
                run.assert_called_once()

            with patch.dict(os.environ, self._guard_env(arch, FORCE_REFRESH="maybe"), clear=True):
                with self.assertRaises(app.Failure):
                    app.main([])

    def test_idempotency_guard_runs_when_today_missing_and_respects_sync_and_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            arch = Path(td) / "archive.json"
            track = make_track("trk_old", "art_o", "Yesterday", ISRC)
            archive.upsert_day(arch, "2000-01-01", [archive.build_track_record(track, isrc=ISRC)])

            with patch.dict(os.environ, self._guard_env(arch), clear=True), \
                    patch.object(app, "run") as run, patch.object(app, "Spotify") as sp_cls, \
                    patch.object(app, "MusicBrainz"):
                sp_cls.return_value.rotated = False
                self.assertTrue(app.main([]))
                run.assert_called_once()

            self._write_today(arch)
            # --sync-archive 는 재추첨이 아니므로 가드 대상이 아님
            with patch.dict(os.environ, self._guard_env(arch), clear=True), \
                    patch.object(app, "sync_live_archive") as sync, patch.object(app, "run") as run, \
                    patch.object(app, "Spotify") as sp_cls, patch.object(app, "MusicBrainz"):
                sp_cls.return_value.rotated = False
                self.assertTrue(app.main(["--sync-archive"]))
                sync.assert_called_once()
                run.assert_not_called()
            # DRY_RUN 은 Spotify·아카이브를 쓰지 않으므로 수동 테스트를 위해 가드 대상이 아님
            with patch.dict(os.environ, self._guard_env(arch, DRY_RUN="true"), clear=True), \
                    patch.object(app, "run") as run, patch.object(app, "Spotify") as sp_cls, \
                    patch.object(app, "MusicBrainz"):
                sp_cls.return_value.rotated = False
                self.assertTrue(app.main([]))
                run.assert_called_once()

    def test_idempotency_guard_process_exits_zero(self):
        with tempfile.TemporaryDirectory() as td:
            arch = Path(td) / "archive.json"
            self._write_today(arch)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("SPOTIFY_", "FORCE_", "SYNC_"))}
            env.update({
                "SPOTIFY_PLAYLIST_ID": PLAYLIST_ID,
                "DRY_RUN": "false",
                "ARCHIVE_PATH": str(arch),
                "PYTHONIOENCODING": "utf-8",
            })
            proc = subprocess.run(
                [sys.executable, str(ROOT / "update_playlist.py")],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("건너뜁니다", proc.stdout)


if __name__ == "__main__":
    unittest.main()
