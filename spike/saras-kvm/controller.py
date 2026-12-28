"""Session with the RTL8117 management controller: WS-Management turns the KVM
on, then the controller serves one VNC connection."""

import asyncio
import collections
import contextlib
import hashlib
import http.client
import logging
import os
import re
import socket
import struct
import time
import uuid

import asusapi

log = logging.getLogger("controller")

CIM = "http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_KVMRedirectionSAP"
ANONYMOUS = "http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous"
KVM_ON, KVM_OFF = 2, 3

RAW, DESKTOP_SIZE = 0, -223
CELL = 64

CTRL_L, ALT_L, DELETE = 0xFFE3, 0xFFE9, 0xFFFF
# Shift, Control, Meta, Alt, Super (left and right) and ISO_Level3_Shift.
MODIFIERS = (0xFFE1, 0xFFE2, 0xFFE3, 0xFFE4, 0xFFE7, 0xFFE8, 0xFFE9, 0xFFEA, 0xFFEB, 0xFFEC, 0xFE03)
# Characters that share a physical key on the US layout of the controller.
SHIFTED = dict(zip(b'~!@#$%^&*()_+{}|:"<>?', b"`1234567890-=[]\\;',./"))

TYPED_KEYS = {"\n": 0xFF0D, "\t": 0xFF09} | {chr(c): c for c in range(0x20, 0x7F)}


def physical_key(keysym):
    if ord("A") <= keysym <= ord("Z"):
        return keysym + 32
    return SHIFTED.get(keysym, keysym)


class LoginRejected(Exception):
    pass


class ProtocolError(Exception):
    pass


def _envelope(host, port, state):
    selectors = {
        # The same value in every capture, across restarts of the controller.
        "Name": "KVMSAP:2149449728",
        "__cimnamespace": "root/interop",
        "SystemName": host,
        "SystemCreationClassName": "CIM_ComputerSystem",
        "CreationClassName": "CIM_KVMRedirectionSAP",
    }
    must = 's:mustUnderstand="true"'
    selector_xml = "".join(
        f'<wsman:Selector Name="{k}">{v}</wsman:Selector>' for k, v in selectors.items()
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:wsman="http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd" '
        f'xmlns:n1="{CIM}"><s:Header>'
        f"<wsa:Action {must}>{CIM}/RequestStateChange</wsa:Action>"
        f"<wsa:To {must}>http://{host}:{port}/wsman</wsa:To>"
        f"<wsman:ResourceURI {must}>{CIM}</wsman:ResourceURI>"
        f"<wsa:MessageID {must}>uuid:{uuid.uuid4()}</wsa:MessageID>"
        f"<wsa:ReplyTo><wsa:Address>{ANONYMOUS}</wsa:Address></wsa:ReplyTo>"
        f"<wsman:SelectorSet>{selector_xml}</wsman:SelectorSet></s:Header>"
        "<s:Body><n1:RequestStateChange_INPUT>"
        f"<n1:RequestedState>{state}</n1:RequestedState>"
        "<n1:TimeoutPeriod>00000000000000.000000:000</n1:TimeoutPeriod>"
        "</n1:RequestStateChange_INPUT></s:Body></s:Envelope>\n"
    ).encode()


def _post(conn, body, auth=None):
    headers = {"Content-Type": "application/soap+xml;charset=UTF-8", "User-Agent": "Openwsman"}
    if auth:
        headers["Authorization"] = auth
    conn.request("POST", "/wsman", body, headers)
    response = conn.getresponse()
    return response.status, response.getheader("WWW-Authenticate") or "", response.read()


