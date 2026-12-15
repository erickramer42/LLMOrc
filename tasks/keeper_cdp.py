"""A stdlib Chrome DevTools Protocol client for the Lumo desktop window, loopback only (ADR-0089); no model."""

import base64
import json
import os
import socket
import struct
import urllib.request
from typing import Callable, List, Optional, Tuple

HOST = "127.0.0.1"
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TEXT, BINARY, CLOSE, PING, PONG, CONT = 0x1, 0x2, 0x8, 0x9, 0xA, 0x0
MAX_MESSAGE = 16 * 1024 * 1024


class CdpError(Exception):
    pass


def encode_frame(opcode: int, payload: bytes, key: Optional[bytes] = None) -> bytes:
    """One final frame; client frames pass a 4-byte mask key."""
    n = len(payload)
    mask = 0x80 if key else 0
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, mask | n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, mask | 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, mask | 127, n)
    if key:
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
        return head + key + payload
    return head + payload


def read_frame(recv_exact: Callable[[int], bytes]) -> Tuple[bool, int, bytes]:
    first, second = recv_exact(2)
    n = second & 0x7F
    if n == 126:
        n = struct.unpack("!H", recv_exact(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", recv_exact(8))[0]
    if n > MAX_MESSAGE:
        raise CdpError(f"a frame of {n} bytes is over the {MAX_MESSAGE} cap")
    key = recv_exact(4) if second & 0x80 else b""
    payload = recv_exact(n) if n else b""
    if key:
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bool(first & 0x80), first & 0x0F, payload


class Socket:
    """A client websocket over a connected socket: text messages in and out, pings answered, fragments joined."""

    def __init__(self, sock: socket.socket):
        self.sock = sock

    def _recv_exact(self, n: int) -> bytes:
        parts, got = [], 0
        while got < n:
            chunk = self.sock.recv(n - got)
            if not chunk:
                raise CdpError("the connection closed")
            parts.append(chunk)
            got += len(chunk)
        return b"".join(parts)

    def send_text(self, text: str) -> None:
        self.sock.sendall(encode_frame(TEXT, text.encode("utf-8"), os.urandom(4)))

    def recv_text(self) -> str:
        message = b""
        while True:
            fin, opcode, payload = read_frame(self._recv_exact)
            if opcode == PING:
                self.sock.sendall(encode_frame(PONG, payload, os.urandom(4)))
            elif opcode == CLOSE:
                raise CdpError("the page closed the connection")
            elif opcode in (TEXT, BINARY, CONT):
                message += payload
                if len(message) > MAX_MESSAGE:
                    raise CdpError("a message is over the size cap")
                if fin:
                    return message.decode("utf-8")

    def close(self) -> None:
        try:
            self.sock.sendall(encode_frame(CLOSE, b"", os.urandom(4)))
        except OSError:
            pass
        self.sock.close()


def handshake(sock: socket.socket, port: int, path: str) -> None:
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {HOST}:{port}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n").encode("ascii"))
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(4096)
        if not chunk:
            raise CdpError("the connection closed during the handshake")
        head += chunk
        if len(head) > 65536:
            raise CdpError("the handshake reply is too long")
    first = head.split(b"\r\n", 1)[0].decode("latin-1")
    if " 101 " not in first:
        raise CdpError(f"the page refused the upgrade: {first}")


def open_socket(port: int, path: str, timeout: float = 10.0) -> Socket:
    sock = socket.create_connection((HOST, port), timeout=timeout)
    try:
        handshake(sock, port, path)
    except Exception:
        sock.close()
        raise
    return Socket(sock)


def _get(port: int, path: str, timeout: float):
    with urllib.request.urlopen(f"http://{HOST}:{port}{path}", timeout=timeout) as reply:
        return json.loads(reply.read().decode("utf-8"))


def version(port: int, timeout: float = 2.0) -> Optional[dict]:
    """The debug endpoint's version block, or None when nothing answers on the port."""
    try:
        return _get(port, "/json/version", timeout)
    except (OSError, ValueError):
        return None


def page_path(port: int, url_part: str = "", timeout: float = 5.0) -> Optional[str]:
    """The websocket path of the first page whose URL holds url_part."""
    try:
        targets = _get(port, "/json/list", timeout)
    except (OSError, ValueError):
        return None
    for target in targets:
        if target.get("type") == "page" and url_part in target.get("url", "") and target.get("webSocketDebuggerUrl"):
            return "/" + target["webSocketDebuggerUrl"].split("/", 3)[3]
    return None


class Page:
    def __init__(self, ws: Socket):
        self.ws = ws
        self.n = 0

    def call(self, method: str, params: Optional[dict] = None):
        self.n += 1
        self.ws.send_text(json.dumps({"id": self.n, "method": method, "params": params or {}}))
        while True:
            reply = json.loads(self.ws.recv_text())
            if reply.get("id") == self.n:
                if "error" in reply:
                    raise CdpError(f"{method}: {reply['error'].get('message', reply['error'])}")
                return reply.get("result", {})

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        if "exceptionDetails" in result:
            raise CdpError(f"script error: {result['exceptionDetails'].get('text', '')}")
        return result.get("result", {}).get("value")

    def press(self, key: str = "Enter") -> None:
        code = 13 if key == "Enter" else 0
        for kind in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": key,
                                                 "windowsVirtualKeyCode": code,
                                                 **({"text": "\r"} if kind == "keyDown" and code == 13 else {})})

    def close(self) -> None:
        self.ws.close()


