"""A stand-in for Beeper Desktop with made-up chats, for `python3 -m beeperbridge --demo`.

It answers the same calls as BeeperClient. What you send shows up (a moment later,
as on a real network), and the other side of a one-on-one chat answers a few seconds
after that, so the device's background checks have something to find.
"""

from __future__ import annotations

import struct
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone

from .beeper import BeeperError

ME = "@me:beeper.local"


def _png(width: int, height: int, seed: int) -> bytes:
    """A small stdlib-only PNG (soft stripes and a circle), standing in for a photo."""
    rows = bytearray()
    cx, cy, r = width * 0.62, height * 0.42, min(width, height) * 0.22
    for y in range(height):
        rows.append(0)
        for x in range(width):
            inside = (x - cx) ** 2 + (y - cy) ** 2 < r * r
            v = 40 if inside else 150 + int(70 * ((x + y * seed) % 97) / 97)
            rows += bytes((v, min(255, v + 20), max(0, v - 30)))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) \
        + chunk(b"IEND", b"")


def _pdf(pages: list[list[str]]) -> bytes:
    """A small stdlib-only PDF: each page a few lines of Helvetica, standing in for a document."""
    n = len(pages)
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(n))
            + b"] /Count %d >>" % n,
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, lines in enumerate(pages):
        text = b"BT /F1 14 Tf 72 740 Td 20 TL " + b" ".join(
            b"(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("latin-1")
            + b") Tj T*" for line in lines) + b" ET"
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (5 + 2 * i))
        objs.append(b"<< /Length %d >>\nstream\n" % len(text) + text + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % num + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def _ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class DemoBeeper:
    def __init__(self, reply_delay: float = 6.0):
        self.lock = threading.Lock()
        self.reply_delay = reply_delay
        self.counter = 0
        self.assets = {"mxc://demo/beach": _png(480, 320, 3), "mxc://demo/dog": _png(320, 400, 7),
                       "mxc://demo/notes": _pdf([
                           ["Release notes", "", "- Faster sync", "- Fewer refreshes on e-ink"],
                           ["Known issues", "", "- None yet. Tell Priya if you find one."]])}
        now = datetime.now(timezone.utc)
        self.chats: dict[str, dict] = {}
        self.messages: dict[str, list[dict]] = {}

        def chat(cid, title, network, kind="single", **kw):
            self.chats[cid] = {"id": cid, "accountID": network.lower(), "title": title, "network": network,
                               "type": kind, "unreadCount": 0, "isArchived": False, "isPinned": False,
                               "isMuted": False, "participants": {"items": [], "hasMore": False, "total": 2},
                               "capabilities": {}, **kw}
            self.messages[cid] = []

        def msg(cid, minutes_ago, sender, text="", **kw):
            self.counter += 1
            you = sender is None
            m = {"id": f"$m{self.counter}", "chatID": cid, "accountID": self.chats[cid]["accountID"],
                 "senderID": ME if you else "@" + sender.lower().replace(" ", "") + ":demo",
                 "senderName": None if you else sender, "isSender": you,
                 "timestamp": _ts(now - timedelta(minutes=minutes_ago)), "sortKey": f"{self.counter:08d}",
                 "type": kw.pop("type", "TEXT"), "text": text or None, **kw}
            self.messages[cid].append(m)
            return m["id"]

        family = [{"id": ME, "fullName": "You", "isSelf": True}] + [
            {"id": f"@{n.lower()}:demo", "fullName": n} for n in ("Mum", "Dad", "Jo")]
        chat("!fam:wa", "Family", "WhatsApp", "group", unreadCount=3, isPinned=True,
             participants={"items": family, "hasMore": False, "total": 4})
        msg("!fam:wa", 60 * 26, "Mum", "Are we still on for Sunday lunch?")
        msg("!fam:wa", 60 * 25, None, "Yes! I'll bring dessert.",
            reactions=[{"id": "@mum:demo", "reactionKey": "😍", "participantID": "@mum:demo"},
                       {"id": "@dad:demo", "reactionKey": "😍", "participantID": "@dad:demo"},
                       {"id": "@jo:demo", "reactionKey": "👍", "participantID": "@jo:demo"}])
        first = msg("!fam:wa", 50, "Dad", "Photos from the beach yesterday", type="IMAGE",
                    attachments=[{"type": "img", "id": "mxc://demo/beach", "mimeType": "image/png",
                                  "size": {"width": 480, "height": 320}, "fileName": "beach.png"}],
                    reactions=[{"reactionKey": "❤", "participantID": ME}])
        msg("!fam:wa", 44, "Mum", "Lovely! Who took that one? 😍🏖️", linkedMessageID=first)
        msg("!fam:wa", 12, "Jo", type="VOICE",
            attachments=[{"type": "audio", "id": "mxc://demo/voice", "isVoiceNote": True, "duration": 14,
                          "transcription": {"transcription": "Running late, save me a seat"}}])

        chat("!sam:signal", "Sam Rivera", "Signal", unreadCount=1)
        for i, (who, text) in enumerate([
                ("Sam Rivera", "Have you started The Dispossessed yet?"), (None, "Tonight, I promise."),
                ("Sam Rivera", "The two planets thing is so good."), (None, "Ok I'm hooked."),
                ("Sam Rivera", "Told you! 😄📚"), (None, "Shevek is great."),
                ("Sam Rivera", "Wait till the wall chapter."), (None, "No spoilers!")]):
            msg("!sam:signal", 60 * 24 * 3 - i * 40, who, text)
        msg("!sam:signal", 60 * 3, None, "Did you finish the book?")
        msg("!sam:signal", 60 * 2, "Sam Rivera", "Almost. The last hundred pages are wild.")
        msg("!sam:signal", 20, "Sam Rivera", "Coffee tomorrow at 10?\nSame place as last time.")

        chat("!dog:ig", "Alex Chen", "Instagram")
        msg("!dog:ig", 60 * 30, "Alex Chen", type="IMAGE",
            attachments=[{"type": "img", "id": "mxc://demo/dog", "mimeType": "image/png",
                          "size": {"width": 320, "height": 400}}])
        msg("!dog:ig", 60 * 29, None, "He's so big now!")

        chat("!work:slack", "#launch 🚀", "Slack", "group", unreadCount=12, isMuted=True)
        for i, (who, text) in enumerate([("Priya", "Staging is green."), ("Marco", "Shipping at 3."),
                                         ("Priya", "Release notes are in the doc."),
                                         ("Marco", "Done. Thanks all! 🎉🙌🏽")]):
            msg("!work:slack", 200 - i * 30, who, text)
        msg("!work:slack", 90, "Priya", type="FILE",
            attachments=[{"type": "unknown", "id": "mxc://demo/notes", "fileName": "release-notes.pdf",
                          "mimeType": "application/pdf", "fileSize": 182000}])

        chat("!self:imsg", "Note to self", "iMessage")
        msg("!self:imsg", 60 * 24 * 9, None, "Buy batteries for the smoke alarm")

        chat("!old:tg", "Book club", "Telegram", "group", isArchived=True)
        msg("!old:tg", 60 * 24 * 40, "Kim", "Next month: The Left Hand of Darkness")

        for cid, ms in self.messages.items():
            self.chats[cid]["preview"] = ms[-1]
            self.chats[cid]["lastActivity"] = ms[-1]["timestamp"]

    # ---- BeeperClient's calls -------------------------------------------------

    def info(self):
        return {"app": {"name": "Beeper Desktop (demo)", "version": "demo"}}

    def _get(self, chat_id):
        if chat_id not in self.chats:
            raise BeeperError("missing", "no such chat")
        return self.chats[chat_id]

    def list_accounts(self):
        with self.lock:
            nets = {c["accountID"]: c["network"] for c in self.chats.values()}
        return [{"accountID": a, "network": n, "user": {"displayText": "Demo"}} for a, n in nets.items()]

    def list_chats(self, limit=50, cursor=None, direction=None):
        with self.lock:
            chats = sorted(self.chats.values(), key=lambda c: c.get("lastActivity") or "", reverse=True)
            return {"items": [dict(c) for c in chats[:limit]], "hasMore": len(chats) > limit}

    def get_chat(self, chat_id):
        with self.lock:
            return dict(self._get(chat_id))

    def list_messages(self, chat_id, cursor=None, direction=None):
        """Pages of 6, newest first (Beeper's order isn't promised; the bridge sorts)."""
        with self.lock:
            self._get(chat_id)
            ms = self.messages[chat_id]
            end = int(cursor) if cursor else len(ms)
            start = max(0, end - 6)
            return {"items": [dict(m) for m in reversed(ms[start:end])], "hasMore": start > 0,
                    "oldestCursor": str(start), "newestCursor": str(end)}

    def serve_asset(self, url):
        if url not in self.assets:
            raise BeeperError("missing", "no such asset")
        data = self.assets[url]
        return data, "application/pdf" if data.startswith(b"%PDF") else "image/png"

    def _add(self, chat_id, sender, text, **kw):
        self.counter += 1
        you = sender is None
        m = {"id": f"$m{self.counter}", "chatID": chat_id, "senderID": ME if you else "@other:demo",
             "senderName": None if you else sender, "isSender": you, "type": "TEXT", "text": text,
             "timestamp": _ts(datetime.now(timezone.utc)), "sortKey": f"{self.counter:08d}", **kw}
        self.messages[chat_id].append(m)
        chat = self.chats[chat_id]
        chat["preview"], chat["lastActivity"] = m, m["timestamp"]
        if not you:
            chat["unreadCount"] = int(chat.get("unreadCount") or 0) + 1
        return m

    def send_message(self, chat_id, text, reply_to=None):
        with self.lock:
            chat = self._get(chat_id)
            self.counter += 1
            pending = f"p{self.counter}"

        def deliver():
            time.sleep(1.5)  # the network confirming it
            with self.lock:
                self._add(chat_id, None, text, **({"linkedMessageID": reply_to} if reply_to else {}))
            if chat["type"] == "single" and chat["title"] != "Note to self" and self.reply_delay:
                time.sleep(self.reply_delay)
                with self.lock:
                    self._add(chat_id, chat["title"], "Sounds good 👍")
        threading.Thread(target=deliver, daemon=True).start()
        return {"chatID": chat_id, "pendingMessageID": pending}

    def _message(self, chat_id, message_id):
        for m in self.messages[chat_id]:
            if m["id"] == message_id:
                return m
        raise BeeperError("missing", "no such message")

    def add_reaction(self, chat_id, message_id, key):
        with self.lock:
            self._get(chat_id)
            m = self._message(chat_id, message_id)
            # One reaction each, as on WhatsApp and Signal: a new one replaces yours.
            m["reactions"] = [r for r in m.get("reactions") or [] if r["participantID"] != ME] + [
                {"id": ME, "reactionKey": key, "participantID": ME, "emoji": True}]
        return {"chatID": chat_id, "messageID": message_id, "reactionKey": key, "success": True}

    def remove_reaction(self, chat_id, message_id, key):
        with self.lock:
            self._get(chat_id)
            m = self._message(chat_id, message_id)
            m["reactions"] = [r for r in m.get("reactions") or []
                              if not (r["participantID"] == ME and r["reactionKey"] == key)]
        return {"success": True}

    def mark_read(self, chat_id):
        with self.lock:
            c = self._get(chat_id)
            c["unreadCount"], c["isMarkedUnread"] = 0, False
            return dict(c)

    def mark_unread(self, chat_id):
        with self.lock:
            c = self._get(chat_id)
            c["isMarkedUnread"] = True
            return dict(c)

    def archive(self, chat_id, archived=True):
        with self.lock:
            self._get(chat_id)["isArchived"] = archived
            return {}
