"""Minimal RFC 6455 WebSocket client (client side only, text frames), stdlib only."""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
import threading
from urllib.parse import urlparse

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
MAX_MESSAGE = 16 * 1024 * 1024


class WebSocketError(RuntimeError):
    pass


def apply_mask(payload: bytes, key: bytes) -> bytes:
    """XOR with the 4-byte key using one big-integer operation (much faster than a byte loop)."""
    if not payload:
        return payload
    size = len(payload)
    repeated = (key * (size // 4 + 1))[:size]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(repeated, "big")).to_bytes(size, "big")


def encode_frame(opcode: int, payload: bytes, mask: bool = True) -> bytes:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    mask_bit = 0x80 if mask else 0
    if length < 126:
        header.append(mask_bit | length)
    elif length < 1 << 16:
        header.append(mask_bit | 126)
        header += struct.pack("!H", length)
    else:
        header.append(mask_bit | 127)
        header += struct.pack("!Q", length)
    if not mask:
        return bytes(header) + payload
    key = os.urandom(4)
    return bytes(header) + key + apply_mask(payload, key)


class WebSocket:
    def __init__(self, url: str, timeout: float = 10.0, headers: dict[str, str] | None = None):
        self.url = url
        self.timeout = timeout
        self.headers = headers or {}
        self.sock: socket.socket | None = None
        self._buffer = b""
        self._send_lock = threading.Lock()

    # -- connection ------------------------------------------------------
    def connect(self) -> "WebSocket":
        parsed = urlparse(self.url)
        secure = parsed.scheme == "wss"
        if parsed.scheme not in {"ws", "wss"}:
            raise WebSocketError("url must be ws:// or wss://")
        host = parsed.hostname or ""
        port = parsed.port or (443 if secure else 80)
        raw = socket.create_connection((host, port), timeout=self.timeout)
        if secure:
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        self.sock = raw
        key = base64.b64encode(os.urandom(16)).decode()
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        lines = [f"GET {path} HTTP/1.1", f"Host: {host}:{port}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        lines += [f"{name}: {value}" for name, value in self.headers.items()]
        raw.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        response = self._read_until(b"\r\n\r\n")
        status = response.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            raise WebSocketError(f"handshake failed: {status.decode(errors='replace')[:80]}")
        expected = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest())
        if expected not in response:
            raise WebSocketError("handshake accept key mismatch")
        return self

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self._buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketError("connection closed during handshake")
            self._buffer += chunk
            if len(self._buffer) > 65536:
                raise WebSocketError("handshake response too large")
        head, self._buffer = self._buffer.split(marker, 1)
        return head + marker

    def _read_exact(self, count: int) -> bytes:
        while len(self._buffer) < count:
            chunk = self.sock.recv(max(4096, count - len(self._buffer)))
            if not chunk:
                raise WebSocketError("connection closed")
            self._buffer += chunk
        data, self._buffer = self._buffer[:count], self._buffer[count:]
        return data

    # -- frames ----------------------------------------------------------
    def send_text(self, text: str) -> None:
        with self._send_lock:
            self.sock.sendall(encode_frame(OP_TEXT, text.encode("utf-8")))

    def _read_frame(self) -> tuple[bool, int, bytes]:
        first, second = self._read_exact(2)
        fin, opcode = bool(first & 0x80), first & 0x0F
        masked, length = bool(second & 0x80), second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        if length > MAX_MESSAGE:
            raise WebSocketError("frame too large")
        key = self._read_exact(4) if masked else b""
        payload = self._read_exact(length)
        if masked:
            payload = apply_mask(payload, key)
        return fin, opcode, payload

    def recv(self) -> str | None:
        """Next text message; answers pings; returns None when the peer closes."""
        parts: list[bytes] = []
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == OP_PING:
                with self._send_lock:
                    self.sock.sendall(encode_frame(OP_PONG, payload))
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                self.close()
                return None
            if opcode in (OP_TEXT, OP_BINARY, OP_CONT):
                parts.append(payload)
                if sum(len(p) for p in parts) > MAX_MESSAGE:
                    raise WebSocketError("message too large")
                if fin:
                    return b"".join(parts).decode("utf-8", errors="replace")

    def close(self) -> None:
        # `close()` can race: the owning stream's reconnect loop calls it from its own
        # background thread (both via recv()'s OP_CLOSE handling and its own teardown), while a
        # caller like AlpacaStream.stop() calls it from a different thread. A plain
        # "if self.sock is None: return" check-then-act let both threads pass the guard on the
        # same non-None socket and then race on tearing it down, producing an intermittent
        # AttributeError when the second thread found self.sock already set to None underneath
        # it. Claiming ownership atomically under the lock means only one thread ever gets a
        # non-None socket back from the swap, so only one thread ever tears it down.
        with self._send_lock:
            sock, self.sock = self.sock, None
        if sock is None:
            return
        try:
            sock.sendall(encode_frame(OP_CLOSE, struct.pack("!H", 1000)))
        except OSError:
            pass
        finally:
            sock.close()
