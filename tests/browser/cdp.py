# SPDX-License-Identifier: AGPL-3.0-or-later
"""A tiny Chrome DevTools Protocol client using only the standard library (dev tool, not
part of the app): a minimal WebSocket client (RFC 6455, client side) plus helpers to
evaluate JavaScript, send mouse/keyboard input and take screenshots.

Taken over from the spike (spike/tools/cdp.py). Used by tests/browser/walkthrough.py.
No third-party WebSocket package needed.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from typing import Any
from urllib.parse import urlsplit


class WebSocket:
    def __init__(self, url: str, timeout: float = 30.0) -> None:
        parts = urlsplit(url)
        self.sock = socket.create_connection((parts.hostname, parts.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        request = (f"GET {path} HTTP/1.1\r\nHost: {parts.hostname}:{parts.port}\r\nUpgrade: websocket\r\n"
                   f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(request.encode())
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake failed")
            response += chunk
        head, self.buffer = response.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"websocket handshake refused: {head[:200]!r}")

    def _read(self, count: int) -> bytes:
        while len(self.buffer) < count:
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise ConnectionError("websocket closed")
            self.buffer += chunk
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data

    def send(self, text: str) -> None:
        payload = text.encode("utf-8")
        header = bytearray([0x81])  # FIN + text frame
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 1 << 16:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + mask + masked)

    def recv(self) -> str:
        message = b""
        while True:
            first, second = self._read(2)
            opcode = first & 0x0F
            length = second & 0x7F
            if length == 126:
                (length,) = struct.unpack(">H", self._read(2))
            elif length == 127:
                (length,) = struct.unpack(">Q", self._read(8))
            mask = self._read(4) if second & 0x80 else None
            payload = self._read(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise ConnectionError("websocket closed by the browser")
            if opcode == 0x9:  # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + b"\0\0\0\0" + payload)
                continue
            message += payload
            if first & 0x80:
                return message.decode("utf-8")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


CSP_WATCH = (
    "window.__csp = [];"
    "document.addEventListener('securitypolicyviolation', function (e) {"
    "  window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || 'inline') + ' ' + (e.sourceFile || '') + ':' + e.lineNumber);"
    "});"
)


class Browser:
    """Headless Chromium driven over CDP. Collects JS exceptions, console errors and CSP reports."""

    def __init__(self, width: int = 1400, height: int = 900) -> None:
        port = free_port()
        self.profile = tempfile.mkdtemp(prefix="fy-chrome-")
        # --no-sandbox: the dev container's seccomp profile forbids the namespaces the sandbox needs.
        self.process = subprocess.Popen(
            ["chromium", "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
             "--no-first-run", "--no-default-browser-check", f"--remote-debugging-port={port}",
             f"--user-data-dir={self.profile}", f"--window-size={width},{height}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)  # close() ends the group
        target = None
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as response:
                    target = next(t for t in json.load(response) if t["type"] == "page")
                break
            except Exception:  # Chrome is still starting
                time.sleep(0.2)
        if target is None:
            self.process.kill()
            raise RuntimeError("Chromium did not start")
        self.ws = WebSocket(target["webSocketDebuggerUrl"])
        self.next_id = 0
        self.exceptions: list[str] = []
        self.console_errors: list[str] = []
        self.dialogs: list[str] = []
        self.paused: list[dict[str, Any]] = []  # requests held by intercept()
        self.drags: list[dict[str, Any]] = []  # drags handed over by drag_and_drop()
        for domain in ("Page.enable", "Runtime.enable", "Log.enable", "Network.enable"):
            self.command(domain)
        self.command("Page.addScriptToEvaluateOnNewDocument", source=CSP_WATCH)
        self.viewport(width, height)
        self.motion(False)

    def motion(self, enabled: bool) -> None:
        """The system's wish for less motion, as the pages see it (plan 54). Off by default: the editor's windows and
        menus come in at once, so a click or a screenshot never meets them on their way."""
        self.command("Emulation.setEmulatedMedia", features=[
            {"name": "prefers-reduced-motion", "value": "no-preference" if enabled else "reduce"}])

    def viewport(self, width: int, height: int) -> None:
        """The size of the window in CSS pixels (a desktop browser, not a phone's zoomed view)."""
        self.command("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1,
                     mobile=False)

    def scripts(self, enabled: bool) -> None:
        """Turn the pages' JavaScript off or on; a page loaded afterwards runs none of its scripts.
        Runtime.evaluate still works, but the CSP watcher does not: without scripts a violation
        shows only as a console error."""
        self.command("Emulation.setScriptExecutionDisabled", value=not enabled)

    def _event(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        params = message.get("params", {})
        if method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            self.exceptions.append(details.get("exception", {}).get("description") or details.get("text", "?"))
        elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            self.console_errors.append(" ".join(str(a.get("value", a.get("description", ""))) for a in params.get("args", [])))
        elif method == "Fetch.requestPaused":
            self.paused.append(params)
        elif method == "Input.dragIntercepted":
            self.drags.append(params.get("data", {}))
        elif method == "Page.javascriptDialogOpening":
            # e.g. the editor's "unsaved changes" beforeunload prompt: record it and accept, so a
            # navigation never hangs. The reply to this command is skipped by command().
            self.dialogs.append(params.get("type", "?"))
            self.next_id += 1
            self.ws.send(json.dumps({"id": self.next_id, "method": "Page.handleJavaScriptDialog",
                                     "params": {"accept": True}}))
        elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
            entry = params["entry"]
            self.console_errors.append(f"[{entry.get('source')}] {entry.get('text')} {entry.get('url', '')}")

    def command(self, method: str, **params: Any) -> dict[str, Any]:
        self.next_id += 1
        mine = self.next_id
        self.ws.send(json.dumps({"id": mine, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv())
            if "method" in message:
                self._event(message)
            if message.get("id") == mine:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message.get("result", {})

    def js(self, expression: str) -> Any:
        result = self.command("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in result:
            raise RuntimeError(f"JS error: {result['exceptionDetails'].get('exception', {}).get('description')}")
        return result.get("result", {}).get("value")

    def goto(self, url: str, ready: str = "document.readyState === 'complete'", timeout: float = 15) -> None:
        self.command("Page.navigate", url=url)
        self.wait_for(ready, timeout)

    def wait_for(self, expression: str, timeout: float = 15) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                value = self.js(f"(function(){{ try {{ return !!({expression}); }} catch (e) {{ return false; }} }})()")
            except RuntimeError:
                value = False
            if value:
                return value
            time.sleep(0.1)
        raise TimeoutError(f"timed out waiting for: {expression}")

    def centre(self, selector: str) -> tuple[float, float]:
        box = self.js(f"(function(){{ const e = document.querySelector({json.dumps(selector)}); if (!e) return null;"
                      " const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        if not box:
            raise LookupError(f"no element {selector}")
        return box[0], box[1]

    def mouse(self, kind: str, x: float, y: float, buttons: int = 0, button: str = "left", **extra: Any) -> None:
        """buttons: those held (1 left, 2 right, 4 middle); button: the one pressed or let go."""
        self.command("Input.dispatchMouseEvent", type=kind, x=x, y=y, button=button if kind != "mouseMoved" or buttons else "none",
                     buttons=buttons, clickCount=1 if kind in ("mousePressed", "mouseReleased") else 0, **extra)

    def middle_drag(self, start: tuple[float, float], end: tuple[float, float], steps: int = 12) -> None:
        """A drag with the wheel (the middle button) held: the editor's canvas moves by it (the owner, 8. 12.; the
        right button opens the editor's menu since)."""
        self.mouse("mouseMoved", *start)
        self.mouse("mousePressed", *start, buttons=4, button="middle")
        for i in range(1, steps + 1):
            self.mouse("mouseMoved", start[0] + (end[0] - start[0]) * i / steps,
                       start[1] + (end[1] - start[1]) * i / steps, buttons=4, button="middle")
        self.mouse("mouseReleased", *end, buttons=0, button="middle")

    def drag(self, start: tuple[float, float], end: tuple[float, float], steps: int = 12) -> None:
        self.mouse("mouseMoved", *start)
        self.mouse("mousePressed", *start, buttons=1)
        for i in range(1, steps + 1):
            x = start[0] + (end[0] - start[0]) * i / steps
            y = start[1] + (end[1] - start[1]) * i / steps
            self.mouse("mouseMoved", x, y, buttons=1)
        self.mouse("mouseReleased", *end, buttons=0)

    def phone(self, width: int, height: int) -> None:
        """A phone: a mobile viewport with touch (fingers through touch(), not the mouse). desktop()
        turns it back."""
        self.command("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=2.6,
                     mobile=True)
        self.command("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)

    def desktop(self, width: int, height: int) -> None:
        self.command("Emulation.setTouchEmulationEnabled", enabled=False)
        self.viewport(width, height)

    def touch(self, starts: list[tuple[float, float]], ends: list[tuple[float, float]], steps: int = 12) -> None:
        """Fingers put down at `starts`, moved together to `ends` and lifted: one finger drags, two
        pinch (Input.dispatchTouchEvent; headless Chromium has no other way to touch, see phone())."""
        def points(f: float) -> list[dict[str, float]]:
            return [{"x": s[0] + (e[0] - s[0]) * f, "y": s[1] + (e[1] - s[1]) * f, "id": i}
                    for i, (s, e) in enumerate(zip(starts, ends, strict=True))]
        self.command("Input.dispatchTouchEvent", type="touchStart", touchPoints=points(0))
        for step in range(1, steps + 1):
            self.command("Input.dispatchTouchEvent", type="touchMove", touchPoints=points(step / steps))
            time.sleep(0.016)
        self.command("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])

    def drag_and_drop(self, start: tuple[float, float], end: tuple[float, float]) -> bool:
        """A native drag and drop (HTML5 draggable, as from the editor's store of steps): Chromium
        hands the drag over (Input.setInterceptDrags) and it is dropped at `end`. Whether a drag
        started at all."""
        self.drags.clear()
        self.command("Input.setInterceptDrags", enabled=True)
        try:
            self.mouse("mouseMoved", *start)
            self.mouse("mousePressed", *start, buttons=1)
            for step in range(1, 6):
                self.mouse("mouseMoved", start[0] + 4 * step, start[1] + 4 * step, buttons=1)
                if self.drags:
                    break
            for _attempt in range(20):  # the event comes with the replies of later commands
                if self.drags:
                    break
                self.command("Runtime.evaluate", expression="0")
            if not self.drags:
                self.mouse("mouseReleased", *start)
                return False
            data = self.drags[-1]
            for kind in ("dragEnter", "dragOver", "drop"):
                self.command("Input.dispatchDragEvent", type=kind, x=end[0], y=end[1], data=data)
            self.mouse("mouseReleased", *end)
            return True
        finally:
            self.command("Input.setInterceptDrags", enabled=False)

    def click(self, selector: str) -> None:
        self.click_at(*self.centre(selector))

    def click_at(self, x: float, y: float) -> None:
        """A click of the left button at a point of the page (CSS pixels of the viewport)."""
        self.mouse("mouseMoved", x, y)
        self.mouse("mousePressed", x, y, buttons=1)
        self.mouse("mouseReleased", x, y, buttons=0)

    def wheel(self, x: float, y: float, delta_y: float) -> None:
        self.command("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=delta_y)

    def key(self, key: str, code: str, key_code: int, modifiers: int = 0) -> None:
        for kind in ("rawKeyDown", "keyUp"):
            self.command("Input.dispatchKeyEvent", type=kind, key=key, code=code, windowsVirtualKeyCode=key_code,
                         nativeVirtualKeyCode=key_code, modifiers=modifiers)

    def tab(self) -> None:
        """Press Tab: the keyboard focus moves to the next element."""
        self.key("Tab", "Tab", 9)

    def type_text(self, text: str) -> None:
        self.command("Input.insertText", text=text)

    # --- holding requests (to look at the page while a request is in flight) -----------

    def intercept(self, url_pattern: str) -> None:
        self.paused.clear()
        self.command("Fetch.enable", patterns=[{"urlPattern": url_pattern, "requestStage": "Request"}])

    def stop_intercepting(self) -> None:
        for held in self.paused:
            self.command("Fetch.continueRequest", requestId=held["requestId"])
        self.paused.clear()
        self.command("Fetch.disable")

    def held(self, method: str, timeout: float = 10) -> dict[str, Any] | None:
        """Wait for a held request with this HTTP method (others are let through)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.command("Runtime.evaluate", expression="0")  # pumps pending events
            for request in list(self.paused):
                self.paused.remove(request)
                if request["request"]["method"] == method:
                    return request
                self.command("Fetch.continueRequest", requestId=request["requestId"])
            time.sleep(0.05)
        return None

    def release(self, request: dict[str, Any]) -> None:
        self.command("Fetch.continueRequest", requestId=request["requestId"])

    def screenshot(self, path: str, full_page: bool = False) -> None:
        params: dict[str, Any] = {"format": "png"}
        if full_page:  # the whole document, not only the window
            size = self.command("Page.getLayoutMetrics")["cssContentSize"]
            params.update(captureBeyondViewport=True,
                          clip={"x": 0, "y": 0, "width": size["width"], "height": min(size["height"], 6000), "scale": 1})
        data = self.command("Page.captureScreenshot", **params)["data"]
        with open(path, "wb") as handle:
            handle.write(base64.b64decode(data))

    def csp_violations(self) -> list[str]:
        return self.js("window.__csp || []") or []

    def close(self) -> None:
        self.ws.close()
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(10)
        # Its helpers (the network service) may outlive it for a moment and write into the profile
        # again after it is deleted: end the whole group first, then delete the throwaway profile.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        shutil.rmtree(self.profile, ignore_errors=True)
