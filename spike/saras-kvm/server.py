"""Browser console for the RTL8117 KVM: noVNC behind a login."""

import asyncio
import contextlib
import hmac
import logging
import os
import pathlib
import secrets
import socket
import struct
import time

from aiohttp import WSMsgType, web

from asusapi import POWER_ENDPOINTS
from controller import CELL, DESKTOP_SIZE, RAW, TYPED_KEYS, Controller

HERE = pathlib.Path(__file__).parent
COOKIE = "__Host-kvm"
SESSION_SECONDS = 12 * 3600
PASTE_LIMIT = 2000
CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
)

controller_key = web.AppKey("controller", Controller)
config_key = web.AppKey("config", dict)
sessions_key = web.AppKey("sessions", dict)
throttle_key = web.AppKey("throttle", asyncio.Lock)
tasks_key = web.AppKey("tasks", set)
paste_key = web.AppKey("paste", dict)

routes = web.RouteTableDef()


class Viewer:
    """One browser, served as a standard RFB 3.8 server over a WebSocket."""

    def __init__(self, controller, ws):
        self.controller, self.ws = controller, ws
        self.reader = asyncio.StreamReader()
        self.dirty = set()
        self.requested = self.size_changed = self.can_resize = False
        self.event = asyncio.Event()

    def changed(self, x, y, w, h):
        for row in range(y // CELL, (y + h - 1) // CELL + 1):
            for column in range(x // CELL, (x + w - 1) // CELL + 1):
                self.dirty.add((row, column))
        self.event.set()

    def resized(self):
        self.size_changed = True
        self.dirty.clear()
        self.changed(0, 0, self.controller.width, self.controller.height)

    async def serve(self):
        self.controller.viewers.add(self)
        tasks = [asyncio.create_task(t) for t in (self._receive(), self._protocol(), self._updates())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                with contextlib.suppress(EOFError, ConnectionError):
                    task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.controller.viewers.discard(self)
            self.controller.release_viewer(self)

    async def _receive(self):
        async for message in self.ws:
            if message.type != WSMsgType.BINARY:
                break
            self.reader.feed_data(message.data)
        self.reader.feed_eof()

    async def _protocol(self):
        read = self.reader.readexactly
        await self.ws.send_bytes(b"RFB 003.008\n")
        await read(12)
        await self.ws.send_bytes(b"\x01\x01")
        await read(1)
        await self.ws.send_bytes(bytes(4))
        await read(1)
        width, height = self.controller.width, self.controller.height
        pixel_format = struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16)
        await self.ws.send_bytes(struct.pack(">HH16sI", width, height, pixel_format, 5) + b"saras")
        self.size_changed = False
        while True:
            kind = (await read(1))[0]
            if kind == 0:
                if (await read(19))[3:16] != pixel_format[:13]:
                    raise ConnectionError("unsupported pixel format")
            elif kind == 2:
                count = struct.unpack(">xH", await read(3))[0]
                self.can_resize = DESKTOP_SIZE in struct.unpack(f">{count}i", await read(count * 4))
            elif kind == 3:
                incremental, *_ = struct.unpack(">BHHHH", await read(9))
                if not incremental:
                    self.changed(0, 0, self.controller.width, self.controller.height)
                self.requested = True
                self.event.set()
            elif kind == 4:
                down, keysym = struct.unpack(">BxxI", await read(7))
                self.controller.key(self, int(bool(down)), keysym)
            elif kind == 5:
                self.controller.pointer(*struct.unpack(">BHH", await read(5)))
            elif kind == 6:
                await read(struct.unpack(">3xI", await read(7))[0])
            else:
                raise ConnectionError(f"unknown client message {kind}")

    async def _updates(self):
        while True:
            await self.event.wait()
            self.event.clear()
            if not self.requested or not self.dirty:
                continue
            if self.size_changed and not self.can_resize:
                raise ConnectionError("client cannot resize")
            c = self.controller
            rectangles = []
            if self.size_changed:
                rectangles.append(struct.pack(">HHHHi", 0, 0, c.width, c.height, DESKTOP_SIZE))
            for row, column in sorted(self.dirty):
                x, y = column * CELL, row * CELL
                w, h = min(CELL, c.width - x), min(CELL, c.height - y)
                rectangles.append(struct.pack(">HHHHi", x, y, w, h, RAW) + c.pixels(x, y, w, h))
            self.dirty.clear()
            self.requested = self.size_changed = False
            await self.ws.send_bytes(struct.pack(">BxH", 0, len(rectangles)) + b"".join(rectangles))


def logged_in(request):
    expiry = request.app[sessions_key].get(request.cookies.get(COOKIE, ""), 0)
    return expiry > time.time()


@web.middleware
async def guard(request, handler):
    public = request.path in ("/login", "/healthz", "/static/style.css")
    if not public and not logged_in(request):
        if request.path == "/":
            raise web.HTTPSeeOther("/login")
        raise web.HTTPUnauthorized
    if request.method == "POST" or request.path == "/ws":
        if request.headers.get("Origin", "").partition("://")[2] != request.host:
            raise web.HTTPForbidden(text="wrong origin")
    return await handler(request)


async def add_headers(_request, response):
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-cache"


@routes.get("/healthz")
async def healthz(_request):
    return web.Response(text="ok")


@routes.get("/login")
async def login_page(_request):
    return web.FileResponse(HERE / "static/login.html")


@routes.post("/login")
async def login(request):
    given = str((await request.post()).get("password", ""))
    # One at a time, so that parallel guesses do not avoid the delay.
    async with request.app[throttle_key]:
        if not hmac.compare_digest(given.encode(), request.app[config_key]["web_password"].encode()):
            logging.warning("failed login")
            await asyncio.sleep(1)
            raise web.HTTPSeeOther("/login?failed")
    sessions = request.app[sessions_key]
    for token in [t for t, expiry in sessions.items() if expiry <= time.time()]:
        del sessions[token]
    token = secrets.token_urlsafe(32)
    sessions[token] = time.time() + SESSION_SECONDS
    response = web.HTTPSeeOther("/")
    response.set_cookie(
        COOKIE, token, max_age=SESSION_SECONDS, path="/", secure=True, httponly=True, samesite="Strict"
    )
    raise response


@routes.get("/")
async def index(_request):
    return web.FileResponse(HERE / "static/index.html")


@routes.get("/api/status")
async def status(request):
    c = request.app[controller_key]
    return web.json_response(
        {"state": c.state, "detail": c.detail, "viewers": len(c.viewers), "mouse": c.mouse, "paste_left": c.paste_left}
    )


def start(app, coroutine):
    task = asyncio.create_task(coroutine)
    app[tasks_key].add(task)
    task.add_done_callback(app[tasks_key].discard)
    return task


def cancel_paste(app):
    if task := app[paste_key].get("task"):
        task.cancel()


# Before the general route, which would match first.
@routes.post("/api/paste")
async def paste(request):
    app = request.app
    c = app[controller_key]
    text = (await request.text()).replace("\r\n", "\n").rstrip("\n")
    if len(text) > PASTE_LIMIT:
        raise web.HTTPBadRequest(text=f"The text is longer than {PASTE_LIMIT} characters.")
    if not set(text) <= TYPED_KEYS.keys():
        raise web.HTTPBadRequest(text="The text has characters that are not on a US keyboard.")
    if c.state != "connected" or c.paste_left:
        raise web.HTTPConflict(text="The console is not connected, or a paste is in progress.")
    app[paste_key]["task"] = start(app, c.paste(text))
    return web.Response(status=204)


@routes.post("/api/{action}")
async def action(request):
    app = request.app
    c = app[controller_key]
    match request.match_info["action"]:
        case "logout":
            app[sessions_key].pop(request.cookies[COOKIE], None)
        case "connect":
            c.connect()
        case "release":
            cancel_paste(app)
            await c.release()
        case "mouse-on" | "mouse-off" as name:
            c.mouse = name == "mouse-on"
        case "cancel-paste" | "release-keys" as name:
            cancel_paste(app)
            if name == "release-keys":
                c.release_keys()
        case "ctrl-alt-del":
            start(app, c.ctrl_alt_del())
        case "wake":
            wake(app[config_key]["mac"], app[config_key]["broadcast"])
        case name if name in POWER_ENDPOINTS:
            try:
                await c.power(name)
            except Exception as e:
                raise web.HTTPBadGateway(text=str(e)) from e
        case _:
            raise web.HTTPNotFound
    return web.Response(status=204)


def wake(mac, broadcast):
    packet = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(packet, (broadcast, 9))


@routes.get("/ws")
async def websocket(request):
    ws = web.WebSocketResponse(heartbeat=20, compress=True)
    await ws.prepare(request)
    await Viewer(request.app[controller_key], ws).serve()
    await ws.close()
    return ws


async def keep_session(app):
    task = asyncio.create_task(app[controller_key].run())
    yield
    for t in (task, *app[tasks_key]):
        t.cancel()
    await asyncio.gather(task, return_exceptions=True)


def make_app(controller, config, novnc=HERE / "novnc"):
    app = web.Application(middlewares=[guard])
    app[controller_key], app[config_key] = controller, config
    app[sessions_key], app[tasks_key], app[paste_key], app[throttle_key] = {}, set(), {}, asyncio.Lock()
    app.on_response_prepare.append(add_headers)
    app.cleanup_ctx.append(keep_session)
    app.add_routes(routes)
    app.router.add_static("/static", HERE / "static")
    if novnc.exists():
        app.router.add_static("/novnc", novnc)
    return app


async def main_app():
    def secret(name):
        value = pathlib.Path("/run/secrets", name).read_text().strip()
        if not value:
            raise SystemExit(f"secret {name} is empty")
        return value

    env = os.environ
    controller = Controller(
        env["CONTROLLER_HOST"],
        secret("rtl8117_password"),
        int(env.get("CONTROLLER_WSMAN_PORT", 623)),
        int(env.get("CONTROLLER_VNC_PORT", 5900)),
        int(env.get("CONTROLLER_API_PORT", 443)),
    )
    config = {
        "web_password": secret("saras_kvm_web_password"),
        "mac": env["WAKE_MAC"],
        "broadcast": env["WAKE_BROADCAST"],
    }
    return make_app(controller, config)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    web.run_app(
        main_app(),
        host=os.environ.get("LISTEN_HOST", "127.0.0.1"),
        port=int(os.environ.get("LISTEN_PORT", 8017)),
        access_log=None,
    )
