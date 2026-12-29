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
```

`open`과 `click`의 응답에는 최종 URL, HTTP 상태, 본문, 현재 페이지의 링크 ID가 들어갑니다. JSON의 `next_text_offset`이나 `next_link_offset`에 값이 있으면 해당 값을 `snapshot --text-offset` 또는 `snapshot --link-offset`에 넘겨 이어서 읽을 수 있습니다.

CLI는 작업 디렉터리의 `.cli-browser.sqlite3`에 쿠키와 최근 방문 페이지를 저장합니다. 여러 작업을 독립적으로 탐색하려면 각 호출에 `--session 작업이름.sqlite3`을 지정합니다. `reset`은 선택된 세션을 초기화합니다.

## LLM에 연결

셸 도구를 쓰는 LLM은 위 CLI 명령에 `--json`을 붙여 호출할 수 있습니다. MCP 클라이언트에서는 동일한 `open`, `snapshot`, `click`, `find`, `back`, `reset` 도구를 stdio로 호출합니다. Codex 등록 예시는 아래와 같습니다.

```powershell
codex mcp add cli-browser -- $browser mcp
```

다른 MCP 클라이언트에서도 `command`를 실행 파일의 절대 경로로, `args`를 `["mcp"]`로 설정하면 됩니다. MCP 세션의 쿠키와 방문 기록은 MCP 프로세스가 살아 있는 동안 메모리에 유지됩니다.

## 지원 범위

현재 버전은 GET 요청으로 서버가 돌려준 HTML, 일반 텍스트, JSON, XML을 처리합니다.
