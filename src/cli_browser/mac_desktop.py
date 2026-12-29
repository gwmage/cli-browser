import hashlib
import sys
from collections import deque

from .desktop import DesktopError


class MacDesktop:
    """Use macOS Accessibility for applications identified by bundle ID."""

    def __init__(self, bundles: list[str]):
        if sys.platform != "darwin" or not bundles:
            raise DesktopError("Specify approved macOS applications with --allow-bundle on macOS.")
        try:
            import ApplicationServices
            from AppKit import NSWorkspace
        except ImportError as exc:
            raise DesktopError('Install macOS Accessibility support with pip install -e ".[desktop]".') from exc
        if not ApplicationServices.AXIsProcessTrusted():
            raise DesktopError("Grant Accessibility access to the CLI host in macOS System Settings.")
        self._ax = ApplicationServices
        self._workspace = NSWorkspace.sharedWorkspace()
        self._allowed = frozenset(bundles)

    def _attribute(self, item, name: str):
        status, value = self._ax.AXUIElementCopyAttributeValue(item, name, None)
        return value if status == 0 else None

    def _pid(self, item) -> int | None:
        status, pid = self._ax.AXUIElementGetPid(item, None)
        return pid if status == 0 else None

    def _windows(self):
        for app in self._workspace.runningApplications():
            bundle = app.bundleIdentifier()
            if bundle not in self._allowed or app.isTerminated():
                continue
            pid = app.processIdentifier()
            root = self._ax.AXUIElementCreateApplication(pid)
            for item in self._attribute(root, "AXWindows") or ():
                if self._pid(item) != pid:
                    continue
                title = self._attribute(item, "AXTitle") or ""
                label = self._attribute(item, "AXIdentifier") or title
                digest = hashlib.sha256(str(label).encode("utf-8")).hexdigest()[:16]
                info = {"handle": f"{pid}:{digest}", "title": str(title), "bundle": str(bundle)}
                yield item, pid, info

    def _window(self, handle: str):
        matches = [(window, pid, info) for window, pid, info in self._windows() if info["handle"] == handle]
        if len(matches) != 1:
            raise DesktopError("The window handle is unavailable or ambiguous in the approved apps.")
        return matches[0]

    def _elements(self, window, pid: int):
        queue = deque((child, 1) for child in self._attribute(window, "AXChildren") or ())
        scanned = 0
        while queue and scanned < 600:
            node, depth = queue.popleft()
            scanned += 1
            if self._pid(node) != pid:
                continue
            role, subrole = self._attribute(node, "AXRole"), self._attribute(node, "AXSubrole")
            secure = "AXSecureTextField" in {role, subrole}
            title = self._attribute(node, "AXTitle") or self._attribute(node, "AXDescription") or ""
            yield node, secure, {"type": role, "name": str(title), "automation_id": self._attribute(node, "AXIdentifier")}
            if depth < 6 and not secure:
                queue.extend((child, depth + 1) for child in self._attribute(node, "AXChildren") or ())

    def step(self, step: dict) -> dict:
        if not isinstance(step, dict):
            raise DesktopError("Each macOS action must be a JSON object.")
        action = step.get("action")
        if action == "windows":
            return {"windows": [info for _, _, info in self._windows()]}
        if action not in ("inspect", "invoke", "set_text"):
            raise DesktopError("Desktop actions are windows, inspect, invoke, and set_text.")
        window, pid, info = self._window(step.get("handle"))
        nodes = self._elements(window, pid)
        if action == "inspect":
            from itertools import islice

            return info | {"controls": [item for _, _, item in islice(nodes, 100)]}
        selector = {name: step[name] for name in ("automation_id", "name") if step.get(name)}
        if not selector:
            raise DesktopError("Choose a control by automation_id or name.")
        matches = [(node, secure) for node, secure, item in nodes
                   if all(item[key] == value for key, value in selector.items())]
        if len(matches) != 1:
            raise DesktopError("The desktop selector must match exactly one approved control.")
        node, secure = matches[0]
        if action == "invoke":
            status = self._ax.AXUIElementPerformAction(node, "AXPress")
            if status != 0:
                raise DesktopError(f"macOS Accessibility rejected AXPress ({status}).")
            return {"invoked": True}
        text = step.get("text")
        if secure or not isinstance(text, str):
            raise DesktopError("Use set_text with a string on a non-password control.")
        status = self._ax.AXUIElementSetAttributeValue(node, "AXValue", text)
        if status != 0:
            raise DesktopError(f"macOS Accessibility rejected AXValue ({status}).")
        return {"updated": True}
