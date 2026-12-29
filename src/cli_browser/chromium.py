from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from .page import http_url
from .profiles import origin

_ACTIONS = (
    "open", "tabs", "focus", "close_tab", "snapshot", "select", "click", "fill", "press", "choose",
    "wait", "evaluate", "back", "forward", "reload", "screenshot", "upload", "download", "save_storage", "login", "otp",
)


class ChromiumError(ValueError):
    pass


class Chromium:
    """Start Playwright and Chromium only when the first browser action needs them."""

    def __init__(
        self, profile_dir: Path | None = None, storage_state: Path | None = None,
        file_path: Callable[[str], Path] = Path, *, vault: bool = False,
    ):
        if profile_dir is not None and storage_state is not None:
            raise ChromiumError("Choose either a dedicated Chromium profile or a storage state file.")
        self.profile_dir = profile_dir
        self.storage_state = storage_state
        self.file_path = file_path
        self.vault = vault
        self._resources = AsyncExitStack()
        self._context = None
        self._tabs: dict[str, Any] = {}
        self._next_tab = 1
        self._active: str | None = None

    async def __aenter__(self) -> Chromium:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        try:
            await self._resources.aclose()
        finally:
            self._context = None
            self._tabs.clear()
            self._active = None

    async def _start(self) -> None:
        if self._context is not None:
            return
        try:
            from playwright.async_api import Error, async_playwright
        except ModuleNotFoundError as exc:
            if exc.name != "playwright":
                raise
            raise ChromiumError('Install optional Chromium support with pip install -e ".[chromium]".') from exc

        installed = Path.cwd() / ".playwright"
        if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ and any(installed.glob("chromium_headless_shell-*")):
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(installed)

        async with AsyncExitStack() as resources:
            playwright = await resources.enter_async_context(async_playwright())
            try:
                if self.profile_dir is not None:
                    profile = self.profile_dir.expanduser().resolve()
                    self._context = await playwright.chromium.launch_persistent_context(str(profile), headless=True)
                else:
                    browser = await playwright.chromium.launch(headless=True)
                    resources.push_async_callback(browser.close)
                    state = str(self.storage_state.expanduser()) if self.storage_state is not None else None
                    self._context = await browser.new_context(storage_state=state)
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    raise ChromiumError("Install Chromium with python -m playwright install --only-shell chromium.") from exc
                raise ChromiumError(f"Chromium startup failed. {exc}") from exc
            resources.push_async_callback(self._context.close)
            self._context.set_default_timeout(15000)
            self._context.on("page", self._register)
            for page in self._context.pages:
                self._register(page)
            self._resources = resources.pop_all()

    def _register(self, page) -> str:
        for tab, existing in self._tabs.items():
            if existing is page:
                return tab
        tab = f"t{self._next_tab}"
        self._next_tab += 1
        self._tabs[tab] = page
        self._active = self._active or tab
        page.on("close", lambda _: self._forget(tab))
        return tab

    def _forget(self, tab: str) -> None:
        self._tabs.pop(tab, None)
        if self._active == tab:
            self._active = next(iter(self._tabs), None)

    def _page(self, tab: str | None):
        page = self._tabs.get(tab or self._active or "")
        if page is None:
            raise ChromiumError("Open a Chromium tab first or choose an existing tab ID.")
        return page

    async def step(self, command: dict) -> dict:
        if not isinstance(command, dict) or command.get("action") not in _ACTIONS:
            raise ChromiumError(f"Choose a Chromium action from {', '.join(_ACTIONS)}.")
        name = command["action"]
        if name == "tabs" and self._context is None:
            return {"tabs": [], "active": None}
        await self._start()
        from playwright.async_api import Error

        operation = getattr(self, f"_do_{name}")
        try:
            return await operation(**{key: value for key, value in command.items() if key != "action"})
        except TypeError as exc:
            raise ChromiumError(f"Invalid arguments for Chromium {name}. {exc}") from exc
        except Error as exc:
            raise ChromiumError(f"Chromium {name} failed. {exc}") from exc

    async def _do_open(self, url: str, tab: str | None = None) -> dict:
        url = http_url(url)
        page = await self._context.new_page() if tab is None else self._page(tab)
        self._active = self._register(page)
        response = await page.goto(url, wait_until="domcontentloaded")
        return {"tab": self._active, "url": page.url, "status": response.status if response else None,
                "title": await page.title()}

    async def _do_tabs(self) -> dict:
        return {"tabs": [{"tab": tab, "url": page.url, "title": await page.title()}
                         for tab, page in list(self._tabs.items()) if not page.is_closed()], "active": self._active}

    async def _do_focus(self, tab: str) -> dict:
        page = self._page(tab)
        self._active = tab
        return {"tab": tab, "url": page.url}

    async def _do_close_tab(self, tab: str | None = None) -> dict:
        await self._page(tab).close()
        return {"active": self._active}

    async def _do_snapshot(self, tab: str | None = None, selector: str = "body", aria: bool = False,
                           offset: int = 0, limit: int = 8000) -> dict:
        if offset < 0 or not 1 <= limit <= 24000:
            raise ChromiumError("Snapshot needs a non-negative offset and a limit from 1 to 24000.")
        page = self._page(tab)
        locator = page.locator(selector)
        content = await locator.aria_snapshot() if aria else await locator.inner_text()
        end = offset + limit
        return {"url": page.url, "title": await page.title(), "text": content[offset:end],
                "next_offset": end if end < len(content) else None}

    async def _do_select(self, selector: str, attribute: str | None = None, tab: str | None = None,
                         offset: int = 0, limit: int = 20) -> dict:
        if offset < 0 or not 1 <= limit <= 100:
            raise ChromiumError("Select needs a non-negative offset and a limit from 1 to 100.")
        page = self._page(tab)
        return await page.locator(selector).evaluate_all(
            """(nodes, {attribute, offset, limit}) => ({
                elements: nodes.slice(offset, offset + limit).map(node => {
                    const value = attribute ? node.getAttribute(attribute) : node.textContent.trim();
                    return {tag: node.localName, value: value?.slice(0, 2000) ?? null,
                            truncated: value !== null && value.length > 2000};
                }), next_offset: offset + limit < nodes.length ? offset + limit : null
            })""", {"attribute": attribute, "offset": offset, "limit": limit},
        )

    async def _do_click(self, selector: str, tab: str | None = None) -> dict:
        page = self._page(tab)
        await page.locator(selector).click()
        return {"url": page.url}

    async def _do_fill(self, selector: str, value: str, tab: str | None = None) -> dict:
        await self._page(tab).locator(selector).fill(value)
        return {"filled": True}

    async def _do_press(self, selector: str, key: str, tab: str | None = None) -> dict:
        await self._page(tab).locator(selector).press(key)
        return {"pressed": True}

    async def _do_choose(self, selector: str, value: str | list[str], tab: str | None = None) -> dict:
        values = await self._page(tab).locator(selector).select_option(value)
        return {"selected": values}

    async def _do_wait(self, selector: str, state: str = "visible", tab: str | None = None) -> dict:
        if state not in {"visible", "hidden", "attached", "detached"}:
            raise ChromiumError("Choose a wait state of visible, hidden, attached, or detached.")
        await self._page(tab).locator(selector).wait_for(state=state)
        return {"state": state}

    async def _do_evaluate(self, script: str, argument=None, tab: str | None = None) -> dict:
        result = await self._page(tab).evaluate(script, argument)
        encoded = json.dumps(result, default=str)
        if len(encoded) > 48000:
            raise ChromiumError("JavaScript returned more than 48000 characters. Return a smaller slice.")
        return {"value": json.loads(encoded)}

    async def _do_back(self, tab: str | None = None) -> dict:
        page = self._page(tab)
        await page.go_back(wait_until="domcontentloaded")
        return {"url": page.url}

    async def _do_forward(self, tab: str | None = None) -> dict:
        page = self._page(tab)
        await page.go_forward(wait_until="domcontentloaded")
        return {"url": page.url}

    async def _do_reload(self, tab: str | None = None) -> dict:
        page = self._page(tab)
        response = await page.reload(wait_until="domcontentloaded")
        return {"url": page.url, "status": response.status if response else None}

    async def capture(self, tab: str | None = None, full_page: bool = False, selector: str | None = None) -> bytes:
        page = self._page(tab)
        if selector:
            return await page.locator(selector).screenshot(type="png")
        return await page.screenshot(type="png", full_page=full_page)

    async def _do_screenshot(self, output: str, tab: str | None = None, full_page: bool = False,
                             selector: str | None = None) -> dict:
        path = self.file_path(output)
        data = await self.capture(tab, full_page, selector)
        with path.open("xb") as file:
            file.write(data)
        return {"path": str(path.absolute()), "bytes": len(data)}

    async def _do_upload(self, selector: str, paths: list[str], tab: str | None = None) -> dict:
        files = [self.file_path(path).resolve(strict=True) for path in paths]
        if any(not file.is_file() for file in files):
            raise ChromiumError("Upload paths must be files.")
        await self._page(tab).locator(selector).set_input_files(files)
        return {"files": len(files)}

    async def _do_download(self, selector: str, output: str, tab: str | None = None) -> dict:
        from shutil import copyfileobj

        page = self._page(tab)
        path = self.file_path(output)
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Download destination already exists. {path}")
        async with page.expect_download() as event:
            await page.locator(selector).click()
        download = await event.value
        source = await download.path()
        with source.open("rb") as received, path.open("xb") as file:
            try:
                copyfileobj(received, file)
            except BaseException:
                file.close()
                path.unlink(missing_ok=True)
                raise
        return {"path": str(path.absolute()), "bytes": path.stat().st_size}

    async def _do_save_storage(self, output: str) -> dict:
        path = self.file_path(output)
        state = await self._context.storage_state()
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as file:
            json.dump(state, file, ensure_ascii=False)
        return {"path": str(path.absolute())}

    async def _do_login(
        self, label: str, username_selector: str, password_selector: str, submit_selector: str, tab: str | None = None,
    ) -> dict:
        from .vault import read_login

        def fields(url):
            username, password = read_login(url, label)
            return [(username_selector, username, False), (password_selector, password, True)]

        return await self._saved_form(tab, submit_selector, fields)

    async def _do_otp(self, label: str, code_selector: str, submit_selector: str, tab: str | None = None) -> dict:
        from .otp import read_code

        return await self._saved_form(tab, submit_selector, lambda url: [(code_selector, read_code(url, label)["code"], True)])

    async def _saved_form(self, tab: str | None, submit_selector: str, fields: Callable) -> dict:
        if not self.vault:
            raise ChromiumError("Enable the optional vault to use saved credentials in Chromium.")
        from playwright.async_api import Error

        page = self._page(tab)
        source = origin(http_url(page.url))
        secrets = []
        try:
            if origin(page.url) != source:
                raise ChromiumError("The page changed origin before login.")
            # Validate selectors and origin at fill time, including a navigation during field lookup.
            expected_origin = await page.locator(submit_selector).evaluate("""el => {
                const current = el.ownerDocument.defaultView.location.origin;
                const action = el.getAttribute('formaction') ?? (el.form ?? el.closest('form'))?.action;
                if (action && new URL(action, el.ownerDocument.baseURI).origin !== current) {
                    throw Error('Form destination is outside the saved origin');
                }
                return current;
            }""")
            if origin(expected_origin) != source:
                raise ChromiumError("The page changed origin before login.")
            for selector, value, secret in await asyncio.to_thread(fields, expected_origin):
                field = page.locator(selector)
                if secret:
                    secrets.append(field)
                await field.evaluate("""(el, {value, expected}) => {
                    if (el.ownerDocument.defaultView.location.origin !== expected) throw Error('Origin changed');
                    if (!(el instanceof HTMLInputElement)) throw Error('Expected an input');
                    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, value);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                }""", {"value": value, "expected": expected_origin})
            await page.locator(submit_selector).evaluate("""(el, expected) => {
                if (el.ownerDocument.defaultView.location.origin !== expected) throw Error('Origin changed');
                const form = el.form ?? el.closest('form');
                const action = el.getAttribute('formaction') ?? form?.action;
                if (action && new URL(action, el.ownerDocument.baseURI).origin !== expected) {
                    throw Error('Form destination is outside the saved origin');
                }
                el.click();
            }""", expected_origin)
        except Error:
            raise ChromiumError("The saved credentials could not be submitted. Check the tab and form selectors.") from None
        finally:
            for field in secrets:
                try:
                    if origin(page.url) == source:
                        await field.evaluate("el => { el.value = ''; }", timeout=500)
                except Error:
                    pass
        return {"submitted": True, "url": page.url}


async def run_script(runtime: Chromium, steps: list[dict]) -> dict:
    if not isinstance(steps, list) or not 1 <= len(steps) <= 100:
        raise ChromiumError("Supply a JSON array with 1 to 100 Chromium actions.")
    return {"results": [await runtime.step(step) for step in steps]}


async def chromium_cli(
    profile_dir: Path | None, storage_state: Path | None, script: Path | None, repl: bool, vault: bool = False,
) -> int:
    async with Chromium(profile_dir, storage_state, vault=vault) as runtime:
        if repl:
            while line := await asyncio.to_thread(sys.stdin.readline):
                try:
                    result = {"result": await runtime.step(json.loads(line))}
                except (ValueError, OSError) as exc:
                    result = {"error": str(exc)}
                print(json.dumps(result, ensure_ascii=True), flush=True)
            return 0
        raw = script.read_text(encoding="utf-8-sig") if script else sys.stdin.buffer.read().decode("utf-8-sig")
        print(json.dumps(await run_script(runtime, json.loads(raw)), ensure_ascii=True))
    return 0