def set_kvm(host, port, password, state):
    """Sends one RequestStateChange, with exactly one login attempt."""

    def md5(text):
        return hashlib.md5(text.encode()).hexdigest()

    with contextlib.closing(http.client.HTTPConnection(host, port, timeout=10)) as conn:
        status, challenge, _ = _post(conn, b"")
        fields = dict(re.findall(r'(\w+)="?([^",]*)"?', challenge))
        if status != 401 or not {"realm", "nonce"} <= fields.keys():
            raise ProtocolError(f"unexpected login challenge (HTTP {status})")

        cnonce = os.urandom(8).hex()
        ha1 = md5(f"root:{fields['realm']}:{password}")
        response = md5(f"{ha1}:{fields['nonce']}:00000001:{cnonce}:auth:{md5('POST:/wsman')}")
        auth = (
            f'Digest username="root", realm="{fields["realm"]}", nonce="{fields["nonce"]}", '
            f'uri="/wsman", cnonce="{cnonce}", nc=00000001, qop=auth, response="{response}"'
        )
        if "opaque" in fields:
            auth += f', opaque="{fields["opaque"]}"'
        status, _, body = _post(conn, _envelope(host, port, state), auth)

    if status == 401:
        raise LoginRejected
    result = re.search(rb"ReturnValue>(\d+)<", body)
    if status != 200 or not result or result.group(1) != b"0":
        raise ProtocolError(f"KVM state change to {state} failed (HTTP {status})")


