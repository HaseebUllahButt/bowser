"""Minimal local RFB client for isolated WayVNC pointer input."""

import socket
import struct
import sys
import time
from pathlib import Path


class RfbError(Exception):
    pass


def receive(sock, length):
    chunks = []
    remaining = length
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise RfbError("WayVNC closed the connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class Pointer:
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(5)
        try:
            self.sock.connect(str(path))
            version = receive(self.sock, 12)
            if not version.startswith(b"RFB 003."):
                raise RfbError("Unsupported RFB version")
            self.sock.sendall(b"RFB 003.008\n")
            count = receive(self.sock, 1)[0]
            if count == 0:
                length = struct.unpack(">I", receive(self.sock, 4))[0]
                raise RfbError(receive(self.sock, length).decode(errors="replace"))
            security = receive(self.sock, count)
            if 1 not in security:
                raise RfbError("WayVNC did not offer local unauthenticated access")
            self.sock.sendall(b"\x01")
            status = struct.unpack(">I", receive(self.sock, 4))[0]
            if status:
                length = struct.unpack(">I", receive(self.sock, 4))[0]
                raise RfbError(receive(self.sock, length).decode(errors="replace"))
            self.sock.sendall(b"\x01")  # Shared connection.
            header = receive(self.sock, 24)
            self.width, self.height = struct.unpack(">HH", header[:4])
            self.bytes_per_pixel = header[4] // 8
            name_length = struct.unpack(">I", header[20:24])[0]
            receive(self.sock, name_length)
            self.sock.sendall(struct.pack(">BBHi", 2, 0, 1, 0))  # Raw encoding.
            self.sock.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, 1, 1))
            update = receive(self.sock, 4)
            if update[0] != 0:
                raise RfbError("Unexpected WayVNC framebuffer response")
            rectangles = struct.unpack(">H", update[2:4])[0]
            for _ in range(rectangles):
                rectangle = receive(self.sock, 12)
                _, _, width, height, encoding = struct.unpack(">HHHHi", rectangle)
                if encoding != 0:
                    raise RfbError("WayVNC did not return raw pixels")
                receive(self.sock, width * height * self.bytes_per_pixel)
        except Exception:
            self.sock.close()
            raise

    def close(self):
        self.sock.close()

    def event(self, x, y, buttons):
        if not 0 <= x < self.width or not 0 <= y < self.height:
            raise RfbError("Pointer position is outside the captured output")
        self.sock.sendall(struct.pack(">BBHH", 5, buttons, x, y))

    def click(self, x, y, button):
        mask = {"left": 1, "middle": 2, "right": 4}[button]
        self.event(x, y, 0)
        self.event(x, y, mask)
        time.sleep(0.05)
        self.event(x, y, 0)

    def scroll(self, x, y, direction, steps):
        mask = 8 if direction == "up" else 16
        self.event(x, y, 0)
        for _ in range(steps):
            self.event(x, y, mask)
            self.event(x, y, 0)


def main():
    if len(sys.argv) != 4 or sys.argv[1] != "hold":
        raise SystemExit("usage: rfb.py hold SOCKET READY_FILE")
    client = Pointer(sys.argv[2])
    Path(sys.argv[3]).touch(mode=0o600)
    try:
        while True:
            time.sleep(3600)
    finally:
        client.close()


if __name__ == "__main__":
    main()
