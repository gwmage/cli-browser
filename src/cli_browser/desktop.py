import json
import os
import sys
from pathlib import Path


class DesktopError(ValueError):
    pass


class WindowsDesktop:
    """UI Automation scoped to explicitly selected Windows executables."""

    def __init__(self, executables: list[Path]):
        if sys.platform != "win32":
            raise DesktopError("Desktop control currently uses Windows UI Automation.")
        if not executables:
            raise DesktopError("Specify at least one approved application executable.")
        try:
            import psutil
            from pywinauto import Desktop
        except ImportError as exc:
            raise DesktopError('Install Windows desktop control with pip install -e ".[desktop]".') from exc
        self._allowed = {os.path.normcase(str(path.expanduser().resolve(strict=True))) for path in executables}
        self._process = psutil.Process
        self._process_error = psutil.Error
        self._desktop = Desktop(backend="uia")

    def _executable(self, control) -> str | None:
        try:
            candidate = os.path.normcase(str(Path(self._process(control.process_id()).exe()).resolve()))
        except (OSError, self._process_error):
            return None
        return candidate if candidate in self._allowed else None

    def _windows(self):
        for window in self._desktop.windows(visible_only=True):
            if executable := self._executable(window):
                yield window, executable

    def _window(self, handle: int):
        for window, _ in self._windows():
            if window.handle == handle:
                return window
        raise DesktopError("The window is unavailable or outside the approved applications.")

    def _elements(self, window):
        return (node for node in window.descendants(depth=6) if self._executable(node))

    def _control(self, window, automation_id: str | None, name: str | None):
        if not automation_id and not name:
            raise DesktopError("Choose a control by automation_id or name.")
        matches = []
        for node in self._elements(window):
            info = node.element_info
            if (automation_id is None or info.automation_id == automation_id) and (name is None or info.name == name):
                matches.append(node)
                if len(matches) > 1:
                    break
        if len(matches) != 1:
            raise DesktopError("The desktop selector must match exactly one approved control.")
        return matches[0]

    def step(self, step: dict) -> dict:
        if not isinstance(step, dict):
            raise DesktopError("Each desktop action must be a JSON object.")
        action = step.get("action")
        if action == "windows":
            return {"windows": [{"handle": window.handle, "title": window.window_text(), "executable": executable}
                                for window, executable in self._windows()]}
        if action not in {"inspect", "invoke", "set_text"}:
            raise DesktopError("Desktop actions are windows, inspect, invoke, and set_text.")
        handle = step.get("handle")
        if not isinstance(handle, int) or handle <= 0:
            raise DesktopError("Choose a valid window handle from the windows action.")
        window = self._window(handle)
        if action == "inspect":
            nodes = []
            for index, node in enumerate(self._elements(window)):
                if index == 100:
                    break
                info = node.element_info
                nodes.append({"name": info.name, "automation_id": info.automation_id, "type": info.control_type})
            return {"handle": handle, "title": window.window_text(), "controls": nodes}
        node = self._control(window, step.get("automation_id"), step.get("name"))
        if action == "invoke":
            node.invoke()
            return {"invoked": True}
        value = step.get("text")
        if not isinstance(value, str) or node.element_info.element.CurrentIsPassword:
            raise DesktopError("Use set_text for a non-password text control with a string value.")
        node.set_edit_text(value)
        return {"updated": True}


def run_desktop(executables: list[Path], steps: list[dict], bundles: list[str] | None = None) -> dict:
    if not isinstance(steps, list) or not 1 <= len(steps) <= 100:
        raise DesktopError("Supply a JSON array with 1 to 100 desktop actions.")
    try:
        if sys.platform == "darwin":
            from .mac_desktop import MacDesktop

            if executables:
                raise DesktopError("Use --allow-bundle for macOS applications.")
            desktop = MacDesktop(bundles or [])
        elif sys.platform == "win32":
            if bundles:
                raise DesktopError("Use --allow-app for Windows applications.")
            desktop = WindowsDesktop(executables)
        else:
            raise DesktopError("Desktop control is available on Windows and macOS.")
        return {"results": [desktop.step(step) for step in steps]}
    except DesktopError:
        raise
    except Exception as exc:
        raise DesktopError(f"Desktop automation could not complete the action ({type(exc).__name__}).") from None


def desktop_cli(executables: list[Path], script: Path | None, bundles: list[str] | None = None) -> int:
    raw = script.read_text(encoding="utf-8-sig") if script else sys.stdin.buffer.read().decode("utf-8-sig")
    print(json.dumps(run_desktop(executables, json.loads(raw), bundles), ensure_ascii=True))
    return 0
