import asyncio
import pathlib
import struct
import sys
import unittest

HERE = pathlib.Path(__file__).parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer
from fake_controller import FakeController

import server
from controller import ALT_L, CTRL_L, DELETE, Controller

SHIFT = 0xFFE1


async def until(condition, seconds=5):
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


class KvmTest(unittest.IsolatedAsyncioTestCase):
    password = "GoodPass12"

    async def asyncSetUp(self):
        self.fake = FakeController()
        await self.fake.start()
        self.controller = Controller("127.0.0.1", self.password, *self.fake.ports)
        self.controller.API_SCHEME = "http"
        self.controller.SETTLE = 0.01
        self.controller.RETRY_MIN = 0.05
        config = {"web_password": "web-pw", "mac": "00:11:22:33:44:55", "broadcast": "127.0.0.1"}
        app = server.make_app(self.controller, config)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.origin = {"Origin": f"http://{self.client.host}:{self.client.port}"}

    async def asyncTearDown(self):
        await self.client.close()
        self.fake.stop()

    async def login(self, password="web-pw"):
        response = await self.client.post(
            "/login", data={"password": password}, headers=self.origin, allow_redirects=False
        )
        if server.COOKIE in response.cookies:
            # The test client does not return Secure cookies over HTTP.
            self.auth = self.origin | {"Cookie": f"{server.COOKIE}={response.cookies[server.COOKIE].value}"}
        return response

    async def connected(self):
        await until(lambda: self.controller.state == "connected")
        await self.login()

    async def post(self, action):
        response = await self.client.post(f"/api/{action}", headers=self.auth)
        self.assertEqual(response.status, 204)

    async def viewer(self, encodings=(0, -223)):
        """Opens a VNC connection the way that noVNC does."""
        ws = await self.client.ws_connect("/ws", headers=self.auth)
        reader = asyncio.StreamReader()

        async def pump():
            async for message in ws:
                reader.feed_data(message.data)
            reader.feed_eof()

        self.pump = asyncio.create_task(pump())
        self.assertEqual(await reader.readexactly(12), b"RFB 003.008\n")
        # Split and joined messages must both work.
        await ws.send_bytes(b"RFB 003")
        await ws.send_bytes(b".008\n\x01\x01")
        await reader.readexactly(2 + 4)
        self.assertEqual(await reader.readexactly(4), struct.pack(">HH", 1024, 768))
        await reader.readexactly(20 + 5)
        await ws.send_bytes(b"\0\0\0\0" + struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16))
        await ws.send_bytes(struct.pack(f">BxH{len(encodings)}i", 2, len(encodings), *encodings))
        return ws, reader

    async def update(self, ws, reader, incremental):
        await ws.send_bytes(struct.pack(">BBHHHH", 3, incremental, 0, 0, 1024, 768))
        async with asyncio.timeout(5):
            _, count = struct.unpack(">BxH", await reader.readexactly(4))
            result = []
            for _ in range(count):
                x, y, w, h, encoding = struct.unpack(">HHHHi", await reader.readexactly(12))
                data = await reader.readexactly(w * h * 4) if encoding == 0 else b""
                result.append((x, y, w, h, encoding, data[:4]))
        return result

    def key(self, down, keysym):
        return struct.pack(">BBHI", 4, down, 0, keysym)

    async def test_two_viewers_share_one_session(self):
        await self.connected()
        self.assertEqual(self.fake.states, [3, 2])
        await until(lambda: self.controller.framebuffer[-1] or self.controller.framebuffer[-2])
        first, second = await self.viewer(), await self.viewer()
        for ws, reader in (first, second):
            full = await self.update(ws, reader, 0)
            self.assertEqual(len(full), 192)
            self.assertEqual({r[5] for r in full}, {b"\xff\0\0\xff", b"\0\0\xff\xff"})
        self.fake.tile(0, 0, 0xF800)
        self.fake.tile(128, 64, 0x07E0)
        for ws, reader in (first, second):
            self.assertEqual(await self.update(ws, reader, 1), [(128, 64, 64, 64, 0, b"\0\xff\0\xff")])
        self.assertEqual(self.fake.connections, 1)

    async def test_resize(self):
        await self.connected()
        ws, reader = await self.viewer()
        await self.update(ws, reader, 0)
        await until(lambda: self.controller.framebuffer[-2])
        self.fake.resize(720, 400)
        await until(lambda: self.controller.width == 720)
        rectangles = await self.update(ws, reader, 1)
        self.assertEqual(rectangles[0][:5], (0, 0, 720, 400, -223))
        self.assertEqual(rectangles[-1][:4], (704, 384, 16, 16))
        self.fake.tile(704, 384, 0xFFFF)
        self.assertEqual((await self.update(ws, reader, 1))[0][:4], (704, 384, 16, 16))

    async def test_keys_repeat_and_disconnect(self):
        await self.connected()
        ws, _ = await self.viewer()
        await ws.send_bytes(self.key(1, SHIFT) + self.key(1, 65) + self.key(1, 65) + self.key(0, 65))
        await until(lambda: len(self.fake.events) == 3)
        self.assertEqual(self.fake.events, [("key", 1, SHIFT), ("key", 1, 65), ("key", 0, 65)])
        await ws.close()
        await until(lambda: self.fake.events[-1] == ("key", 0, SHIFT))

    async def test_key_pacing(self):
        """A snapshot every 80 ms must show each press, also with fast typing."""
        await self.connected()
        ws, _ = await self.viewer()
        keys = [65, 65, 66, 67, 67]
        burst = [(d, k) for k in keys for d in (1, 0)] + [(1, SHIFT), (1, 68), (0, 68), (0, SHIFT)]
        await ws.send_bytes(b"".join(self.key(d, k) for d, k in burst))
        await until(lambda: len(self.fake.events) == len(burst))
        self.assertEqual([e[1:] for e in self.fake.events], burst)
        timed = list(zip(self.fake.times, burst))
        presses = [t for t, (down, k) in timed if down and k != SHIFT]
        same_key = [[t for t, (_, k) in timed if k == key] for key in {*keys, 68, SHIFT}]
        for times in (presses, *same_key):
            self.assertGreater(min(b - a for a, b in zip(times, times[1:])), 0.08)
        self.assertGreater(min(b - a for a, b in zip(self.fake.times, self.fake.times[1:])), 0.03)
        # A A needs two intervals, all other presses need one.
        self.assertLess(timed[-1][0] - timed[0][0], 1.1)

    async def test_shifted_character_waits_for_its_own_key(self):
        await self.connected()
        ws, _ = await self.viewer()
        for lower, upper in ("tT", "1!", "-_", "\\|", "'\""):
            self.fake.events.clear()
            self.fake.times.clear()
            burst = [(1, ord(lower)), (0, ord(lower)), (1, SHIFT), (1, ord(upper)), (0, ord(upper)), (0, SHIFT)]
            await ws.send_bytes(b"".join(self.key(d, k) for d, k in burst))
            await until(lambda: len(self.fake.events) == len(burst))
            self.assertGreater(self.fake.times[3] - self.fake.times[1], 0.08, upper)

    async def paste(self, text):
        return (await self.client.post("/api/paste", data=text, headers=self.auth)).status

    def typed(self):
        return "".join("\n" if k == 0xFF0D else chr(k) for _, down, k in self.fake.events if down)

    async def test_paste(self):
        self.assertEqual((await self.client.post("/api/paste", data="a", headers=self.origin)).status, 401)
        await self.connected()
        with self.assertNoLogs(level="INFO"):
            self.assertEqual(await self.paste("Ab !\r\n~x\r\n"), 204)
            self.assertEqual(await self.paste("second"), 409)
            await until(lambda: self.controller.paste_left == 0 and not self.controller.queue)
        await until(lambda: len(self.fake.events) == 14)
        self.assertEqual(self.typed(), "Ab !\n~x")
        self.assertEqual(await self.paste("caf\u00e9"), 400)
        self.assertEqual(await self.paste("a" * (server.PASTE_LIMIT + 1)), 400)

    async def test_cancelled_paste_leaves_no_key_down(self):
        await self.connected()
        self.assertEqual(await self.paste("abcdefghij" * 20), 204)
        await until(lambda: len(self.fake.events) > 5)
        await self.post("cancel-paste")
        await asyncio.sleep(0.4)
        count = len(self.fake.events)
        await asyncio.sleep(0.4)
        self.assertEqual(len(self.fake.events), count)
        self.assertEqual(count % 2, 0)
        self.assertLess(count, 20)
        self.assertEqual(self.controller.paste_left, 0)

    async def test_paste_stops_with_the_session(self):
        await self.connected()
        self.assertEqual(await self.paste("abcdefghij" * 20), 204)
        await until(lambda: len(self.fake.events) > 3)
        self.fake.writer.close()
        await until(lambda: self.fake.connections == 2 and self.controller.state == "connected")
        self.fake.events.clear()
        await asyncio.sleep(0.5)
        self.assertEqual((self.fake.events, self.controller.paste_left), ([], 0))

    async def test_pointer_is_off_by_default_and_merges_moves(self):
        await self.connected()
        ws, _ = await self.viewer()
        await ws.send_bytes(struct.pack(">BBHH", 5, 1, 7, 7) + self.key(1, 65) + self.key(0, 65))
        await until(lambda: len(self.fake.events) == 2)
        self.assertEqual({e[0] for e in self.fake.events}, {"key"}, "the mouse must be off by default")
        await self.post("mouse-on")
        moves = [(0, x, 5) for x in range(200)] + [(1, 199, 5), (0, 199, 5)]
        await ws.send_bytes(b"".join(struct.pack(">BBHH", 5, *m) for m in moves))
        await until(lambda: self.fake.events[-2:] == [("pointer", 1, 199, 5), ("pointer", 0, 199, 5)])
        self.assertLess(len(self.fake.events), 20)

    async def test_release_keys_and_ctrl_alt_del(self):
        await self.connected()
        ws, _ = await self.viewer()
        await ws.send_bytes(self.key(1, 97))
        await until(lambda: self.fake.events)
        await self.post("release-keys")
        await until(lambda: ("key", 0, 97) in self.fake.events and ("key", 0, DELETE) in self.fake.events)
        self.fake.events.clear()
        await self.post("ctrl-alt-del")
        combo = [("key", d, k) for d, keys in ((1, (CTRL_L, ALT_L, DELETE)), (0, (DELETE, ALT_L, CTRL_L))) for k in keys]
        await until(lambda: len(self.fake.events) >= 6)
        self.assertEqual(self.fake.events[:6], combo)
        await until(lambda: self.fake.events.count(("key", 0, CTRL_L)) == 2)

    async def test_reconnects_after_a_lost_session(self):
        await self.connected()
        self.fake.writer.close()
        await until(lambda: self.fake.connections == 2 and self.controller.state == "connected")
        self.assertEqual(self.fake.states, [3, 2, 3, 2])

    async def test_release_and_connect(self):
        await self.connected()
        await self.post("release")
        await until(lambda: self.controller.state == "released")
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.connections, 1)
        await self.post("connect")
        await until(lambda: self.controller.state == "connected")
        self.assertEqual(self.fake.connections, 2)

    async def test_power_actions(self):
        await self.connected()
        for name in ("reset", "power-button", "hard-off"):
            await self.post(name)
        self.assertEqual(
            self.fake.api_calls,
            ["reg_stok", "reboot_pc", "reg_stok", "power_on_pc", "reg_stok", "power_off_pc"],
        )
        self.assertEqual(self.controller.state, "connected", "the KVM session must survive")

    async def test_power_works_without_a_kvm_session(self):
        """A machine that needs a reset is exactly where the KVM can be dead."""
        await self.connected()
        await self.post("release")
        await until(lambda: self.controller.state == "released")
        await self.post("reset")
        self.assertEqual(self.fake.api_calls[-1], "reboot_pc")

    async def test_a_rejected_api_login_is_reported_and_not_repeated(self):
        await self.connected()
        self.fake.password = "Changed12"
        response = await self.client.post("/api/reset", headers=self.auth)
        self.assertEqual(response.status, 502)
        self.assertIn("rejected the password", await response.text())
        self.assertEqual((self.fake.api_logins, self.fake.api_rejected), (1, 1))
        self.assertEqual(self.fake.api_calls, [])

    async def test_unknown_action_is_refused(self):
        await self.connected()
        self.assertEqual((await self.client.post("/api/power", headers=self.auth)).status, 404)
        self.assertEqual(self.fake.api_calls, [])

    async def test_access_control(self):
        for path, status in (("/", 303), ("/api/status", 401), ("/ws", 401), ("/static/app.js", 401)):
            response = await self.client.get(path, allow_redirects=False)
            self.assertEqual(response.status, status, path)
        self.assertEqual((await self.client.post("/api/connect", headers=self.origin)).status, 401)
        response = await self.login("wrong")
        self.assertEqual(response.headers["Location"], "/login?failed")
        self.assertNotIn(server.COOKIE, response.cookies)
        self.assertEqual((await self.login()).headers["Location"], "/")
        other = self.auth | {"Origin": "https://evil.example"}
        self.assertEqual((await self.client.post("/api/release", headers=other)).status, 403)
        with self.assertRaises(WSServerHandshakeError) as caught:
            await self.client.ws_connect("/ws", headers=other)
        self.assertEqual(caught.exception.status, 403)
        await self.post("wake")
        await self.post("logout")
        self.assertEqual((await self.client.get("/api/status", headers=self.auth)).status, 401)


class RejectedLoginTest(KvmTest):
    password = "WrongPass12"

    async def test_one_attempt_until_a_person_connects(self):
        await until(lambda: self.controller.state == "login-rejected")
        await asyncio.sleep(0.5)
        self.assertEqual((self.fake.logins, self.fake.rejected), (1, 1))
        await self.login()
        await self.post("connect")
        await until(lambda: self.fake.logins == 2 and self.controller.state == "login-rejected")
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.logins, 2)


# The inherited tests need a good password.
for name in [n for n in dir(KvmTest) if n.startswith("test_")]:
    setattr(RejectedLoginTest, name, None)

if __name__ == "__main__":
    unittest.main()