def connect(port: int, url_part: str = "") -> Page:
    path = page_path(port, url_part)
    if not path:
        raise CdpError("no page to attach to")
    return Page(open_socket(port, path))


def js(value: str) -> str:
    return json.dumps(value)


def last_text_script(selector: str) -> str:
    return (f"(() => {{ const all = document.querySelectorAll({js(selector)}); "
            "return all.length ? all[all.length - 1].innerText : ''; })()")


PAGE_TAIL_SCRIPT = "(document.body ? document.body.innerText : '').slice(-600)"


def notice_script(notice: str, messages: str, user: str) -> str:
    return (f"(() => {{ const card = document.querySelector({js(notice)}); if (!card) return ''; "
            f"const all = document.querySelectorAll({js(messages)}); "
            f"if (!all.length || !all[all.length - 1].matches({js(user)})) return ''; return card.innerText; }})()")


def present_script(selector: str) -> str:
    return f"!!document.querySelector({js(selector)})"


def focus_script(selector: str) -> str:
    return (f"(() => {{ const e = document.querySelector({js(selector)}); "
            "if (!e) return false; e.focus(); return true; })()")


def click_script(selector: str) -> str:
    return (f"(() => {{ const e = document.querySelector({js(selector)}); "
            "if (!e) return false; e.click(); return true; })()")


def type_line(page: Page, input_selector: str, line: str, presses: int = 1) -> None:
    """Focuses the chat input, inserts the line as typed text and presses Enter."""
    if not page.evaluate(focus_script(input_selector)):
        raise CdpError(f"no chat input matches {input_selector!r}")
    page.call("Input.insertText", {"text": line})
    for _ in range(max(1, presses)):
        page.press("Enter")


def new_chat(page: Page, selector: str, url: str) -> None:
    if selector:
        if not page.evaluate(click_script(selector)):
            raise CdpError(f"no new-chat control matches {selector!r}")
    elif url:
        page.call("Page.navigate", {"url": url})
    else:
        raise CdpError("neither new_chat_selector nor new_chat_url is set")


def selectors_report(page: Page, selectors: dict) -> List[dict]:
    """How many nodes each configured selector matches, for checking a config against the live page."""
    return [{"name": name, "selector": sel, "matches": page.evaluate(
        f"document.querySelectorAll({js(sel)}).length") if sel else None}
        for name, sel in selectors.items()]
