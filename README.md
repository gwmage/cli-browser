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

## 지원 범위

서버가 반환한 HTML, 일반 텍스트, JSON, XML을 처리합니다. 페이지가 JavaScript 실행 뒤에 데이터를 받는 경우, 접근 권한이 있는 서비스 API를 `request` 또는 `crawl`에서 호출할 수 있습니다. Threads의 게시 및 프로필 조회는 해당 권한이 있는 Threads API 토큰을 사용합니다. [Meta Threads API 문서](https://www.postman.com/meta/threads/documentation/dht3nzz/threads-api)

## 테스트

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
