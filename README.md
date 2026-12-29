# cli-browser

터미널과 LLM 도구에서 쓰는 HTTP 브라우저입니다. CLI 프로세스에서 `curl_cffi`로 페이지를 요청하고, HTML에서 추출한 본문과 링크를 텍스트나 JSON으로 반환합니다.

## 설치

Python 3.11 이상이 필요합니다. 다음은 PowerShell 기준입니다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[mcp]"
$browser = (Resolve-Path .\.venv\Scripts\cli-browser.exe).Path
```

CLI만 쓰려면 설치 명령의 `".[mcp]"` 자리에 `.`을 넣습니다.

## 터미널에서 탐색

```powershell
& $browser open https://www.iana.org/domains/reserved
& $browser --json snapshot
& $browser find "example"
& $browser click l1
& $browser back
& $browser forward
& $browser reload
```

`open`과 `click`의 응답에는 최종 URL, HTTP 상태, 본문, 현재 페이지의 링크 ID가 들어갑니다. JSON의 `next_text_offset`이나 `next_link_offset`에 값이 있으면 해당 값을 `snapshot --text-offset` 또는 `snapshot --link-offset`에 넘겨 이어서 읽을 수 있습니다.

`back`과 `forward`는 저장된 페이지를 읽고, `reload`는 현재 URL을 GET으로 다시 요청합니다. CLI는 작업 디렉터리의 `.cli-browser.sqlite3`에 쿠키와 탐색 이력을 저장합니다. 여러 작업을 독립적으로 탐색하려면 각 호출에 `--session 작업이름.sqlite3`을 지정합니다. `reset`은 선택된 세션을 초기화합니다.

## 브라우저 프로필과 요청 헤더

`profiles`를 실행하면 설치된 `curl_cffi`의 프리셋을 볼 수 있습니다. `--profile`로 `chrome`, `firefox`, `safari`, `chrome-android`, `safari-ios`, `plain` 중 하나를 선택합니다. 기본값은 `chrome`입니다. 브라우저 프리셋은 해당 브라우저의 네트워크 설정과 기본 헤더를 적용합니다.

```powershell
& $browser profiles
& $browser --profile firefox -H 'Accept-Language: ko-KR,ko;q=0.9' -H 'X-Client: cli-browser' open https://example.com
& $browser --profile chrome-android -H 'Accept:' -H 'X-Empty;' open https://example.com
& $browser --profile safari --no-default-headers -H 'User-Agent: my-client/1.0' open https://example.com
```

`-H '이름: 값'`은 요청 헤더를 추가하거나 같은 이름의 헤더를 덮어씁니다. 여러 헤더를 지정할 때는 `-H`를 반복합니다. `-H '이름:'`은 헤더를 제거하고, `-H '이름;'`은 빈 값을 보냅니다. `--no-default-headers`는 프리셋의 네트워크 설정을 유지하면서 프리셋 헤더를 끕니다. [libcurl 헤더 형식](https://curl.se/libcurl/c/CURLOPT_HTTPHEADER.html)

CLI의 헤더 옵션은 해당 호출의 최초 요청과 같은 출처의 리다이렉트에 적용됩니다. `--header-origin https://example.com`을 지정하면 그 출처의 요청에만 적용됩니다. `Host`를 직접 지정한 요청은 별도의 쿠키 저장소를 사용합니다.

## 구조화된 페이지와 크롤링

`select`는 현재 문서에서 CSS 선택자에 맞는 요소의 텍스트나 속성을 반환합니다. `crawl`은 같은 출처의 링크를 깊이순으로 따라가며 페이지마다 본문이나 선택한 요소를 수집합니다. 시작 페이지의 깊이는 0입니다.

```powershell
& $browser --json select 'main h1'
& $browser --json select 'main a' --attribute href
& $browser --json crawl https://www.iana.org/domains/reserved --selector 'main h1' --link-selector 'main a' --max-pages 5 --max-depth 1
```

