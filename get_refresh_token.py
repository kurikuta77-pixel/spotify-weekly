"""Spotify Authorization Code 인증. 개인 PC에서 실행하세요."""
from __future__ import annotations

import getpass
import hmac
import os
import secrets
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from update_playlist import Failure, token_request

REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPES = "playlist-read-private playlist-modify-private playlist-modify-public"


def make_handler(state: str, result: dict):
    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            # 인증 코드가 포함된 URL을 로그에 남기지 않습니다.
            return

        def reply(self, status, message):
            data = message.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path != "/callback":
                return self.reply(404, "잘못된 경로입니다.")
            params = parse_qs(url.query)
            states = params.get("state", [])
            if len(states) != 1 or not hmac.compare_digest(states[0].encode(), state.encode()):
                return self.reply(400, "인증 상태가 일치하지 않습니다. 원래 인증 창을 사용하세요.")
            codes = params.get("code", [])
            if "error" in params or len(codes) != 1:
                result["error"] = True
                return self.reply(400, "인증이 취소됐습니다. 터미널을 확인하세요.")
            result["code"] = codes[0]
            self.reply(200, "인증 응답을 받았습니다. 창을 닫고 터미널에서 결과를 확인하세요.")

    return Callback


def authorize(client_id: str) -> str:
    state = secrets.token_urlsafe(32)
    query = urlencode({
        "client_id": client_id, "response_type": "code", "scope": SCOPES,
        "redirect_uri": REDIRECT_URI, "state": state, "show_dialog": "true",
    })
    url = "https://accounts.spotify.com/authorize?" + query
    result = {}
    with HTTPServer(("127.0.0.1", 8888), make_handler(state, result)) as server:
        server.timeout = 1
        print("플레이리스트 소유자 계정으로 로그인하세요. 브라우저가 열리지 않으면 다음 주소를 여세요.")
        print(url)
        webbrowser.open(url)
        deadline = time.monotonic() + 300
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in result:
        raise Failure("승인이 취소됐거나 5분이 지났습니다. 다시 실행하세요.")
    return result["code"]


def main():
    if os.getenv("CI") or not sys.stdout.isatty():
        raise Failure("토큰 노출을 피하려면 개인 PC의 대화형 터미널에서 실행하세요.")
    client_id = (os.getenv("SPOTIFY_CLIENT_ID") or input("Spotify Client ID 입력 > ")).strip()
    secret = (os.getenv("SPOTIFY_CLIENT_SECRET") or getpass.getpass("Client Secret 입력 > ")).strip()
    if not client_id or not secret:
        raise Failure("Client ID와 Client Secret이 모두 필요합니다.")
    code = authorize(client_id)
    with requests.Session() as session:
        data = token_request(session, client_id, secret, {
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
        })
    if not data.get("refresh_token"):
        raise Failure("인증 응답에 refresh_token이 없습니다. 앱 설정과 승인 여부를 확인하세요.")
    print("\n아래 한 줄만 GitHub Secret SPOTIFY_REFRESH_TOKEN 값으로 복사하세요.")
    print(data["refresh_token"])
    print("\n복사 후 터미널을 닫으세요. 이 값과 인증 URL을 공유하지 마세요.")


if __name__ == "__main__":
    try:
        main()
    except (Failure, OSError, KeyboardInterrupt, EOFError) as e:
        if isinstance(e, OSError):
            sys.exit("로컬 인증 서버를 열 수 없습니다. 8888 포트를 사용 중인 프로그램을 확인하세요.")
        sys.exit(str(e) or "인증을 중단했습니다.")
