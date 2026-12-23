"""MusicBrainz 우선 추첨(500건 한도 준수) + 503 폴백 + Spotify ISRC 1:1 매칭 오프라인 테스트."""
from __future__ import annotations

import os
import random
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import update_playlist as app

PLAYLIST_ID = "3tEu34UCVkXmeS2WrZmhu2"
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
    )
    defaults.update(overrides)
    return app.Settings(**defaults)


def make_track(tid: str, aid: str, artist_name: str, isrc: str, duration_ms: int = 180000):
    return {
        "id": tid,
        "is_local": False,
        "is_playable": True,
        "duration_ms": duration_ms,
        "popularity": 10,
        "external_ids": {"isrc": isrc},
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

        with patch.dict(os.environ, {"SPOTIFY_PLAYLIST_ID": "https://open.spotify.com/playlist/" + PLAYLIST_ID}, clear=True):
            with self.assertRaises(app.Failure):
                app.Settings.load()

        with patch.dict(os.environ, {"SPOTIFY_PLAYLIST_ID": PLAYLIST_ID, "DRY_RUN": "invalid"}, clear=True):
            with self.assertRaises(app.Failure):
                app.Settings.load()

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

    def test_mb_offset_never_exceeds_500_result_ceiling(self):
        """MusicBrainz count가 백만 건을 넘어도 offset + limit <= 500 한도를 절대 넘지 않아야 한다."""
        seen_offsets = []

        def fake_search(query, *, limit=app.MB_PAGE, offset=0):
            seen_offsets.append((offset, limit))
            return {
                "count": 1_285_993,
                "recordings": [{"id": MBID_1, "length": 180000, "isrcs": [ISRC]}],
            }

        mb = MagicMock()
        mb.search_recordings.side_effect = fake_search
        rng = random.Random(42)
        for _ in range(50):
            app.pick_mb_batch(mb, make_cfg(), rng)

        self.assertTrue(len(seen_offsets) >= 50)
        for offset, limit in seen_offsets:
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
            return {"id": rid, "isrcs": [ISRC_2], "releases": [{"status": "Official"}], "tags": []}

        mb.lookup_recording.side_effect = lookup

        sp = MagicMock()
        sp.find_by_isrc.side_effect = lambda code, cfg, rng: (
            make_track("trk_bootleg", "art_b", "Bootleg Artist", ISRC)
            if code == ISRC
            else make_track("trk_ok", "art_ok", "Real Artist", ISRC_2)
        )

        selected = app.candidates(sp, mb, make_cfg(count=1), random.Random(0))
        self.assertEqual(selected, ["spotify:track:trk_ok"])

    @patch("update_playlist.time.sleep", return_value=None)
    def test_candidates_falls_back_to_isrc_lookup_on_mb_search_503(self, _sleep):
        """MusicBrainz Solr 검색이 503 과부하일 때 중단하지 않고 Spotify 추첨 + MB ISRC 검증으로 폴백해야 한다."""
        mb = MagicMock()
        mb.search_recordings.side_effect = app.TransientMBFailure("MusicBrainz HTTP 503. 재시도 한도를 초과했습니다.")
        mb.lookup_isrc.return_value = frozenset({MBID_1})

        env = {
            "SPOTIFY_CLIENT_ID": "cid",
            "SPOTIFY_CLIENT_SECRET": "sec",
            "SPOTIFY_REFRESH_TOKEN": "ref",
        }
        with patch.dict(os.environ, env, clear=True):
            sp = app.Spotify(MagicMock())
        sp.search = MagicMock(return_value={
            "total": 1,
            "items": [make_track("trk_fb", "art_fb", "Fallback Singer", ISRC)],
        })

        selected = app.candidates(sp, mb, make_cfg(count=1, batches=4), random.Random(0))
        self.assertEqual(selected, ["spotify:track:trk_fb"])
        mb.lookup_isrc.assert_called_once_with(ISRC)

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
                    # 첫 GET에서는 캐시 지연으로 이전 설명 반환 시뮬레이션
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

        # 스냅샷 충돌 시 중단
        with self.assertRaises(app.Failure):
            app.publish(
                sp,
                f"/playlists/{PLAYLIST_ID}",
                {"snapshot_id": "different_snap", "description": "old desc"},
                ["spotify:track:new1"],
            )
        self.assertEqual(state["uris"], ["spotify:track:old1"])

        # 설명 캐시가 1회 지연되더라도 재확인 폴링으로 정상 완료
        app.publish(
            sp,
            f"/playlists/{PLAYLIST_ID}",
            {"snapshot_id": "snap1", "description": "old desc"},
            ["spotify:track:new1"],
        )
        self.assertEqual(state["uris"], ["spotify:track:new1"])
        self.assertIn("MusicBrainz 우선 추첨", state["description"])


if __name__ == "__main__":
    unittest.main()
