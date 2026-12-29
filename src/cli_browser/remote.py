import os
import re
from hmac import compare_digest
from urllib.parse import urlsplit

from .page import http_url


def _token() -> str:
    token = os.getenv("CLI_BROWSER_REMOTE_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{32,}", token):
        raise ValueError("Set CLI_BROWSER_REMOTE_TOKEN to a private ASCII token of at least 32 characters.")
    return token


def serve_http(server, port: int) -> None:
    import uvicorn
    from starlette.responses import PlainTextResponse

    if not 1 <= port <= 65535:
        raise ValueError("MCP HTTP port must be between 1 and 65535.")
    expected = f"Bearer {_token()}".encode("ascii")
    app = server.streamable_http_app()

    async def authenticated(scope, receive, send):
        if scope["type"] == "http":
            authorization = [value for name, value in scope["headers"] if name == b"authorization"]
            if len(authorization) != 1 or not compare_digest(authorization[0], expected):
                denied = PlainTextResponse("Unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"})
                await denied(scope, receive, send)
                return
        await app(scope, receive, send)

    uvicorn.run(authenticated, host="127.0.0.1", port=port, proxy_headers=False, lifespan="on")


async def remote_call(url: str, tool: str | None = None, arguments: dict | None = None) -> dict:
    try:
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
    except ImportError as exc:
        raise ValueError('Install the MCP client with pip install -e ".[mcp]".') from exc

    url = http_url(url)
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("Connect through HTTPS or a localhost tunnel.")
    if arguments is not None and not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be a JSON object.")

    def client_factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, follow_redirects=False, trust_env=False)

    try:
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {_token()}"},
                                         httpx_client_factory=client_factory) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                if tool is None:
                    result = await session.list_tools()
                    return result.model_dump(mode="json", exclude_none=True)
                result = await session.call_tool(tool, arguments or {})
                return result.model_dump(mode="json", exclude_none=True)
    except ExceptionGroup as exc:
        error = exc.exceptions[0]
        while isinstance(error, ExceptionGroup):
            error = error.exceptions[0]
        raise ValueError(f"Remote MCP request failed. {error}") from exc