다음 페이지 URL이 JSON 안에 들어 있는 API는 `--next-field paging.next`처럼 지정합니다. `--max-pages`와 `--max-depth`로 범위를 정할 수 있고, 크롤링 결과에는 페이지별 상태 코드와 요청 오류가 들어갑니다.

`select`와 `json-value`는 `--offset`과 `--limit`으로 결과를 나눠 읽을 수 있습니다. `json-value`에서 포인터를 생략하면 JSON 응답의 루트를 읽습니다.

```powershell
& $browser --json select 'main a' --attribute href --offset 20 --limit 20
& $browser --json request GET https://api.example.test/posts --param 'limit=5' --auth
& $browser --json json-value '/data/0/id'
```

## 폼 제출과 API 요청

`forms`로 현재 페이지의 폼과 필드, 버튼 참조를 확인합니다. `submit`은 URL 인코딩 또는 multipart HTML 폼을 제출하며, 서버에서 제공한 숨은 필드와 세션 쿠키를 함께 사용합니다. 반복 필드는 `--field`를 여러 번 지정할 수 있습니다.

```powershell
& $browser --json forms
& $browser --json submit f1 --field 'title=Hello' --field 'body=First post' --submitter b1
```

`request`는 `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`를 지원합니다. 기본 본문 형식은 JSON이며, `--form`을 붙이면 JSON 객체를 URL 인코딩된 폼으로 보냅니다. `--auth`는 `CLI_BROWSER_API_TOKEN` 환경 변수의 Bearer 토큰을 `CLI_BROWSER_API_ORIGIN`에 지정한 출처에 전송합니다.

```powershell
& $browser --json request POST https://api.example.test/posts --data-file post.json --auth
& $browser --json request GET https://api.example.test/posts/123 --auth
& $browser --json request PATCH https://api.example.test/posts/123 --data-file changes.json --auth
& $browser --json request DELETE https://api.example.test/posts/123 --auth
```

## 파일 업로드와 다운로드

`submit`과 `request`의 `--file '필드=경로'` 옵션은 파일을 multipart로 첨부합니다. API 요청에 `--data-file`을 함께 지정하면 JSON 객체의 문자열과 문자열 목록을 multipart 텍스트 필드로 보냅니다. `download`는 받은 데이터를 지정한 새 파일에 저장합니다. 기본 크기 제한은 64 MiB이며 `--max-bytes`로 바꿀 수 있습니다.

```powershell
& $browser --json submit f1 --file 'photo=photo.png'
& $browser --json request POST https://api.example.test/posts --data-file post.json --file 'photo=photo.png' --auth
& $browser download https://api.example.test/exports/report.pdf --output report.pdf --auth
```

## LLM에 연결

셸 도구를 쓰는 LLM은 위 CLI 명령에 `--json`을 붙여 호출할 수 있습니다. MCP 클라이언트에서는 탐색, 크롤링, CSS 추출, 폼 제출, API 요청을 stdio 도구로 호출합니다. Codex 등록 예시는 아래와 같습니다.

```powershell
codex mcp add cli-browser -- $browser mcp
```

다른 MCP 클라이언트에서도 `command`를 실행 파일의 절대 경로로, `args`를 `["mcp"]`로 설정하면 됩니다. MCP 세션의 쿠키와 방문 기록은 MCP 프로세스가 살아 있는 동안 메모리에 유지됩니다.

MCP에서는 `profiles`로 프리셋을 확인하고 `configure`로 이후 요청의 프로필과 헤더를 한 번에 설정합니다. 사용자 지정 헤더를 설정할 때는 `header_origin`에 전송할 출처를 지정합니다. `configure`를 인자 없이 호출하면 기본 Chrome 설정이 적용됩니다.

```json
{"profile":"safari-ios","headers":["Accept-Language: ko-KR,ko;q=0.9"],"header_origin":"https://example.com"}
```

MCP에서 파일을 업로드하거나 내려받으려면 서버 프로세스의 `CLI_BROWSER_FILES_DIR`에 작업 폴더를 지정합니다. `request`와 `submit`의 `files`에는 `[ {"field":"photo","path":"photo.png"} ]` 형식으로 첨부파일을 넘깁니다. `download`의 `output`도 같은 폴더 기준의 상대 경로입니다.

