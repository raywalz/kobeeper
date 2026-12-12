"""Device-facing HTTP/JSON API. See docs/bridge-api.md."""

from __future__ import annotations

import hmac
import json
import logging
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import __version__, render
from .core import Bridge, BridgeError
from .files import FileError
from .images import ImageError
from .update import UpdateError, plugin_file, plugin_manifest

log = logging.getLogger("beeperbridge.http")

MAX_WAIT = 120.0
MAX_BODY = 64 * 1024


def _int(q: dict, key: str, default=None, lo=None, hi=None):
    if key not in q:
        return default
    try:
        v = int(q[key][0])
    except ValueError:
        raise BridgeError(400, f"{key} must be an integer") from None
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _str(q: dict, key: str) -> str | None:
    v = q.get(key, [""])[0]
    return v or None


def _flag(q: dict, key: str) -> bool:
    return q.get(key, ["0"])[0] in ("1", "true", "yes")


def make_handler(bridge: Bridge, device_token: str, restart=None):
    routes = [
        ("GET", re.compile(r"^/v1/health$"), "health"),
        ("GET", re.compile(r"^/v1/chats$"), "list"),
        ("GET", re.compile(r"^/v1/chats/wait$"), "list_wait"),
        ("GET", re.compile(r"^/v1/chats/(\w+)$"), "view"),
        ("GET", re.compile(r"^/v1/chats/(\w+)/wait$"), "wait"),
        ("POST", re.compile(r"^/v1/chats/(\w+)/send$"), "send"),
        ("POST", re.compile(r"^/v1/chats/(\w+)/(read|unread|archive|unarchive)$"), "action"),
        ("POST", re.compile(r"^/v1/chats/(\w+)/react$"), "react"),
        ("GET", re.compile(r"^/v1/img/(\w+)(?:\.jpg)?$"), "image"),
        ("GET", re.compile(r"^/v1/file/(\w+)(?:\.pdf)?$"), "file"),
        ("GET", re.compile(r"^/v1/ring$"), "ring"),
        ("GET", re.compile(r"^/v1/ring/settings$"), "ring_settings"),
        ("POST", re.compile(r"^/v1/ring/settings$"), "set_ring_settings"),
        ("GET", re.compile(r"^/v1/update$"), "update_info"),
        ("POST", re.compile(r"^/v1/update$"), "update"),
        ("GET", re.compile(r"^/v1/plugin$"), "plugin"),
        ("GET", re.compile(r"^/v1/plugin/files/([\w.-]+)$"), "plugin_file"),
    ]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = f"beeperbridge/{__version__}"

        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("content-length", str(len(data)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send_bytes(self, data: bytes, ctype: str, cache: str = "private, max-age=86400") -> None:
            self.send_response(200)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(data)))
            self.send_header("cache-control", cache)
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            if not device_token:
                return True
            header = self.headers.get("authorization", "")
            return hmac.compare_digest(header.encode(), f"Bearer {device_token}".encode())

        def _read_body(self) -> None:
            """Read the whole body up front, whether or not the route wants it: unread bytes
            would be taken for the next request on this (kept-alive) connection."""
            n = int(self.headers.get("content-length") or 0)
            if n > MAX_BODY:
                self.close_connection = True
                raise BridgeError(413, "body too large")
            self._raw_body = self.rfile.read(n) if n else b""

        def _body(self) -> dict:
            if not self._raw_body:
                return {}
            try:
                body = json.loads(self._raw_body)
            except json.JSONDecodeError:
                raise BridgeError(400, "body is not JSON") from None
            if not isinstance(body, dict):
                raise BridgeError(400, "body must be a JSON object")
            return body

        def _dispatch(self, method: str) -> None:
            url = urlsplit(self.path)
            q = parse_qs(url.query)
            try:
                self._read_body()
            except BridgeError as e:
                self._send(e.status, {"error": str(e)})
                return
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            # Emoji as pictures for devices with the emoji font (render.RAW_EMOJI).
            render.RAW_EMOJI.set(_flag(q, "emoji"))
            for m, pattern, name in routes:
                match = pattern.match(url.path)
                if m == method and match:
                    try:
                        result = getattr(self, "r_" + name)(q, *match.groups())
                        if isinstance(result, tuple):  # (bytes, content type[, cache-control])
                            self._send_bytes(*result)
                        else:
                            self._send(200, result)
                    except (BridgeError, ImageError, FileError) as e:
                        self._send(e.status, {"error": str(e)})
                    except UpdateError as e:
                        self._send(409, {"error": str(e)})
                    except Exception as e:
                        log.exception("request failed")
                        self._send(502, {"error": f"request failed: {e}"})
                    return
            self._send(404, {"error": "not found"})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        # ---- routes ---------------------------------------------------------

        def r_health(self, q):
            return {**bridge.health(), "version": __version__}

        def r_list(self, q):
            return bridge.chat_list(_str(q, "filter") or "inbox", _int(q, "limit", 30, 1, 100), _str(q, "account"))

        def r_list_wait(self, q):
            changed = bridge.wait_list(_int(q, "v", 0), _int(q, "timeout", 55, 0, MAX_WAIT))
            body = bridge.chat_list(_str(q, "filter") or "inbox", _int(q, "limit", 30, 1, 100), _str(q, "account"))
            body["changed"] = changed
            return body

        def r_view(self, q, sid):
            return bridge.chat_view(sid, before=_str(q, "before"), read=_flag(q, "read"))

        def r_wait(self, q, sid):
            changed, body = bridge.wait_view(sid, q.get("v", [""])[0], _int(q, "timeout", 55, 0, MAX_WAIT),
                                             read=_flag(q, "read"))
            body["changed"] = changed
            return body

        def r_send(self, q, sid):
            b = self._body()
            return bridge.send(sid, b.get("text"), reply_to=b.get("reply_to"),
                               client_msg_id=b.get("client_msg_id"))

        def r_react(self, q, sid):
            b = self._body()
            return bridge.react(sid, b.get("message"), b.get("key"), remove=b.get("remove") is True)

        def r_action(self, q, sid, action):
            return bridge.action(sid, action)

        def r_ring(self, q):
            return bridge.ring(_int(q, "after", 0, 0), _int(q, "timeout", 0, 0, 60))

        def r_ring_settings(self, q):
            return bridge.ring_settings()

        def r_set_ring_settings(self, q):
            return bridge.ring_settings(str(self._body().get("transcriber") or "") or None)

        def r_image(self, q, image_id):
            return bridge.images.get(image_id, _int(q, "w", 1000, 64, 4000))

        def r_file(self, q, file_id):
            return bridge.files.get(file_id)

        def _updater(self):
            if not bridge.updater:
                raise BridgeError(404, "updates aren't available here")
            return bridge.updater

        def r_update_info(self, q):
            return self._updater().info()

        def r_update(self, q):
            action = self._body().get("action")
            if action == "check":
                self._updater().check()
                return self._updater().info()
            if action == "update":
                if restart is None:
                    raise BridgeError(409, "this bridge can't restart itself")
                return self._updater().start(restart)
            raise BridgeError(400, "action is `check` or `update`")

        def r_plugin(self, q):
            return plugin_manifest()

        def r_plugin_file(self, q, name):
            return plugin_file(name), "application/octet-stream", "no-store"

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Devices drop off Wi-Fi mid-request; that's routine, not worth a traceback.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            log.info("%s: connection dropped (%s)", client_address[0], exc.__class__.__name__)
        else:
            super().handle_error(request, client_address)


def serve(bridge: Bridge, host: str, port: int, device_token: str, restart=None) -> ThreadingHTTPServer:
    """`restart()` runs the bridge again after a self-update (see update.Updater)."""
    return _Server((host, port), make_handler(bridge, device_token, restart))
