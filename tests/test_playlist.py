"""오프라인 회귀 테스트. 외부 API와 실제 계정은 사용하지 않습니다."""
import io
import json
import os
import random
import threading
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime
from http.server import HTTPServer
from unittest.mock import Mock, patch

import requests

import get_refresh_token as login
import update_playlist as app

PLAYLIST = "a" * 22
CFG = app.Settings(PLAYLIST, 2, 1970, 2025, 45000, 25, 100, 5, False)
RID = "a1000000-1111-2222-3333-123456789abc"
ISRC = "USABC2200001"
UA = "TestPlaylist/1.0 (contact@example.com)"
ENV = {"SPOTIFY_CLIENT_ID": "test-client", "SPOTIFY_CLIENT_SECRET": "test-secret",
       "SPOTIFY_REFRESH_TOKEN": "test-refresh", "SPOTIFY_PLAYLIST_ID": PLAYLIST}


def response(status, data=None, retry=None):
    r = requests.Response()
    r.status_code = status
    r._content = b"" if data is None else json.dumps(data).encode()
    if retry is not None:
        r.headers["Retry-After"] = str(retry)
    return r


def track(n, artist=None, code=None, **kwargs):
    artist = artist or str(n)
    return dict(id=str(n), artists=[{"id": artist, "name": "band " + artist}],
                duration_ms=45000, external_ids={"isrc": code or f"USABC22{n:05d}"}) | kwargs


