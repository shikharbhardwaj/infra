"""Imitates the RTL8117 as seen in a capture of an ACCE session."""

import asyncio
import hashlib
import json
import re
import struct
import time
from urllib.request import parse_http_list, parse_keqv_list

WIDTH, HEIGHT = 1024, 768


def md5(text):
    return hashlib.md5(text.encode()).hexdigest()


class FakeController:
    def __init__(self, password="GoodPass12"):
        self.password = password
        self.logins, self.rejected, self.states = 0, 0, []
        self.api_calls, self.api_logins, self.api_rejected = [], 0, 0
        self.armed = False
        self.events, self.times, self.connections = [], [], 0
        self.writer = None

    async def start(self, wsman=0, vnc=0, api=0):
        self.wsman = await asyncio.start_server(self._wsman, "127.0.0.1", wsman)
        self.vnc = await asyncio.start_server(self._vnc, "127.0.0.1", vnc)
        self.api = await asyncio.start_server(self._api, "127.0.0.1", api)
        self.ports = [s.sockets[0].getsockname()[1] for s in (self.wsman, self.vnc, self.api)]

    def stop(self):
        self.wsman.close()
        self.vnc.close()
        self.api.close()
        if self.writer:
            self.writer.close()

    async def _wsman(self, reader, writer):
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                headers = {k.lower(): v for k, v in re.findall(r"(?m)^([\w-]+): *(.*?)\r$", head)}
                body = await reader.readexactly(int(headers["content-length"]))
                status, extra, reply = "200 OK", "", b"<n1:ReturnValue>0</n1:ReturnValue>"
                if not self._authorized(headers.get("authorization")):
                    status, reply = "401 Unauthorized", b""
                    extra = 'WWW-Authenticate: Digest realm="OPENWSMAN",qop="auth",nonce="N1",opaque="OP"\r\n'
                else:
                    self.states.append(int(re.search(rb"RequestedState>(\d)<", body)[1]))
                    self.armed = self.states[-2:] == [3, 2]
                writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: {len(reply)}\r\n\r\n".encode() + reply)
        except asyncio.IncompleteReadError:
            writer.close()

    async def _api(self, reader, writer):
        """The LuCI side of the controller, here over plain HTTP."""
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                method, path, _ = head.split("\r\n")[0].split(" ")
                length = re.search(r"(?im)^Content-Length: *(\d+)", head)
                body = await reader.readexactly(int(length[1])) if length else b""
                status, extra, reply = "200 OK", "", b""
                if method == "POST":
                    self.api_logins += 1
                    if f"luci_password={self.password}".encode() in body:
                        status = "302 Found"
                        extra = ("Location: /cgi-bin/luci/;stok=TOKEN\r\n"
                                 "Set-Cookie: sysauth=COOKIE; path=/\r\n")
                    else:
                        self.api_rejected += 1
                        status = "403 Forbidden"
                elif "/;stok=TOKEN/apiasus/" in path:
                    endpoint = path.split("/apiasus/")[1].split("?")[0]
                    self.api_calls.append(endpoint)
                    known = endpoint in ("reg_stok", "reboot_pc", "power_on_pc", "power_off_pc", "get_pcstate")
                    reply = json.dumps({"message": "OK" if known else "no such page",
                                        "data": 7, "code": 0 if known else -1}).encode()
                else:
                    status = "404 Not Found"
                writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: {len(reply)}\r\n\r\n".encode() + reply)
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()

    def _authorized(self, header):
        if not header:
            return False
        self.logins += 1
        f = parse_keqv_list(parse_http_list(header.removeprefix("Digest ")))
        ha1 = md5(f"root:OPENWSMAN:{self.password}")
        good = md5(f"{ha1}:N1:{f['nc']}:{f['cnonce']}:auth:{md5('POST:/wsman')}")
        ok = f["response"] == good and f["opaque"] == "OP"
        self.rejected += not ok
        return ok

    async def _vnc(self, reader, writer):
        if not self.armed:
            # A session that was not preceded by off and on gets no banner.
            await reader.read()
            return writer.close()
        self.armed, self.writer = False, writer
        self.connections += 1
        try:
            writer.write(b"RFB 003.00R\n")
            assert await reader.readexactly(12) == b"RFB 003.00R\n"
            writer.write(b"\x01\x01")
            await reader.readexactly(1)
            writer.write(bytes(4))
            await reader.readexactly(1)
            pixel_format = bytes.fromhex("10100001001f003f001f0b0500000000")
            writer.write(struct.pack(">HH16sI", WIDTH, HEIGHT, pixel_format, 7) + b"RTL8117")
            for y in range(0, HEIGHT, 64):
                for x in range(0, WIDTH, 64):
                    self.tile(x, y, 0xF800 if x < 512 else 0x001F)
            while True:
                kind = (await reader.readexactly(1))[0]
                if kind == 2:
                    count = struct.unpack(">xH", await reader.readexactly(3))[0]
                    await reader.readexactly(4 * count)
                elif kind == 4:
                    self.events.append(("key", *struct.unpack(">BxxI", await reader.readexactly(7))))
                    self.times.append(time.monotonic())
                elif kind == 5:
                    self.events.append(("pointer", *struct.unpack(">BHH", await reader.readexactly(5))))
                else:
                    raise AssertionError(f"message {kind}")
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()

    def tile(self, x, y, color):
        self.writer.write(struct.pack(">BxHHHHHi", 0, 1, x, y, 64, 64, 0) + struct.pack("<H", color) * 4096)

    def resize(self, w, h):
        self.writer.write(struct.pack(">BxHHHHHi", 0, 1, 0, 0, w, h, -223))


if __name__ == "__main__":

    async def main():
        fake = FakeController()
        await fake.start(16623, 15900)
        while True:
            await asyncio.sleep(1)
            print(fake.connections, fake.logins, fake.events[-12:], flush=True)

    asyncio.run(main())
