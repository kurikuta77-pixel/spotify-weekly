# 매일 새로 뽑는 Spotify 랜덤 플레이리스트

매일 오전 9시(한국 시간)에 기본 30곡을 새로 선곡합니다. 플레이리스트의 링크와 이름은 그대로 두고 곡 전체와 설명을 교체합니다. 평소에는 PC를 켜 둘 필요가 없습니다.

**기존에 아끼는 플레이리스트를 연결하지 마세요.** 이 프로젝트만 쓸 빈 플레이리스트를 하나 만드세요. 첫 수동 실행은 읽기와 선곡만 테스트할 수 있습니다.

## 시작 전에 알아둘 점

- Spotify Personal 앱 소유자는 [Spotify Premium](https://developer.spotify.com/personal/documentation/web-api/concepts/access-tiers)이 필요합니다. GitHub Actions는 비공개 저장소에서도 [계정에 포함된 사용량](https://docs.github.com/en/billing/concepts/product-billing/github-actions) 안에서 이용할 수 있습니다. 다른 작업도 같은 한도를 사용하므로 사용량과 예산 설정을 확인하세요.
- 검색 API에는 전체 카탈로그에서 한 곡을 균등 추출하는 기능이 없습니다. 이 코드는 취향, 장르, 국가, 가창 여부를 사용하지 않고 문자군, 문자, 연도, 검색 위치, 후보 순서, 최종 순서를 무작위로 정합니다. 검색 순위, 접근 가능한 시장과 MusicBrainz 수록 범위의 영향은 남습니다.
- **AI 관련 태그가 있으면 제외**합니다. ISRC와 정식 발매 기록이 있는 AI 곡에 태그가 없으면 통과할 수 있고, 사람이 만든 곡도 DB에 없으면 제외됩니다. 이 필터로 제작 방식을 확정할 수는 없습니다.
- 매일 새로 추첨합니다. 한 번에 뽑은 목록 안에서는 중복을 막지만 어제 들은 곡이 다시 나올 수 있습니다.

## 폴더 확인

```text
spotify-weekly/
├── .github/
│   └── workflows/
│       └── weekly_playlist.yml
├── .env.example
├── .gitignore
├── get_refresh_token.py
├── update_playlist.py
├── requirements.txt
├── README.md
└── tests/
    └── test_playlist.py
```

ZIP을 풀고 `requirements.txt`가 보이는 폴더에서 시작합니다. `.env.example`은 이름을 확인하는 용도입니다. 이 파일에 실제 비밀값을 쓰지 마세요. Python은 운영체제나 GitHub가 전달한 환경변수를 읽습니다.

## 1. Spotify 앱 만들기

1. 플레이리스트를 만들 Spotify 계정으로 [Developer Dashboard](https://developer.spotify.com/dashboard)에 로그인합니다.
2. **Create app**을 선택합니다. 앱 이름은 `Daily Random Playlist`, 설명은 `Personal daily playlist generator`처럼 입력합니다. 사용할 API를 고르는 항목이 보이면 **Web API**를 선택합니다.
3. **Redirect URIs**에 다음 한 줄을 붙여 넣고 **Add**를 누릅니다.

```text
http://127.0.0.1:8888/callback
```

4. 약관을 확인하고 **Save**를 누릅니다. 주소 끝에 슬래시를 붙이거나 `localhost`로 바꾸면 인증에 실패합니다. 기존 앱에서는 **Basic Information → App details → Edit**에서 수정합니다. [앱 생성 안내](https://developer.spotify.com/personal/documentation/web-api/concepts/apps)와 [리디렉션 규칙](https://developer.spotify.com/personal/documentation/web-api/concepts/redirect_uri)을 참고하세요.
5. 앱 개요의 **Client ID**와 **View client secret**으로 확인하는 **Client Secret**을 준비합니다. GitHub 코드, 채팅창, 스크린샷에는 넣지 마세요.

## 2. 전용 빈 플레이리스트 만들기

1. Spotify에서 **내 라이브러리 → + → 플레이리스트**를 선택합니다. 이름은 `완전 랜덤 플레이리스트`처럼 자유롭게 정합니다. 본인 소유의 비공개 목록을 권장합니다.
2. **⋯ → 공유 → 플레이리스트 링크 복사**를 누릅니다.
3. 링크에서 `/playlist/` 바로 뒤의 영문·숫자 22자리만 복사합니다. 아래는 형식 예시입니다.

```text
https://open.spotify.com/playlist/0123456789ABCDEFGHIJKL?si=example
                                 0123456789ABCDEFGHIJKL
```

`?si=`와 뒷부분을 빼세요. 이 ID가 `SPOTIFY_PLAYLIST_ID`입니다. URL 전체, 계정 ID, 좋아요 표시한 곡 목록은 사용하지 않습니다.

## 3. 내 PC에서 최초 인증하기

Windows에서는 [Python 3.13](https://www.python.org/downloads/)과 [Git for Windows](https://git-scm.com/downloads/win)를 설치합니다. 설치돼 있으면 건너뜁니다. 압축을 푼 프로젝트 폴더의 탐색기 주소창에 `powershell`을 입력하고 Enter를 누릅니다. 다음 명령을 한 줄씩 실행합니다. 가상환경을 활성화하거나 PowerShell 실행 정책을 바꿀 필요가 없습니다.

```powershell
py -3.13 --version
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe get_refresh_token.py
```

macOS 또는 Linux에서는 Python 3.13 설치 후 프로젝트 폴더에서 다음 명령을 사용합니다.

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python get_refresh_token.py
```

- Client ID를 입력하고 Enter를 누른 다음 Client Secret을 붙여 넣습니다. Secret 입력 시 문자가 안 보이는 것이 정상입니다.
- 브라우저가 열리면 전용 목록을 만든 계정으로 로그인하고 권한을 승인합니다. 열리지 않으면 터미널에 나온 인증 주소를 같은 PC의 브라우저에서 여세요. 인증 창을 연 채로 5분 안에 마칩니다.
- 개인 목록 읽기, 비공개 및 공개 목록 수정 권한을 요청합니다. Spotify의 승인 권한은 특정 목록 하나로 한정되지 않습니다. 코드에서는 입력한 ID의 소유자를 확인하고 그 목록만 갱신합니다.
- 브라우저에 인증 응답을 받았다는 안내가 뜨면 터미널로 돌아옵니다. **출력된 토큰 한 줄만** `SPOTIFY_REFRESH_TOKEN` 값으로 복사합니다. 사진을 찍거나 파일로 저장하지 마세요. 5단계까지 비밀번호 관리자 등을 이용해 보관하고 터미널을 닫습니다.

## 4. GitHub 비공개 저장소에 업로드하기

1. [GitHub 새 저장소](https://github.com/new)에서 이름을 `spotify-weekly`로 입력하고 **Private**을 선택합니다. README, .gitignore, 라이선스 자동 추가는 모두 끕니다. **Create repository**를 누릅니다.
2. 방금 만든 저장소에서 HTTPS 주소를 복사합니다. 프로젝트 폴더의 PowerShell에서 다음 명령을 실행합니다. `YOUR_GITHUB_ID`는 본인의 GitHub 아이디로 바꿉니다.

```powershell
git init -b main
git add .github/workflows/weekly_playlist.yml .gitignore .env.example README.md requirements.txt get_refresh_token.py update_playlist.py tests/test_playlist.py
git status --short
```

3. 위에 나온 8개 파일만 추가됐는지 확인합니다. `.venv`, `.env`, 토큰이나 로그인 정보가 들어간 파일은 올리면 안 됩니다. 이어서 실행합니다.

```powershell
git commit -m "Add daily Spotify playlist"
git remote add origin https://github.com/YOUR_GITHUB_ID/spotify-weekly.git
git push -u origin main
```

4. GitHub 로그인 창이 열리면 승인합니다. Git에 이름과 이메일이 설정되지 않았다는 오류가 뜨면 아래 두 줄을 실제 정보로 수정해 실행한 뒤 실패한 `git commit`부터 재개합니다. GitHub 이메일 공개를 원하지 않으면 GitHub의 이메일 설정에 나온 noreply 주소를 쓰세요.

```powershell
git config user.name "YOUR_GITHUB_ID"
git config user.email "YOUR_GITHUB_EMAIL"
```

5. 저장소의 **Code** 탭 루트에 `.github` 폴더와 Python 파일들이 함께 있어야 합니다. ZIP 파일 자체를 올리거나 프로젝트를 한 폴더 더 감싸서 올리면 예약 작업을 찾지 못합니다. 이후 코드 변경 사항은 검토한 뒤 올리세요. 워크플로를 바꿀 수 있는 사람은 실행할 때 비밀값에도 접근할 수 있습니다.

## 5. GitHub Secrets 5개 등록하기

저장소의 **Settings → Secrets and variables → Actions → Secrets → New repository secret**에서 아래 이름과 값을 한 개씩 등록합니다. 이름은 대소문자를 지키고 값에 따옴표나 `이름=`을 붙이지 마세요. [GitHub 공식 안내](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)

| Name | Secret에 넣을 값 |
|---|---|
| `SPOTIFY_CLIENT_ID` | 1단계의 Client ID |
| `SPOTIFY_CLIENT_SECRET` | 1단계의 Client Secret |
| `SPOTIFY_REFRESH_TOKEN` | 3단계에서 출력된 긴 토큰 한 줄 |
| `SPOTIFY_PLAYLIST_ID` | 2단계의 22자리 ID |
| `MB_USER_AGENT` | `WeeklyRandomPlaylist/1.0 (me@example.com)`에서 예시 이메일을 본인의 실제 연락 가능한 이메일이나 URL로 교체한 값 |

MusicBrainz에 전달할 User-Agent는 영문 ASCII 문자로 작성합니다. 이 값은 MusicBrainz 서버에 전송됩니다. Spotify 토큰이나 비밀번호를 넣지 마세요. 별도의 MusicBrainz API 키는 필요 없습니다.

## 6. 선곡 조건 바꾸기

**Settings → Secrets and variables → Actions → Variables → New repository variable**에서 변경할 값만 추가합니다. 처음에는 모두 비워 두어도 됩니다. 설정값은 숫자만 입력합니다.

| 변수 | 기본값 | 의미 |
|---|---:|---|
| `TARGET_TRACK_COUNT` | 30 | 목표 곡 수, 1~10000 |
| `YEAR_MIN` | 1970 | 검색 시작 연도, 포함 |
| `YEAR_MAX` | 실행 시 한국 연도 | 검색 종료 연도, 포함 |
| `MIN_DURATION_MS` | 45000 | 45초 미만 제외. 1분이면 60000 |
| `MIN_POPULARITY` | 0 | 0~100. 응답에 값이 있을 때만 적용 |
| `MIN_FOLLOWERS` | 0 | 0이면 아티스트 추가 조회 생략. 양수면 팔로워 정보가 있을 때만 적용 |
| `MAX_BATCHES` | 200과 목표 곡 수 × 20 중 큰 값 | 최대 검색 배치 수. 목표 곡 수 이상으로 입력. 3단계 폴백까지 0건인 빈 버킷은 별도 상한까지 차감하지 않음 |

개인 취향에 따른 제한을 두지 않으려면 인기도와 팔로워 기준을 0으로 유지합니다. 1970년 이전 곡까지 포함하려면 `YEAR_MIN`을 낮추세요. 오래된 시대에는 ISRC와 정식 발매 DB가 드물어 더 오래 걸릴 수 있습니다.

## 7. 수동 테스트와 첫 실제 갱신

1. 저장소의 **Actions → Daily Spotify Playlist → Run workflow**를 선택하고 `main` 브랜치를 지정합니다. 처음에는 **선곡만 테스트하고 Spotify에 쓰지 않기**를 체크한 상태로 실행합니다. [수동 실행 공식 안내](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
2. 실행 항목에서 **refresh → Select and update**를 엽니다. `DRY_RUN 완료`와 목표 곡 수를 확인하세요. 이 단계에서 목록이 비어 있는 것이 정상입니다. 시간을 줄이려면 테스트 전에 `TARGET_TRACK_COUNT`를 3으로 설정해도 됩니다.
3. 실사용 곡 수를 확인합니다. 3으로 시험했다면 해당 변수를 삭제하거나 30으로 변경하세요. **Run workflow**에서 이번에는 **체크를 해제**하고 다시 실행합니다. 선곡은 매번 새로 하므로 시험 결과와 다를 수 있습니다.
4. Spotify에서 같은 전용 목록을 다시 열어 실제 곡 수, 중복 여부, 설명의 한국 날짜를 확인합니다. 예시로 `완전 랜덤 플레이리스트 · 최근 갱신 2026-12-14 (KST) · 30곡 · MusicBrainz 정식 발매 및 AI 태그 필터 적용`처럼 표시됩니다.
5. 예약 실행은 하루 3회 보완 구조입니다. `17 0 * * *`(09:17 KST, 1차), `17 3 * * *`(12:17 KST), `17 6 * * *`(15:17 KST)에 실행되며, 오늘(KST) 날짜가 이미 `docs/data/archive.json`에 기록돼 있으면 선곡·갱신 없이 즉시 정상 종료합니다(멱등성 가드). 따라서 1차가 실패한 날에만 2·3차가 실제로 다시 추첨합니다. 같은 날 강제로 다시 추첨하려면 **Run workflow**에서 **오늘 기록이 이미 있어도 강제로 다시 추첨**(`force_refresh` → `FORCE_REFRESH=true`)을 켭니다. `DRY_RUN`과 아카이브 동기화 실행은 가드 대상이 아닙니다. 기본 브랜치의 워크플로가 활성화돼 있어야 하며, 예약 실행은 지연될 수 있습니다. [GitHub 예약 실행 안내](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
6. 일시 중단하려면 **Actions → Daily Spotify Playlist → ⋯ → Disable workflow**를 누릅니다. 완전히 중단하려면 저장소 Secrets를 삭제하고 [Spotify 앱 관리](https://www.spotify.com/account/apps/)에서 권한을 해제합니다. 이미 만든 목록은 Spotify에 남습니다.

## 인증을 유지하는 방법

Spotify의 [Refresh Tokens 문서](https://developer.spotify.com/personal/documentation/web-api/concepts/refresh-tokens)에 따르면 사용자 승인으로 받은 refresh token은 승인일로부터 **180일** 동안 유효합니다. 매일 실행해도 이 기한이 늘어나지 않습니다. 만료 전에 3단계의 토큰 발급 명령을 다시 실행하고 기존 `SPOTIFY_REFRESH_TOKEN` Secret 값만 교체하세요.

실행 중 Spotify가 새 refresh token을 돌려주면 코드는 해당 실행에서 새 값을 사용하고 Actions에 경고를 표시합니다. 이 구성은 GitHub Secrets 쓰기 권한을 요청하지 않습니다. 이전 토큰이 무효가 될 수 있으므로 교체 경고를 받으면 다음 실행 전에 PC에서 다시 인증하세요. 토큰이나 비밀키가 로그에 노출되면 권한을 취소한 뒤 재발급합니다.

## 코드가 선곡하고 교체하는 방식

1. 영어, 숫자, 한글, 히라가나, 한자, 유럽 악센트 문자, 키릴 문자, 아랍어 중 문자군을 무작위로 뽑습니다. 문자와 연도를 조합해 [Spotify 검색](https://developer.spotify.com/personal/documentation/web-api/reference/search)을 호출합니다. `limit=10`, 첫 `offset=0`입니다.
2. `total=0`이면 다음 배치로 넘어갑니다. 결과가 있으면 0부터 `max(0, min(total - 10, 990))`까지 무작위로 골라 두 번째 요청을 합니다. 10개 이하면 두 번째도 0입니다. 결과를 섞어서 통과한 곡을 배치당 최대 한 곡만 채택합니다.
3. 길이, 재생 가능 여부, 선택 기준을 검사합니다. 검색 결과에서 ISRC가 빠졌으면 [트랙 상세](https://developer.spotify.com/personal/documentation/web-api/reference/get-track)를 조회합니다. 끝까지 ISRC를 확인하지 못한 곡은 제외합니다. 인기도와 팔로워 수 누락은 허용합니다.
4. [MusicBrainz API](https://musicbrainz.org/doc/MusicBrainz_API)에 `/ws/2/isrc/{isrc}?fmt=json&inc=artist-credits+releases+tags`를 요청합니다. 발매 목록 또는 태그가 누락되면 `/ws/2/recording/{mbid}`를 추가 조회합니다. 최소 한 건의 [Official 발매](https://musicbrainz.org/doc/Release#Status)가 있어야 합니다. 응답에 포함된 태그에서 AI, AI-generated, AI music, Suno, Udio 등의 표현이 확인되면 제외합니다. MusicBrainz 요청 사이는 1.15초 이상이며 503은 대기 후 재시도합니다.
5. Spotify 트랙 ID, 연결된 원본 ID, ISRC, MusicBrainz 녹음 ID와 메인 아티스트 ID·정규화한 이름으로 중복을 차단합니다. 동명이인은 보수적으로 한 명만 채택합니다. 다른 코드로 발매된 커버나 다른 녹음까지 모두 같은 작품으로 판별할 수는 없습니다.
6. 목표가 채워져야 저장합니다. 기존 목록을 메모리에 읽고 선곡 도중 다른 수정이 있었는지 점검합니다. 처음 최대 100곡은 [PUT /items](https://developer.spotify.com/personal/documentation/web-api/reference/reorder-or-replace-playlists-items), 남은 곡은 100곡씩 [POST /items](https://developer.spotify.com/personal/documentation/web-api/reference/add-items-to-playlist)로 넣습니다. 실제 목록과 순서를 다시 읽고 [설명만 변경](https://developer.spotify.com/personal/documentation/web-api/reference/change-playlist-details)한 뒤 결과를 확인합니다.
7. Spotify 429는 `Retry-After`를 존중합니다. 타임아웃이나 서버 오류로 POST 처리가 불분명하면 같은 곡을 다시 추가하지 않습니다. 일부만 교체됐으면 당초 곡 목록과 설명 복구를 시도합니다. 네트워크 장애, 외부 편집, 실행 강제 종료 등으로 복구가 실패할 수 있습니다. 등록 시각 등의 원래 이력은 복원되지 않습니다. 갱신 중 직접 편집하지 마세요.

## 오류가 났을 때

| 증상 | 확인할 사항 |
|---|---|
| `py` 또는 `git`을 찾을 수 없음 | 설치 후 새 PowerShell 창을 열고 프로젝트 폴더에서 실행합니다. |
| `INVALID_CLIENT` 또는 Redirect URI 오류 | 앱 ID와 Secret이 같은 앱에서 나온 값인지, URI가 정확히 일치하는지 확인합니다. |
| 8888 포트 오류 | 먼저 실행한 토큰 발급 창이 있으면 종료하고 한 번만 실행하세요. |
| 401 또는 `invalid_grant` | 3단계에서 다시 발급한 값으로 Secret을 교체합니다. |
| 403 또는 404 | Premium 유지 여부, 앱에 로그인한 계정, 직접 만든 전용 목록의 ID와 재생목록 권한을 확인합니다. |
| 429 또는 503 | MusicBrainz는 짧은 재시도 2회 뒤 15·30·50·75초 쿨다운, Spotify는 10·20·40·60초 쿨다운 후 계속합니다. Spotify `Retry-After`가 30분을 넘으면 기존 목록을 유지한 채 종료하고 다음 보완 예약 실행이 다시 시도합니다. |
| 목표 미달 | `MAX_BATCHES`를 늘리거나 연도 범위를 넓힙니다. 엄격한 보조 기준은 0으로 낮출 수 있습니다. 기존 목록은 유지합니다. |
| Actions 탭에 실행 버튼이 없음 | 저장소 기본 브랜치의 `.github/workflows/weekly_playlist.yml` 경로와 Actions 활성화 상태를 확인합니다. |
| 실행 성공인데 빈 목록 | 수동 실행에서 쓰기 생략 체크를 해제했는지 확인합니다. |

막히면 **몇 단계인지, 실패한 작업 이름, 마지막 오류 문구**만 보내 주세요. Client Secret, refresh token, access token, 브라우저 인증 주소와 콜백 주소의 code 값은 반드시 가리세요.