class Protocol(unittest.TestCase):
    def test_defaults_and_validation(self):
        with patch.dict(os.environ, ENV, clear=True):
            c = app.Settings.load()
            self.assertEqual((c.count, c.duration, c.dry_run), (30, 45000, True))
            for key, value in [("TARGET_TRACK_COUNT", "0"), ("YEAR_MAX", "1960"),
                               ("MIN_POPULARITY", "101"), ("DRY_RUN", "nope")]:
                with patch.dict(os.environ, {key: value}), self.assertRaises(app.Failure):
                    app.Settings.load()

    def test_oauth_callback_real_loopback(self):
        result = {}
        with HTTPServer(("127.0.0.1", 0), login.make_handler("secret-state", result)) as server:
            port = server.server_port
            server.timeout = 3
            s = requests.Session()
            s.trust_env = False
            for value, status in (("bad", 400), ("secret-state", 200)):
                th = threading.Thread(target=server.handle_request, daemon=True)
                th.start()
                r = s.get(f"http://127.0.0.1:{port}/callback?code=abc&state={value}", timeout=3)
                th.join(3)
                self.assertEqual(r.status_code, status)
                self.assertEqual(bool(result), status == 200)
            self.assertEqual(result, {"code": "abc"})
            s.close()

    def test_token_exchange_authorization_code(self):
        s = Mock()
        s.request.return_value = response(200, {"access_token": "x", "refresh_token": "y"})
        data = app.token_request(s, "id", "secret", {"grant_type": "authorization_code",
                                 "code": "oauth", "redirect_uri": login.REDIRECT_URI})
        self.assertEqual(data["refresh_token"], "y")
        self.assertEqual(s.request.call_args.kwargs["auth"], ("id", "secret"))
        self.assertEqual(s.request.call_args.kwargs["data"]["redirect_uri"],
                         "http://127.0.0.1:8888/callback")

    def test_429_and_401_refresh_once(self):
        s = Mock()
        s.request.side_effect = [response(200, {"access_token": "first"}), response(429, retry=7),
                                 response(401), response(200, {"access_token": "second",
                                 "refresh_token": "changed-token"}), response(200, {"id": "ok"})]
        log = io.StringIO()
        with patch.dict(os.environ, ENV), patch.object(app.time, "sleep") as sleep, redirect_stdout(log):
            sp = app.Spotify(s)
            self.assertEqual(sp.api("GET", "/me"), {"id": "ok"})
            sleep.assert_called_once_with(7)
            self.assertEqual(sp.refresh_token, "changed-token")
            self.assertNotIn("changed-token", log.getvalue())
            self.assertEqual(s.request.call_args.kwargs["headers"]["Authorization"], "Bearer second")

    def test_no_blind_post_retry(self):
        session = Mock()
        session.request.return_value = response(503)
        self.assertEqual(app.request(session, "POST", app.SPOTIFY + "/test").status_code, 503)
        self.assertEqual(session.request.call_count, 1)

    def test_mb_real_query_encoding_retry_cache_and_throttle(self):
        s = Mock()
        clock = [10.0]
        calls = []
        replies = iter([response(503, retry=1),
                        response(200, {"isrc": ISRC, "recordings": [{"id": RID, "tags": []}]}),
                        response(200, {"id": RID, "tags": [], "releases": [{"status": "Official"}]})])
        def send(method, url, **kwargs):
            calls.append((clock[0], requests.Request(method, url, params=kwargs["params"]).prepare().url))
            self.assertEqual(kwargs["headers"]["User-Agent"], UA)
            clock[0] += 0.3
            return next(replies)
        s.request.side_effect = send
        def wait(seconds):
            clock[0] += seconds
        mb = app.MusicBrainz(s, UA)
        with patch.object(app.time, "monotonic", side_effect=lambda: clock[0]), patch.object(
                app.time, "sleep", side_effect=wait):
            for _ in range(2):
                self.assertEqual(mb.official_recordings(ISRC), {RID})
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[0][1].endswith("/isrc/" + ISRC + "?fmt=json&inc=artist-credits+releases+tags"))
        self.assertIn("/recording/" + RID, calls[2][1])
        for i in (1, 2):
            self.assertGreaterEqual(calls[i][0] - calls[i-1][0], 1.15)

    def test_mb_rejects_ai_unofficial_or_unknown(self):
        for name in ["AI", "AI-generated", "ai music", "Suno", "Udio", "AI 음원", "A.I.", "ＡＩ"]:
            self.assertTrue(app.has_ai_tag({"artist-credit": [{"artist": {"tags": [{"name": name}]}}]}))
        self.assertFalse(app.has_ai_tag({"tags": [{"name": "audio"}, {"name": "thai"}]}))
        for status, ai, want in (("Official", [], {RID}), ("Bootleg", [], set()),
                                 (None, [], set()), ("Official", [{"name": "suno"}], set())):
            s = Mock()
            s.request.return_value = response(200, {"isrc": ISRC, "recordings": [
                {"id": RID, "tags": ai, "releases": [{"status": status}]}]})
            self.assertEqual(app.MusicBrainz(s, UA).official_recordings(ISRC), want)
        s = Mock()
        s.request.return_value = response(404)
        self.assertFalse(app.MusicBrainz(s, UA).official_recordings(ISRC))

    def test_search_bounds_and_parameters(self):
        for total, upper in [(0, None), (8, 0), (10, 0), (20, 10), (5000, 990)]:
            s = Mock()
            s.request.side_effect = [response(200, {"access_token": "x"})] + [
                response(200, {"tracks": {"total": total, "items": []}}) for _ in range(2)]
            rng = Mock()
            rng.choice.side_effect = lambda seq: seq[0]
            rng.randint.side_effect = lambda lo, hi: hi
            with patch.dict(os.environ, ENV):
                app.pick_batch(app.Spotify(s), CFG, rng)
            queries = [c.kwargs["params"] for c in s.request.call_args_list[1:]]
            self.assertEqual([q["offset"] for q in queries], [0] if upper is None else [0, upper])
            for q in queries:
                self.assertEqual((q["limit"], q["q"], q["type"]), (10, "a year:2025", "track"))

    def test_duplicates_and_optional_thresholds(self):
        sp, mb = Mock(), Mock()
        sp.followers.side_effect = lambda aid: 99 if aid == "6" else None
        mb.official_recordings.side_effect = lambda code: {ISRC if code.endswith("07") else code}
        batches = [[track(1), track(8)], [track(1, code="USABC2200050"), track(2, "1"),
                   track(3, code=ISRC), track(4, duration_ms=44999), track(5, popularity=24),
                   track(6), track(7), track(9, popularity=25)]]
        with patch.object(app, "pick_batch", side_effect=batches) as pick:
            result = app.candidates(sp, mb, CFG, random.Random(1))
        self.assertEqual(set(result), {"spotify:track:1", "spotify:track:9"})
        self.assertEqual(pick.call_count, 2)

    def test_missing_isrc_requires_lookup(self):
        sp, mb = Mock(), Mock()
        sp.api.side_effect = [{}, {"external_ids": {"isrc": ISRC}}]
        mb.official_recordings.return_value = {RID}
        with patch.object(app, "pick_batch", return_value=[track(1, external_ids={}), track(2, external_ids={})]):
            result = app.candidates(sp, mb, replace(CFG, count=1, followers=0), random.Random(1))
        self.assertEqual(result, ["spotify:track:2"])
        self.assertEqual(sp.api.call_args.args, ("GET", "/tracks/2"))
        sp.followers.assert_not_called()


class FakePlaylist:
    """실제 요청 경로, 전송한 곡 순서와 변경 내용을 검사하기 위한 메모리 저장소."""
    def __init__(self, fail_append=False):
        self.path = "/playlists/" + PLAYLIST
        self.uris = ["spotify:track:old"]
        self.info = {"snapshot_id": "before", "description": "old", "owner": {"id": "me"}}
        self.writes = []
        self.fail_append = fail_append

    def api(self, method, path, *, params=None, body=None):
        if method == "GET":
            if path == "/me":
                return {"id": "me"}
            if path == self.path:
                return self.info.copy()
            if path == self.path + "/items":
                i = params["offset"]
                return {"total": len(self.uris), "items": [
                    {"item": {"uri": uri}} for uri in self.uris[i:i + params["limit"]]]}
        if path == self.path + "/items" and method in ("PUT", "POST"):
            self.writes.append((method, len(body["uris"])))
            if method == "PUT":
                self.uris = body["uris"].copy()
            elif self.fail_append:
                raise app.Failure("POST timeout")
            else:
                self.uris.extend(body["uris"])
            self.info["snapshot_id"] = "new"
            return {"snapshot_id": "new"}
        if path == self.path and method == "PUT":
            self.info.update(body)
            self.writes.append(("description", 1))
            return {}
        raise AssertionError((method, path))