## 선택형 headless Chromium

기본 탐색 명령은 `curl_cffi`를 계속 사용합니다. JavaScript 페이지와 탭 조작이 필요한 작업에서 `chromium` 명령, `mcp --chromium` 또는 `exec --chromium`을 지정합니다. 해당 프로세스가 첫 Chromium 작업을 받을 때 엔진이 시작되고, 기본 HTTP 명령에는 Chromium 설치가 필요 없습니다.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[mcp,chromium]"
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Get-Location) '.playwright'
.\.venv\Scripts\python.exe -m playwright install --only-shell chromium
```

```powershell
@'
[{"action":"open","url":"https://example.com"},{"action":"snapshot","aria":true},{"action":"screenshot","output":"example.png"}]
'@ | & $browser chromium

& $browser chromium --repl --profile-dir .cli-browser-work/my-browser
& $browser mcp --chromium --chromium-profile-dir .cli-browser-work/my-browser
```

`chromium --file steps.json`은 JSON 배열을 실행합니다. `--repl`은 탭을 유지하면서 JSON 객체를 한 줄씩 받아 실행합니다. `tabs`, `focus`, `close_tab`으로 탭을 관리하고 `click`, `fill`, `press`, `choose`, `wait`, `select`로 페이지를 조작합니다. `evaluate`는 현재 페이지에서 JavaScript를 실행하고, `upload`와 `download`는 렌더링된 페이지의 파일 컨트롤을 사용합니다. MCP에서는 `chromium_run`과 이미지 응답을 보내는 `chromium_screenshot`을 사용할 수 있습니다.

`--profile-dir`로 이 도구 전용 Chromium 프로필을 선택하면 로그인 상태를 후속 실행에서도 사용할 수 있습니다. `save_storage`와 `--storage-state`는 명시적으로 선택한 Playwright 저장 상태 파일을 사용합니다. [Playwright 브라우저 설치](https://playwright.dev/python/docs/browsers)

## 에이전트 작업, 메모리, 예약 실행

`exec`는 설정한 모델의 도구 호출을 실행하고 작업과 도구 결과를 로컬 작업 공간에 기록합니다. `session inspect`에서 진행 상태를 보고, `session steer`, `session stop`, `session resume`으로 작업에 개입할 수 있습니다. 기본 작업은 조회 도구에 접근하며, 제출이나 쓰기 요청이 필요한 작업에는 `--allow-write`를 붙입니다. `--instructions 작업방법.md`로 재사용할 지시를 붙일 수 있습니다.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[agent]"
# OPENAI_API_KEY와 사용할 OPENAI_MODEL을 셸 환경에 설정합니다.
& $browser exec 'IANA의 예약 도메인 문서를 열고 요점만 정리해'
& $browser session list
& $browser memory remember '리포트 형식' '검증한 링크와 상태 코드를 같이 적기'
& $browser memory search '리포트'
& $browser memory search '보고서에 출처를 남기는 규칙' --semantic
& $browser routine add iana-check 'IANA 예약 도메인 문서를 확인해' --every 60
& $browser routine watch
```

