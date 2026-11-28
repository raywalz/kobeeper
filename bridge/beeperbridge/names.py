"""People's names, where Beeper leaves only an ID.

For some networks (Discord channels, for one) Beeper's messages carry the sender's
Matrix ID as `senderName` ("@discordgo_9863…:beeper.local"), and the chat's
participant list holds only you. The names are in the room's state (each member's
display name there is their name in that server) and in their profile. Both are
asked for once and kept for a while.
"""

from __future__ import annotations

import logging
import threading
import time
import unicodedata

log = logging.getLogger("beeperbridge.names")

TTL = 600.0  # seconds a room's member list is kept
PROFILE_TTL = 3600.0


def looks_like_id(name, sender_id=None) -> bool:
    return not name or name == sender_id or (isinstance(name, str) and name.startswith("@") and ":" in name)


def clean(name: str) -> str:
    """Fancy-letter names ("𝖐𝖊𝖓𝖉𝖆𝖑𝖎𝖓𝖆", "𝓐𝓶𝔂") as plain letters, which e-reader fonts have."""
    if any(0x1D400 <= ord(c) <= 0x1D7FF or 0xFF01 <= ord(c) <= 0xFF5E for c in name):
        name = unicodedata.normalize("NFKC", name)
    return " ".join(name.split())


class Names:
    def __init__(self, client):
        self.client = client
        self.lock = threading.Lock()
        self.rooms: dict[str, tuple[float, dict[str, str]]] = {}
        self.profiles: dict[str, tuple[float, str | None]] = {}

    def _room(self, chat_id: str, fetch_if_missing: bool = True) -> dict[str, str]:
        now = time.monotonic()
        with self.lock:
            hit = self.rooms.get(chat_id)
        if hit and (now - hit[0] < TTL or not fetch_if_missing):
            return hit[1]
        if not fetch_if_missing:
            return {}
        members: dict[str, str] = {}
        fetch = getattr(self.client, "room_state", None)
        if fetch:
            try:
                for ev in fetch(chat_id) or []:
                    if isinstance(ev, dict) and ev.get("type") == "m.room.member":
                        name = (ev.get("content") or {}).get("displayname")
                        if ev.get("state_key") and isinstance(name, str) and name.strip():
                            members[ev["state_key"]] = name
            except Exception as e:
                log.info("no member list for %s: %s", chat_id, e)
        with self.lock:
            self.rooms[chat_id] = (now, members)
        return members

    def _profile(self, user_id: str) -> str | None:
        now = time.monotonic()
        with self.lock:
            hit = self.profiles.get(user_id)
        if hit and now - hit[0] < PROFILE_TTL:
            return hit[1]
        name = None
        fetch = getattr(self.client, "profile", None)
        if fetch:
            try:
                got = (fetch(user_id) or {}).get("displayname")
                name = got if isinstance(got, str) and got.strip() else None
            except Exception as e:
                log.info("no profile for %s: %s", user_id, e)
        with self.lock:
            self.profiles[user_id] = (now, name)
        return name

    def name(self, chat_id: str, user_id: str, use_room: bool = True) -> str:
        # The list doesn't fetch every chat's members, but uses them once a chat was opened.
        found = self._room(chat_id, fetch_if_missing=use_room).get(user_id) or self._profile(user_id)
        return clean(found) if found else "Someone"

    def fix_messages(self, chat_id: str, messages: list[dict]) -> None:
        """Give every message (and what it quotes) a readable senderName, in place."""
        for m in messages:
            if m.get("isSender"):
                continue
            sid = m.get("senderID")
            if looks_like_id(m.get("senderName"), sid) and sid:
                m["senderName"] = self.name(chat_id, sid)
            elif m.get("senderName"):
                m["senderName"] = clean(m["senderName"])

    def fix_preview(self, chat: dict) -> None:
        """The chat list's last message, named as in the chat itself (members are cached)."""
        m = chat.get("preview")
        if not isinstance(m, dict) or m.get("isSender"):
            return
        sid = m.get("senderID")
        if looks_like_id(m.get("senderName"), sid) and sid:
            m["senderName"] = self.name(chat["id"], sid)
        elif m.get("senderName"):
            m["senderName"] = clean(m["senderName"])