class PlaylistTests(unittest.TestCase):
    def test_main_with_api_responses(self):
        # 실제 main부터 HTTP 경계까지 모두 사용하고 네트워크 응답만 대체합니다.
        playlist = FakePlaylist()
        calls = []
        def transport(method, url, **opts):
            calls.append((method, url))
            if url == app.TOKEN_URL:
                self.assertEqual(opts["data"]["grant_type"], "refresh_token")
                return response(200, {"access_token": "fake-access", "expires_in": 3600})
            if url.startswith(app.MB):
                self.assertNotIn("Authorization", opts["headers"])
                self.assertEqual(url, app.MB + "/isrc/" + ISRC)
                return response(200, {"isrc": ISRC, "recordings": [{
                    "id": RID, "tags": [], "releases": [{"status": "Official"}]}]})
            self.assertTrue(url.startswith(app.SPOTIFY + "/"))
            self.assertEqual(opts["headers"]["Authorization"], "Bearer fake-access")
            if url.endswith("/search"):
                return response(200, {"tracks": {"total": 1, "items": [track(1)]}})
            data = playlist.api(method, url[len(app.SPOTIFY):], params=opts.get("params"),
                                body=opts.get("json"))
            return response(200, data or None)
        settings = ENV | {"TARGET_TRACK_COUNT": "1", "MB_USER_AGENT": UA, "DRY_RUN": "false"}
        with patch.dict(os.environ, settings, clear=True), patch.object(
                requests.Session, "request", side_effect=transport), redirect_stdout(io.StringIO()) as log:
            app.main()
        self.assertEqual(playlist.uris, ["spotify:track:1"])
        self.assertIn("1곡", playlist.info["description"])
        self.assertEqual(calls.count(("GET", app.SPOTIFY + "/search")), 2)
        self.assertIn(("PUT", app.SPOTIFY + playlist.path + "/items"), calls)
        for secret in ["test-refresh", "fake-access", "test-secret"]:
            self.assertNotIn(secret, log.getvalue())

    def test_write_chunks_read_back_and_kst(self):
        for n, expected in [(1, [("PUT", 1)]), (100, [("PUT", 100)]),
                            (101, [("PUT", 100), ("POST", 1)]),
                            (201, [("PUT", 100), ("POST", 100), ("POST", 1)])]:
            sp = FakePlaylist()
            uris = [f"spotify:track:{i}" for i in range(n)]
            with patch.object(app, "now_kst", return_value=datetime(2026, 1, 5, 9, tzinfo=app.KST)):
                app.publish(sp, sp.path, sp.info.copy(), uris)
            self.assertEqual(sp.writes, expected + [("description", 1)])
            self.assertEqual(sp.uris, uris)
            self.assertIn(f"2026-01-05 (KST) · {n}곡", sp.info["description"])

    def test_partial_write_restored(self):
        sp = FakePlaylist(True)
        with self.assertRaisesRegex(app.Failure, "POST timeout"):
            app.publish(sp, sp.path, sp.info.copy(), [f"spotify:track:{i}" for i in range(101)])
        self.assertEqual(sp.uris, ["spotify:track:old"])
        self.assertEqual(sp.info["description"], "old")
        self.assertEqual(sp.writes, [("PUT", 100), ("POST", 1), ("PUT", 1)])

    def test_intervening_edit_and_empty_selection_do_not_write(self):
        sp = FakePlaylist()
        for tracks in ([], ["spotify:track:a"], ["spotify:track:a"] * 2):
            with self.assertRaises(app.Failure):
                app.publish(sp, sp.path, sp.info | {"snapshot_id": "outdated"}, tracks)
        self.assertEqual(sp.writes, [])

    def test_dry_run_and_shortfall_do_not_write(self):
        sp = FakePlaylist()
        mb = Mock()
        mb.official_recordings.side_effect = lambda code: {code}
        with patch.object(app, "pick_batch", return_value=[]), self.assertRaises(app.Failure):
            app.run(sp, mb, CFG, random.Random(1))
        with patch.object(app, "pick_batch", side_effect=[[track(1)], [track(2)]]):
            app.run(sp, mb, replace(CFG, dry_run=True, followers=0), random.Random(1))
        self.assertEqual(sp.writes, [])

    def test_other_owner(self):
        sp = FakePlaylist()
        sp.info["owner"] = {"id": "other"}
        with self.assertRaises(app.Failure):
            app.run(sp, Mock(), CFG, random.Random(1))
        self.assertEqual(sp.writes, [])


if __name__ == "__main__":
    unittest.main()