`routine watch`는 로컬 프로세스가 실행되는 동안 예정된 작업을 시작합니다. `routine run-due`는 한 번만 확인하고, `routine pause`와 `routine resume`으로 일정을 멈추거나 다시 시작합니다. 메모리는 기본으로 로컬 키워드 검색을 사용합니다. `--semantic`을 선택하면 쿼리와 아직 색인되지 않은 노트가 설정된 임베딩 API로 전송되고, 생성된 벡터는 작업 공간에 캐시됩니다. [OpenAI API 도구 호출](https://developers.openai.com/api/docs/guides/function-calling) · [임베딩 문서](https://developers.openai.com/api/docs/guides/embeddings)

## 로컬 자격 증명과 Windows 앱

`[vault]`를 설치하면 `vault set https://example.com work --username 이름`으로 운영체제 키링에 로그인 정보를 저장할 수 있습니다. `chromium --vault` 또는 `mcp --chromium --chromium-vault`에서 `login` 동작에 저장한 `label`, `username_selector`, `password_selector`, `submit_selector`를 전달합니다. 저장한 출처에서만 로그인 양식을 제출하며 응답에 비밀번호를 포함하지 않습니다.

Windows에서 `[desktop]`을 설치하면 `desktop --allow-app 실행파일경로 --file steps.json`으로 지정한 앱의 열린 창을 조작할 수 있습니다. `windows`로 창 핸들을 확인하고 `inspect`로 UI Automation 컨트롤을 확인합니다. `invoke`는 컨트롤을 실행하고 `set_text`는 텍스트 필드에 입력합니다. MCP에서도 `--desktop-app 실행파일경로`를 지정한 경우에만 `desktop_run`을 사용할 수 있습니다. [Windows UI Automation 연동](https://github.com/pywinauto/pywinauto) · [운영체제 키링](https://keyring.readthedocs.io/en/stable/)

macOS에서는 Accessibility 권한을 CLI를 실행하는 앱에 부여한 뒤 `--allow-bundle`로 허용할 앱의 번들 ID를 지정합니다. `windows`, `inspect`, `invoke`, `set_text` 동작을 사용합니다. MCP에서는 `--desktop-bundle`을 지정합니다. [Apple 접근성 권한 API](https://developer.apple.com/documentation/applicationservices/1460720-axisprocesstrusted)

```sh
printf '%s\n' '[{"action":"windows"}]' | cli-browser desktop --allow-bundle com.apple.TextEdit
cli-browser mcp --desktop-bundle com.apple.TextEdit
```

## 패스키와 TOTP

`[vault]`를 설치한 뒤 `otp set`으로 계정의 TOTP 설정 URI나 Base32 비밀을 등록할 수 있습니다. 입력은 단말에서 숨기고 비밀은 운영체제 키링에 저장합니다. `otp code`로 현재 코드와 남은 시간을 확인합니다. 선택형 Chromium의 Vault를 켠 경우 `otp` 동작에 `label`, `code_selector`, `submit_selector`를 넘기면 등록한 출처의 폼에 코드를 입력하고 제출합니다. [PyOTP 문서](https://pypi.org/project/PyOTP/)

```powershell
& $browser otp set https://example.com work
& $browser --json otp code https://example.com work
```

`passkey register`와 `passkey authenticate`는 사이트 서버가 발급한 WebAuthn 옵션 JSON을 사용합니다. Windows의 기본값은 시스템 WebAuthn이고, `--backend usb`를 지정하면 FIDO2 보안 키를 사용합니다. 생성된 응답 JSON은 원래 사이트 서버에 제출할 수 있습니다. 보안 키의 검색 가능한 자격 증명은 `passkey list`로 확인하고, 삭제하려면 `passkey remove`에 RP ID, 자격 증명 ID, `--confirm`을 지정합니다. [WebAuthn 클라이언트 문서](https://developers.yubico.com/python-fido2/API_Documentation/autoapi/fido2/client/index.html) · [보안 키 자격 증명 관리](https://developers.yubico.com/python-fido2/API_Documentation/autoapi/fido2/ctap2/credman/index.html)

```powershell
& $browser passkey devices
& $browser passkey register https://example.com --options registration-options.json --output registration-response.json
& $browser passkey authenticate https://example.com --options auth-options.json --output auth-response.json
```

## 기기 동기화

`[sync]`를 설치한 뒤 같은 `CLI_BROWSER_SYNC_KEY`를 사용할 기기마다 설정하고, 강한 ETag와 조건부 PUT을 지원하는 WebDAV 파일 주소를 사용합니다. 인증은 `CLI_BROWSER_SYNC_USER`와 `CLI_BROWSER_SYNC_PASSWORD` 또는 `CLI_BROWSER_SYNC_TOKEN`으로 설정합니다. 메모리와 루틴 정의는 암호화한 뒤 전송합니다. 가져온 루틴은 수신 기기에서 일시중지 상태로 등록되며, 기기마다 실행 여부를 설정할 수 있습니다.

```powershell
& $browser --json sync key
& $browser --json sync run https://dav.example.test/cli-browser.enc
```

`sync watch`는 실행 중인 CLI에서 주기적으로 동기화합니다. 같은 항목을 양쪽에서 다르게 편집한 경우 충돌 항목을 반환합니다. `--prefer local` 또는 `--prefer remote`로 충돌 항목에 적용할 쪽을 선택할 수 있습니다. [HTTP 조건부 요청](https://www.rfc-editor.org/rfc/rfc9110.html#name-conditional-requests)

## 메신저 연동

`[messengers,agent]`를 설치하고 `OPENAI_API_KEY`, `OPENAI_MODEL`, 해당 봇 자격 증명을 설정합니다. `/browser` 명령 뒤에 작업을 보내면 허용한 사용자와 대화방의 요청만 에이전트 작업으로 등록하고 결과를 돌려줍니다. 메신저에서 Chromium이나 쓰기 동작을 허용할 때는 다른 에이전트 명령과 같은 `--chromium`, `--allow-write`를 지정합니다.

| 서비스 | 환경 변수 | 봇 설정 |
| --- | --- | --- |
| Telegram | `CLI_BROWSER_TELEGRAM_TOKEN` | 봇의 `/browser` 메시지를 long polling으로 받습니다. |
| Slack | `CLI_BROWSER_SLACK_BOT_TOKEN`, `CLI_BROWSER_SLACK_APP_TOKEN` | Socket Mode와 `/browser` 슬래시 명령을 설정합니다. |
| Discord | `CLI_BROWSER_DISCORD_TOKEN` | 애플리케이션 명령을 허용한 뒤 `/browser`를 등록합니다. `--discord-guild`로 한 서버를 지정할 수 있습니다. |

```powershell
& $browser messenger telegram --allow-user 123456 --allow-channel=-100123456
& $browser messenger slack --allow-user U012345 --allow-channel C012345
& $browser messenger discord --allow-user 123456 --allow-channel 234567 --discord-guild 345678
```

[Telegram Bot API](https://core.telegram.org/bots/api) · [Slack Socket Mode](https://docs.slack.dev/tools/bolt-python/concepts/socket-mode/) · [Discord 애플리케이션 명령](https://discordpy.readthedocs.io/en/stable/interactions/api.html)

## 원격 MCP

`mcp --workspace-tools`를 지정하면 저장된 작업 실행·상태 확인·중단·재개와 메모리 검색을 MCP에 노출합니다. `mcp --http-port 8765`는 로컬 루프백 `http://127.0.0.1:8765/mcp`에서 Streamable HTTP를 제공합니다. `CLI_BROWSER_REMOTE_TOKEN`에 32자 이상의 비공개 토큰을 설정하고, 클라이언트에서 Bearer 인증을 사용합니다. 다른 컴퓨터에서는 SSH의 로컬 포트 포워딩으로 같은 호스트의 세션과 작업 공간을 제어할 수 있습니다. [MCP 전송 사양](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)

```powershell
& $browser --json remote http://127.0.0.1:8765/mcp
& $browser --json remote http://127.0.0.1:8765/mcp task_list
```

## 지원 범위

서버가 반환한 HTML, 일반 텍스트, JSON, XML을 처리합니다. 페이지가 JavaScript 실행 뒤에 데이터를 받는 경우, 접근 권한이 있는 서비스 API를 `request` 또는 `crawl`에서 호출할 수 있습니다. Threads의 게시 및 프로필 조회는 해당 권한이 있는 Threads API 토큰을 사용합니다. [Meta Threads API 문서](https://www.postman.com/meta/threads/documentation/dht3nzz/threads-api)

## 테스트

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

설치한 headless Chromium까지 검증하려면 같은 셸에서 `CLI_BROWSER_TEST_CHROMIUM=1`을 설정하고 테스트합니다.
