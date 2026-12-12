"""Client for Beeper Desktop's local API (https://developers.beeper.com/desktop-api).

Beeper Desktop serves it on http://127.0.0.1:23373 while the app runs, once
Settings → Integrations → Desktop API is on. Requests carry a token from
Settings → Integrations → Approved connections.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode

log = logging.getLogger("beeperbridge.beeper")

MAX_ASSET_BYTES = 30 * 1024 * 1024


class BeeperError(Exception):
    """`kind`: "down" (Beeper Desktop isn't answering), "auth" (token rejected),
    "missing" (no such chat or message), or "api" (anything else)."""

    def __init__(self, kind: str, message: str, status: int | None = None):
        self.kind = kind
        self.status = status
        super().__init__(message)


def _path_id(value: str) -> str:
    return quote(value, safe="")


class BeeperClient:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _open(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        url = self.base_url + path
        if params:
            pairs = []
            for k, v in params.items():
                if v is None:
                    continue
                for item in (v if isinstance(v, (list, tuple)) else [v]):
                    pairs.append((k, str(item).lower() if isinstance(item, bool) else str(item)))
            if pairs:
                url += "?" + urlencode(pairs)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("authorization", f"Bearer {self.token}")
        req.add_header("accept", "application/json")
        if data is not None:
            req.add_header("content-type", "application/json")
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                payload = json.loads(e.read(8192) or b"{}")
                detail = payload.get("message") or payload.get("error") or ""
                if isinstance(detail, dict):
                    detail = detail.get("message", "")
            except (ValueError, OSError):
                pass
            if e.code in (401, 403):
                raise BeeperError("auth", "Beeper rejected BEEPER_TOKEN; make a new one in Beeper "
                                  "Desktop (Settings → Integrations → Approved connections)", e.code) from None
            if e.code == 404:
                raise BeeperError("missing", detail or "not found in Beeper", e.code) from None
            raise BeeperError("api", f"Beeper said HTTP {e.code}{': ' + str(detail) if detail else ''}",
                              e.code) from None
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise BeeperError("down", f"Beeper Desktop isn't answering at {self.base_url} ({reason}). "
                              "Is it running, with the Desktop API on?") from None

    def _json(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        with self._open(method, path, params, body) as resp:
            raw = resp.read()
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            raise BeeperError("api", "Beeper sent something that isn't JSON") from None

    # ---- reads -----------------------------------------------------------

    def info(self) -> dict:
        return self._json("GET", "/v1/info")

    def list_accounts(self) -> list:
        """The chat accounts connected in Beeper: [{accountID, network, user: {...}}]."""
        body = self._json("GET", "/v1/accounts")
        return body if isinstance(body, list) else (body or {}).get("items") or []

    def list_chats(self, limit: int = 50, cursor: str | None = None, direction: str | None = None) -> dict:
        """{items, hasMore, oldestCursor, newestCursor}, most recent activity first."""
        return self._json("GET", "/v1/chats", {"limit": limit, "cursor": cursor, "direction": direction})

    def get_chat(self, chat_id: str) -> dict:
        return self._json("GET", f"/v1/chats/{_path_id(chat_id)}")

    def list_messages(self, chat_id: str, cursor: str | None = None, direction: str | None = None) -> dict:
        """{items, hasMore, oldestCursor, newestCursor}."""
        return self._json("GET", f"/v1/chats/{_path_id(chat_id)}/messages",
                          {"cursor": cursor, "direction": direction})

    def get_message(self, chat_id: str, message_id: str) -> dict:
        return self._json("GET", f"/v1/chats/{_path_id(chat_id)}/messages/{_path_id(message_id)}")

    def room_state(self, chat_id: str) -> list:
        """The chat's Matrix room state; its m.room.member events hold members' names."""
        return self._json("GET", f"/_matrix/client/v3/rooms/{_path_id(chat_id)}/state")

    def profile(self, user_id: str) -> dict:
        """A Matrix user's profile ({displayname, avatar_url, …})."""
        return self._json("GET", f"/_matrix/client/v3/profile/{_path_id(user_id)}")

    def serve_asset(self, url: str) -> tuple[bytes, str]:
        """An attachment's bytes (mxc://, localmxc:// or file:// URL) and content type."""
        with self._open("GET", "/v1/assets/serve", {"url": url}) as resp:
            ctype = resp.headers.get("content-type", "application/octet-stream")
            data = resp.read(MAX_ASSET_BYTES + 1)
        if len(data) > MAX_ASSET_BYTES:
            raise BeeperError("api", "attachment too large")
        return data, ctype

    # ---- writes ----------------------------------------------------------

    def send_message(self, chat_id: str, text: str, reply_to: str | None = None) -> dict:
        """{chatID, pendingMessageID}. The message is sent once the network confirms it."""
        body = {"text": text}
        if reply_to:
            body["replyToMessageID"] = reply_to
        return self._json("POST", f"/v1/chats/{_path_id(chat_id)}/messages", body=body)

    def mark_read(self, chat_id: str) -> dict:
        return self._json("POST", f"/v1/chats/{_path_id(chat_id)}/read", body={})

    def mark_unread(self, chat_id: str) -> dict:
        return self._json("POST", f"/v1/chats/{_path_id(chat_id)}/unread", body={})

    def archive(self, chat_id: str, archived: bool = True) -> dict:
        return self._json("POST", f"/v1/chats/{_path_id(chat_id)}/archive", body={"archived": archived})

    def add_reaction(self, chat_id: str, message_id: str, key: str) -> dict:
        """React to a message with `key` (an emoji, usually). Beeper queues it for the network."""
        return self._json("POST", f"/v1/chats/{_path_id(chat_id)}/messages/{_path_id(message_id)}/reactions",
                          body={"reactionKey": key})

    def remove_reaction(self, chat_id: str, message_id: str, key: str) -> dict:
        return self._json("DELETE", f"/v1/chats/{_path_id(chat_id)}/messages/{_path_id(message_id)}"
                          f"/reactions/{_path_id(key)}")
