"""Minimal Chrome DevTools Protocol client over a WebSocket (stdlib only).

Implements just enough RFC 6455 client framing to drive ``Runtime.evaluate``
against a Chromium/FreeTube debug target on 127.0.0.1: outbound frames are
masked (the RFC requires clients to mask), inbound frames are unmasked,
7/16/64-bit lengths are supported, and control frames are handled (ping ->
pong, close -> a clean disconnect).  Nothing here ever talks to anything but
loopback.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import time
import urllib.parse
import urllib.request

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class CDPError(RuntimeError):
    """Base class for CDP transport failures."""


class PortClosed(CDPError):
    """The DevTools port is not accepting connections."""


def encode_frame(opcode: int, payload: bytes, mask: bool = True) -> bytes:
    """Build one RFC 6455 frame.

    ``mask=True`` (the client side) XORs the payload with a fresh 4-byte key and
    sets the MASK bit, as the RFC requires of clients.  Server frames are
    unmasked (``mask=False``) and are what a client receives.
    """
    head = bytearray([0x80 | opcode])
    n = len(payload)
    mask_bit = 0x80 if mask else 0x00
    if n < 126:
        head.append(mask_bit | n)
    elif n <= 0xFFFF:
        head.append(mask_bit | 126)
        head += n.to_bytes(2, "big")
    else:
        head.append(mask_bit | 127)
        head += n.to_bytes(8, "big")
    if mask:
        key = os.urandom(4)
        head += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(head) + payload


def decode_frame(buf: bytes) -> tuple[int, bytes, bool]:
    """Parse one complete frame.  Returns ``(opcode, payload, fin)``.

    Accepts both masked and unmasked frames (a server must not mask, but a
    tolerant client accepts either and unmasks as needed).
    """
    if len(buf) < 2:
        raise CDPError("truncated WebSocket frame header")
    b1, b2 = buf[0], buf[1]
    opcode = b1 & 0x0F
    fin = bool(b1 & 0x80)
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    pos = 2
    if length == 126:
        if len(buf) < 4:
            raise CDPError("truncated WebSocket frame (16-bit length)")
        length = int.from_bytes(buf[2:4], "big")
        pos = 4
    elif length == 127:
        if len(buf) < 10:
            raise CDPError("truncated WebSocket frame (64-bit length)")
        length = int.from_bytes(buf[2:10], "big")
        pos = 10
    mask = None
    if masked:
        if len(buf) < pos + 4:
            raise CDPError("truncated WebSocket frame (mask key)")
        mask = buf[pos : pos + 4]
        pos += 4
    payload = buf[pos : pos + length]
    if len(payload) < length:
        raise CDPError("truncated WebSocket frame (payload)")
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload, fin


def iter_frames(data: bytes):
    """Yield ``(opcode, payload, fin)`` for every complete frame in ``data``."""
    pos = 0
    n = len(data)
    while pos + 2 <= n:
        b2 = data[pos + 1]
        length = b2 & 0x7F
        idx = pos + 2
        if length == 126:
            length = int.from_bytes(data[idx : idx + 2], "big")
            idx += 2
        elif length == 127:
            length = int.from_bytes(data[idx : idx + 8], "big")
            idx += 8
        if b2 & 0x80:
            idx += 4
        idx += length
        opcode, payload, fin = decode_frame(data[pos:idx])
        yield opcode, payload, fin
        pos = idx


def targets(port: int, timeout: float = 5.0) -> list[dict]:
    """List debuggable targets (``GET /json/list``)."""
    return _http_json(port, "/json/list", timeout)


def version(port: int, timeout: float = 5.0) -> dict:
    """Browser version info (``GET /json/version``)."""
    return _http_json(port, "/json/version", timeout)


def _http_json(port: int, path: str, timeout: float) -> dict:
    url = f"http://127.0.0.1:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise PortClosed(f"DevTools not reachable on 127.0.0.1:{port} ({exc})") from exc


def connect(port: int, target_id: str | None = None, timeout: float = 5.0) -> "CDP":
    """Open a CDP session to a target on 127.0.0.1:``port``.

    Chooses the first page-type target unless ``target_id`` is given.  Raises
    :class:`PortClosed` when the port is not open, and :class:`CDPError` when no
    usable target exists.
    """
    pages = targets(port, timeout)
    if not pages:
        raise CDPError(f"no debuggable targets on port {port}")
    chosen = None
    if target_id is not None:
        for t in pages:
            if t.get("id") == target_id:
                chosen = t
                break
        if chosen is None:
            raise CDPError(f"target {target_id} not found on port {port}")
    else:
        for t in pages:
            if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                chosen = t
                break
        if chosen is None:
            chosen = pages[0]
    url = chosen.get("webSocketDebuggerUrl")
    if not url:
        raise CDPError(f"target {chosen.get('id')} has no webSocketDebuggerUrl")
    return CDP.open(url, timeout)


class CDP:
    """A synchronous, one-request-at-a-time CDP session over a WebSocket."""

    def __init__(
        self,
        sock: socket.socket,
        timeout: float = 5.0,
        read_buffer: bytes = b"",
    ):
        self._sock = sock
        self._timeout = timeout
        self._buf = bytearray(read_buffer)
        self._next_id = 0
        self._closed = False

    @classmethod
    def open(cls, ws_url: str, timeout: float = 5.0) -> "CDP":
        """Open the socket and perform the WebSocket handshake."""
        parts = urllib.parse.urlparse(ws_url)
        if parts.scheme != "ws":
            raise CDPError(f"not a ws:// URL: {ws_url}")
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 80
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        sock = socket.create_connection((host, port), timeout=timeout)
        leftover = _handshake(sock, host, port, path, timeout)
        return cls(sock, timeout, leftover)

    def call(
        self, method: str, params: dict | None = None, timeout: float = 10.0
    ) -> dict:
        """Send a CDP command and return its ``result`` object."""
        if self._closed:
            raise CDPError("CDP session is closed")
        self._next_id += 1
        msg_id = self._next_id
        self._send(
            OP_TEXT,
            json.dumps({"id": msg_id, "method": method, "params": params or {}}).encode(
                "utf-8"
            ),
        )
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError(f"timeout waiting for {method}")
            self._sock.settimeout(max(remaining, 0.001))
            data = self._recv_message()
            try:
                obj = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise CDPError(f"invalid CDP message: {exc}") from exc
            if obj.get("id") == msg_id:
                if "error" in obj:
                    raise CDPError(f"{method}: {obj['error']}")
                return obj.get("result", {})

    def close(self) -> None:
        """Send a close frame (if possible) and release the socket."""
        if self._closed:
            return
        try:
            self._send(OP_CLOSE, b"")
        except OSError:
            pass
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass

    # -- frame IO --------------------------------------------------------

    def _send(self, opcode: int, payload: bytes) -> None:
        self._sock.sendall(encode_frame(opcode, payload, mask=True))

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(n - len(self._buf))
            if not chunk:
                raise CDPError("connection closed by peer")
            self._buf += chunk
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _recv_frame(self) -> tuple[int, bytes, bool]:
        head = self._recv_exact(2)
        b2 = head[1]
        length = b2 & 0x7F
        extra = 2 if length == 126 else 8 if length == 127 else 0
        if extra:
            head += self._recv_exact(extra)
            length = int.from_bytes(head[2 : 2 + extra], "big")
        if b2 & 0x80:
            head += self._recv_exact(4)
        payload = self._recv_exact(length)
        return decode_frame(head + payload)

    def _recv_message(self) -> bytes:
        """Read the next data message, answering control frames along the way."""
        parts: list[bytes] = []
        while True:
            opcode, payload, fin = self._recv_frame()
            if opcode == OP_CLOSE:
                self._handle_close(payload)
                raise CDPError("peer closed the connection")
            if opcode == OP_PING:
                self._send(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode in (OP_TEXT, OP_BINARY):
                parts.append(payload)
                if fin:
                    return b"".join(parts)
                continue
            if opcode == OP_CONT and parts:
                parts.append(payload)
                if fin:
                    return b"".join(parts)
                continue
            # Unknown opcode: skip rather than wedging the read loop.

    def _handle_close(self, payload: bytes) -> None:
        try:
            self._send(OP_CLOSE, payload)
        except OSError:
            pass
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass


def _handshake(
    sock: socket.socket, host: str, port: int, path: str, timeout: float
) -> bytes:
    """Perform the client side of the RFC 6455 opening handshake.

    Returns any bytes the server sent after the response headers (the start of
    the first frame, if any).
    """
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "\r\n"
    )
    sock.sendall(request.encode("latin-1"))
    sock.settimeout(timeout)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise CDPError("connection closed during WebSocket handshake")
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    status = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = status.split()
    if len(parts) < 2 or parts[1] != "101":
        raise CDPError(f"WebSocket handshake failed: {status}")
    return rest