def rgbx_table(pixel_format):
    """Maps each 16-bit pixel of the controller to the 4 bytes that noVNC asks for."""
    bpp, _, big_endian, true_color, *maxima, rs, gs, bs = struct.unpack(">BBBBHHHBBB3x", pixel_format)
    if bpp != 16 or big_endian or not true_color:
        raise ProtocolError(f"unsupported pixel format {pixel_format.hex()}")
    channels = list(zip(maxima, (rs, gs, bs)))
    return [
        bytes([(p >> shift & top) * 255 // top for top, shift in channels]) + b"\xff"
        for p in range(1 << 16)
    ]


class Controller:
    """Keeps the only KVM session alive and fans it out to viewers.

    The controller serves one session and presents a dead USB keyboard until
    the session starts, so the BIOS sees a keyboard only if this session is
    already open when the host restarts.
    """

    # The vendor API is HTTPS on the real controller, plain HTTP in the tests.
    API_SCHEME = "https"
    # The controller passes on snapshots of the pressed keys, so a state that is
    # shorter than this can get lost.
    KEY_INTERVAL = 0.1
    # It also drops events from a burst of three or more.
    EVENT_INTERVAL = 0.04
    POINTER_INTERVAL = 0.02
    SETTLE = 1.0
    RETRY_MIN, RETRY_MAX = 5, 60

    def __init__(self, host, password, wsman_port=623, vnc_port=5900, api_port=443):
        self.host, self.password = host, password
        self.wsman_port, self.vnc_port = wsman_port, vnc_port
        self.api_port = api_port
        self.width, self.height = 1024, 768
        self.framebuffer = bytearray(self.width * self.height * 2)
        self.table = rgbx_table(bytes.fromhex("10100001001f003f001f0b0500000000"))
        self.viewers = set()
        self.held = {}
        # Linux does not read the mouse on a text console. The first unread
        # mouse report then blocks the keyboard reports behind it.
        self.mouse = False
        self.paste_left = 0
        self.queue = collections.deque()
        self.queued = asyncio.Event()
        self.wanted = True
        self.wake = asyncio.Event()
        self.writer = None
        self.state, self.detail = "connecting", ""

    def set_state(self, state, detail=""):
        if (state, detail) != (self.state, self.detail):
            log.info("%s %s", state, detail)
        self.state, self.detail = state, detail

    def connect(self):
        self.wanted = True
        self.wake.set()

    async def release(self):
        """Gives up the session, so that ACCE can open its own."""
        self.wanted = False
        self.wake.set()
        if self.writer:
            self.release_keys()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(3):
                    while self.queue and self.writer:
                        await asyncio.sleep(0.05)
        if self.writer:
            self.writer.close()

    async def run(self):
        delay = self.RETRY_MIN
        while True:
            if not self.wanted:
                if self.state != "login-rejected":
                    self.set_state("released")
                self.wake.clear()
                await self.wake.wait()
                delay = self.RETRY_MIN
                continue
            started = time.monotonic()
            try:
                self.set_state("connecting")
                await self._session()
            except LoginRejected:
                # More tries could lock the controller, so a person must decide.
                self.set_state("login-rejected", "the controller rejected the password")
                self.wanted = False
                continue
            except Exception as e:
                if not self.wanted:
                    continue
                self.set_state("offline", str(e) or type(e).__name__)
            delay = self.RETRY_MIN if time.monotonic() - started > 120 else min(delay * 2, self.RETRY_MAX)
            self.wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), delay)

    async def _session(self):
        for state in (KVM_OFF, KVM_ON):
            await asyncio.to_thread(set_kvm, self.host, self.wsman_port, self.password, state)
            await asyncio.sleep(self.SETTLE)
        if not self.wanted:
            return
        async with asyncio.timeout(10):
            reader, writer = await asyncio.open_connection(self.host, self.vnc_port)
        try:
            self._keep_alive(writer.get_extra_info("socket"))
            async with asyncio.timeout(10):
                await self._handshake(reader, writer)
            self.writer = writer
            self.set_state("connected")
            sender = asyncio.create_task(self._send_input(writer))
            try:
                while True:
                    await self._read_message(reader)
            finally:
                sender.cancel()
        finally:
            self.writer = None
            self.held.clear()
            self.queue.clear()
            writer.close()

    @staticmethod
    def _keep_alive(sock):
        # The controller leaves the network for about 40 s while the host
        # restarts, and the session survives that. Do not give up before.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 15)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 12)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 135_000)

    async def _handshake(self, reader, writer):
        banner = await reader.readexactly(12)
        if not banner.startswith(b"RFB "):
            raise ProtocolError("no VNC banner")
        # The controller sends "RFB 003.00R" and expects it back.
        writer.write(banner)
        kinds = await reader.readexactly((await reader.readexactly(1))[0])
        if 1 not in kinds:
            raise ProtocolError(f"unsupported VNC security types {list(kinds)}")
        writer.write(b"\x01")
        if await reader.readexactly(4) != bytes(4):
            raise ProtocolError("VNC security handshake failed")
        writer.write(b"\x01")
        width, height, pixel_format, name_length = struct.unpack(">HH16sI", await reader.readexactly(24))
        await reader.readexactly(name_length)
        self.table = rgbx_table(pixel_format)
        self._resize(width, height)
        writer.write(struct.pack(">BxHii", 2, 2, RAW, DESKTOP_SIZE))
        await writer.drain()

    def _resize(self, width, height):
        self.width, self.height = width, height
        self.framebuffer = bytearray(width * height * 2)
        for viewer in self.viewers:
            viewer.resized()

    async def _read_message(self, reader):
        kind = (await reader.readexactly(1))[0]
        if kind == 0:
            for _ in range(struct.unpack(">xH", await reader.readexactly(3))[0]):
                await self._read_rectangle(reader)
        elif kind == 2:
            pass
        elif kind == 3:
            await reader.readexactly(struct.unpack(">3xI", await reader.readexactly(7))[0])
        else:
            raise ProtocolError(f"unknown VNC message {kind}")

    async def _read_rectangle(self, reader):
        x, y, w, h, encoding = struct.unpack(">HHHHi", await reader.readexactly(12))
        if encoding == DESKTOP_SIZE:
            self._resize(w, h)
            return
        if encoding != RAW:
            raise ProtocolError(f"unsupported VNC encoding {encoding}")
        data = await reader.readexactly(w * h * 2)
        # Tiles can reach past the edge of the screen.
        width, height = min(w, self.width - x), min(h, self.height - y)
        changed = False
        for row in range(height):
            start = ((y + row) * self.width + x) * 2
            line = data[row * w * 2 : (row * w + width) * 2]
            if width > 0 and self.framebuffer[start : start + width * 2] != line:
                self.framebuffer[start : start + width * 2] = line
                changed = True
        if changed:
            for viewer in self.viewers:
                viewer.changed(x, y, width, height)

    def pixels(self, x, y, w, h):
        rows = []
        for row in range(y, y + h):
            start = (row * self.width + x) * 2
            line = memoryview(self.framebuffer)[start : start + w * 2].cast("H")
            rows.extend(map(self.table.__getitem__, line))
        return b"".join(rows)

    def _enqueue(self, event):
        if self.writer:
            self.queue.append(event)
            self.queued.set()

    def key(self, viewer, down, keysym):
        """The host repeats held keys itself, so repeated presses are dropped."""
        if down and self.writer and keysym not in self.held:
            self.held[keysym] = viewer
        elif down or self.held.pop(keysym, None) is None:
            return
        self._enqueue(struct.pack(">BBHI", 4, down, 0, keysym))

    def pointer(self, buttons, x, y):
        if not self.mouse:
            return
        event = struct.pack(">BBHH", 5, buttons, min(x, self.width - 1), min(y, self.height - 1))
        if self.queue and self.queue[-1][:2] == event[:2]:
            self.queue[-1] = event
        else:
            self._enqueue(event)

    def release_viewer(self, viewer):
        for keysym in [k for k, v in self.held.items() if v is viewer]:
            self.key(viewer, 0, keysym)

    async def power(self, action):
        """Switches the machine. This path does not need the KVM session."""
        await asyncio.to_thread(
            asusapi.power, self.host, self.password, action,
            port=self.api_port, scheme=self.API_SCHEME,
        )
        log.info("power action %s sent", action)

    async def paste(self, text):
        """Types the text. Queues one key at a time, so that a cancel leaves no key down."""
        writer = self.writer
        try:
            for left, character in zip(range(len(text), 0, -1), text):
                self.paste_left = left
                while len(self.queue) > 1 and self.writer is writer:
                    await asyncio.sleep(0.01)
                if not writer or self.writer is not writer:
                    return
                for down in (1, 0):
                    self._enqueue(struct.pack(">BBHI", 4, down, 0, TYPED_KEYS[character]))
        finally:
            self.paste_left = 0

    def release_keys(self):
        for keysym in list(self.held):
            self.key(None, 0, keysym)
        self._release_unheld()

    def _release_unheld(self):
        for keysym in (*MODIFIERS, DELETE):
            if keysym not in self.held:
                self._enqueue(struct.pack(">BBHI", 4, 0, 0, keysym))

    async def ctrl_alt_del(self):
        combo = (CTRL_L, ALT_L, DELETE)
        for down, keys in ((1, combo), (0, combo[::-1])):
            for keysym in keys:
                self._enqueue(struct.pack(">BBHI", 4, down, 0, keysym))
        # The restart can swallow the releases. The keys then stay down in the
        # controller and restart the host again when it has booted.
        for delay in (2, 5, 10, 15, 30):
            await asyncio.sleep(delay)
            self._release_unheld()

    async def _send_input(self, writer):
        changed = {}
        last_press = 0
        while True:
            self.queued.clear()
            while self.queue:
                event = self.queue.popleft()
                if event[0] == 5:
                    writer.write(event)
                    await asyncio.sleep(self.POINTER_INTERVAL)
                    continue
                _, down, keysym = struct.unpack(">BBxxI", event)
                modifier = keysym in MODIFIERS
                # Only these need their own snapshot: a second change of one
                # key, and a press or modifier that follows another press.
                key = physical_key(keysym)
                previous = changed.get(key, 0)
                if down or modifier:
                    previous = max(previous, last_press)
                await asyncio.sleep(max(0, previous + self.KEY_INTERVAL - time.monotonic()))
                writer.write(event)
                changed[key] = time.monotonic()
                if down and not modifier:
                    last_press = changed[key]
                await asyncio.sleep(self.EVENT_INTERVAL)
            await self.queued.wait()
