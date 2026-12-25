"""순수 MusicBrainz 100% 추첨(500건 한도 준수·qdur 세분화·503 대기 재시도), Spotify 자유 검색 차단, 아카이브 저장 테스트."""
from __future__ import annotations

import json
import os
import random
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


if __name__ == "__main__":
    unittest.main()
