"""The vendor API of the RTL8117, which LuCI serves over HTTPS on port 443.

Power is only available here. The standard WS-Management service on port 623
answers the power classes but does not act on them, see README.md.

The controller presents a self-signed certificate that nothing can verify, and
its TLS is old enough that a current library refuses it by default. Both are
relaxed here. That gives away little: the same password already travels over
plain HTTP on port 623, so the protection of this link was never the thing
that keeps the controller safe. The network it sits on is.
"""

import http.client
import json
import re
import ssl
import urllib.parse
import uuid

# power_on_pc is a short press of the power button, so it starts a machine
# that is off and asks a running machine to shut down cleanly.
POWER_ENDPOINTS = {"power-button": "power_on_pc", "reset": "reboot_pc", "hard-off": "power_off_pc"}


class ApiError(Exception):
    pass


class LoginRejected(ApiError):
    pass


class Api:
    """One login and the calls that follow it.

    The login is tried exactly once. More tries could lock the controller out,
    and an earlier lockout needed a jumper on the board to clear.
    """

    def __init__(self, host, password, port=443, scheme="https", timeout=15):
        self.host, self.password, self.port = host, password, port
        self.scheme, self.timeout = scheme, timeout
        self.token = self.cookie = None

    @staticmethod
    def _tls_context():
        context = ssl._create_unverified_context()
        context.minimum_version = ssl.TLSVersion.TLSv1
        # The controller offers only ciphers that a current library rates as
        # too weak, so it refuses the handshake at the default level.
        context.set_ciphers("ALL:@SECLEVEL=0")
        return context

    def _connect(self):
        if self.scheme == "https":
            return http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=self._tls_context()
            )
        return http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)

    def _request(self, method, path, body=None):
        connection = self._connect()
        try:
            headers = {"Cookie": self.cookie} if self.cookie else {}
            if body is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def login(self):
        form = urllib.parse.urlencode({"luci_username": "root", "luci_password": self.password})
        status, headers, _ = self._request("POST", "/cgi-bin/luci", form)
        token = re.search(r"stok=([^/;&\"']+)", headers.get("Location", ""))
        if not token:
            raise LoginRejected(f"the controller rejected the password (HTTP {status})")
        self.token = token.group(1)
        self.cookie = headers.get("Set-Cookie", "").split(";")[0]
        # Without this the controller answers "Inconsistent IP address".
        self.call("reg_stok", appuid=str(uuid.uuid4()))
        return self

    def call(self, endpoint, **parameters):
        if not self.token:
            raise ApiError("not logged in")
        query = "?" + urllib.parse.urlencode(parameters) if parameters else ""
        path = f"/cgi-bin/luci/;stok={self.token}/apiasus/{endpoint}{query}"
        status, _, body = self._request("GET", path)
        if status != 200:
            raise ApiError(f"{endpoint} answered HTTP {status}")
        try:
            answer = json.loads(body)
        except ValueError:
            raise ApiError(f"{endpoint} did not answer with JSON") from None
        if answer.get("code") != 0:
            raise ApiError(f"{endpoint}: {answer.get('message', 'refused')}")
        return answer.get("data")


def power(host, password, action, **options):
    """Switches the machine. See POWER_ENDPOINTS for the actions."""
    return Api(host, password, **options).login().call(POWER_ENDPOINTS[action])
