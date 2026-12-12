"""What the device sees: Beeper's chats as short rows, a chat as HTML, and actions.

A background thread checks Beeper's chat list every `poll` seconds. The list has a
version `list_v` that goes up when anything a row shows changes, so the device's
quick "changed since v?" checks cost nothing when nothing happened. A chat view's
version is a fingerprint of its HTML, checked against Beeper on demand.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import render
from .beeper import BeeperError
from .files import Files
from .images import Images, asset_url
from .names import Names, clean, looks_like_id

log = logging.getLogger("beeperbridge.core")

LIST_FETCH = 100  # chats fetched per check; the device shows the first ones
MAX_TEXT = 4000
SENT_KEEP = 600  # seconds a client_msg_id is remembered, so a retried send isn't sent twice
PENDING_KEEP = 120  # seconds a sent message shows as "sending…" until Beeper lists it
FILTERS = ("inbox", "unread", "archived", "all")
ACCOUNTS_EVERY = 600  # seconds between fetches of Beeper's accounts (for their names)
REACT_KEEP = 120  # seconds your reaction shows before Beeper lists it (or its removal)
MAX_REACTION = 64
# The reactions offered first (most networks have these; WhatsApp's own set).
QUICK_REACTIONS = ("👍", "❤️", "😂", "😮", "😢", "🙏")
ME = "\0me"  # stands for you in a reaction Beeper doesn't list yet


def _match_key(text: str) -> str:
    """Text reduced to its letters and digits, for matching a sent message to Beeper's copy.
    Beeper turns markdown into HTML ("- a" comes back as "• a", "*b*" as "b")."""
    return re.sub(r"[\W_]+", "", text).lower()


class BridgeError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def _from_beeper(e: BeeperError) -> BridgeError:
    if e.kind == "missing":
        return BridgeError(404, str(e))
    if e.kind == "down":
        return BridgeError(503, str(e))
    return BridgeError(502, str(e))


class Ids:
    """Short ids ↔ Beeper's long ones. Chat ids are kept on disk, so a device's ids
    survive a bridge restart; message ids only for as long as the bridge runs."""

    def __init__(self, path: Path | None):
        self.path = path
        self.lock = threading.Lock()
        self.chats: dict[str, str] = {}
        self.messages: dict[str, tuple[str, str]] = {}  # short -> (chat id, message id)
        if path and path.exists():
            try:
                self.chats = dict(json.loads(path.read_text()).get("chats", {}))
            except (ValueError, OSError) as e:
                log.warning("couldn't read %s: %s", path, e)
        self._dirty = False

    def chat(self, long_id: str) -> str:
        sid = render.short_id("c:" + long_id)
        with self.lock:
            if self.chats.get(sid) != long_id:
                self.chats[sid] = long_id
                self._dirty = True
        return sid

    def message(self, chat_id: str, message_id: str) -> str:
        sid = render.short_id("m:" + chat_id + "\0" + message_id)
        with self.lock:
            self.messages[sid] = (chat_id, message_id)
        return sid

    def chat_id(self, sid: str) -> str | None:
        with self.lock:
            return self.chats.get(sid)

    def message_id(self, sid: str) -> tuple[str, str] | None:
        with self.lock:
            return self.messages.get(sid)

    def save(self) -> None:
        with self.lock:
            if not self._dirty or not self.path:
                return
            data = json.dumps({"chats": self.chats})
            self._dirty = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".part")
        tmp.write_text(data)
        tmp.replace(self.path)


class Bridge:
    def __init__(self, client, *, poll: float = 10.0, state_dir: Path | None = None,
                 images: Images | None = None, updater=None):
        self.client = client
        self.poll = poll
        self.updater = updater  # update.Updater: release checks and self-updates
        self.ring_url = ""  # the Index ring service's address (Config.ring_url); "" when off
        self.ids = Ids(state_dir / "ids.json" if state_dir else None)
        self.images = images or Images(client, state_dir / "images" if state_dir else None)
        self.files = Files(client)
        self.names = Names(client)
        self._full_previews: dict[tuple[str, str], dict] = {}  # (chat id, message id) -> message
        self.cond = threading.Condition()
        self.list_v = 0
        self._rows_fp = None  # what the list's rows show
        self._seen = None  # (rows fingerprint, problem) when list_v last went up
        self._chats: list[dict] = []  # Beeper's chat objects, most recent first
        self._chats_at = 0.0
        self._accounts: dict[str, dict] = {}  # accountID -> Beeper's account object
        self._accounts_at = None  # monotonic time of the last fetch
        self.problem: str | None = None  # why Beeper can't be reached, for the device's notice
        self._send_lock = threading.Lock()
        self._sent: dict[str, tuple[float, dict]] = {}
        self._pending: dict[str, list[tuple[float, str]]] = {}  # chat id -> [(when, text)]
        # (chat id, message id) -> [(when, key, added)]: reactions sent, until Beeper lists them
        self._reacting: dict[tuple[str, str], list[tuple[float, str, bool]]] = {}
        self._react_lock = threading.Lock()  # not _send_lock: send() draws the chat holding it
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="beeper-poll")
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self.ids.save()

    def _run(self) -> None:
        while not self._stop.is_set():
            if self.updater and self.updater.due():
                self.updater.last_check = time.monotonic()  # one check at a time
                threading.Thread(target=self.updater.check, name="release-check", daemon=True).start()
            try:
                self.refresh_chats()
            except BeeperError:
                pass  # logged, and shown to the device as a notice
            except Exception:
                log.exception("checking Beeper's chats failed")
            self._stop.wait(self.poll)

    def check(self) -> str:
        """A line for the log at startup: is Beeper there, and does it take the token?"""
        try:
            info = self.client.info()
        except BeeperError as e:
            return f"not reachable yet: {e}"
        try:
            self.client.list_chats(limit=1)
        except BeeperError as e:
            return f"reachable, but: {e}"
        app = info.get("app") if isinstance(info, dict) else None
        version = app.get("version") if isinstance(app, dict) else info.get("version") if isinstance(info, dict) else None
        return f"connected (Beeper Desktop {version or 'version unknown'})"

    # ---- the chat list -----------------------------------------------------------

    def refresh_chats(self) -> list[dict]:
        try:
            body = self.client.list_chats(limit=LIST_FETCH)
        except BeeperError as e:
            if self.problem != str(e):
                log.warning("%s", e)
            self.problem = str(e)
            self._note_change(self._rows_fp)  # the notice is part of what the list shows
            raise
        chats = [c for c in body.get("items") or [] if isinstance(c, dict) and c.get("id")]
        for c in chats:
            self._fill_preview(c)
            if c.get("type") == "group":
                self.names.fix_preview(c)
        if self.problem:
            log.info("Beeper is answering again")
        self.problem = None
        rows = [render.chat_row(c, self.ids.chat(c["id"])) for c in chats]
        self.ids.save()
        with self.cond:
            self._chats = chats
            self._chats_at = time.monotonic()
        self._note_change(render.list_fingerprint(rows))
        return chats

    def _fill_preview(self, chat: dict) -> None:
        """Beeper's list sometimes gives the last message as only who and when (photos, GIFs
        and other media on some networks): fetch the whole message once, by id."""
        p = chat.get("preview")
        if not isinstance(p, dict) or not p.get("id") or p.get("isDeleted"):
            return
        if not (p.get("text") or p.get("attachments") or p.get("type")):
            self._fill_bare_preview(chat, p)
        if render.is_membership_notice(chat.get("preview")):
            self._skip_notices(chat, chat["preview"])

    def _skip_notices(self, chat: dict, notice: dict) -> None:
        """A membership notice ("ingy joined the chat") as the latest event: show the last
        real message instead, and order the chat by it, so the notice doesn't bump it."""
        key = ("real", chat["id"], notice["id"])
        real = self._full_previews.get(key)
        if real is None:
            real = {}
            try:
                page = self.client.list_messages(chat["id"])
                shown = [m for m in render.sort_messages(page.get("items") or []) if render.visible(m)]
                real = shown[-1] if shown else {}
            except BeeperError as e:
                log.info("couldn't look past a membership notice: %s", e)
            self._full_previews[key] = real
        chat["preview"] = dict(real) if real else None
        if real.get("timestamp"):
            chat["_activity"] = real["timestamp"]

    def _fill_bare_preview(self, chat: dict, p: dict) -> None:
        key = (chat["id"], p["id"])
        full = self._full_previews.get(key)
        if full is None:
            fetch = getattr(self.client, "get_message", None)
            if not fetch:
                return
            try:
                full = fetch(chat["id"], p["id"]) or {}
            except BeeperError as e:
                log.info("couldn't fetch a preview message: %s", e)
                full = {}
            if len(self._full_previews) > 2000:
                self._full_previews.clear()
            self._full_previews[key] = full
        if full:
            chat["preview"] = {**full, **{k: v for k, v in p.items() if v is not None}}

    def _note_change(self, fingerprint) -> None:
        key = (fingerprint, self.problem)
        with self.cond:
            self._rows_fp = fingerprint
            if key != self._seen:
                self._seen = key
                self.list_v += 1
                self.cond.notify_all()

    def _current_chats(self) -> list[dict]:
        with self.cond:
            fresh = time.monotonic() - self._chats_at < self.poll * 1.5 and self._chats
            chats = list(self._chats)
        if fresh:
            return chats
        try:
            return self.refresh_chats()
        except BeeperError:
            return chats  # the last good list, with a notice

    def _account_objects(self, chats: list[dict]) -> dict[str, dict]:
        """Beeper's accounts, fetched again every ACCOUNTS_EVERY seconds or when a chat names
        one not seen yet. If Beeper won't say, the last answer (or none) does."""
        unknown = any(c.get("accountID") and c["accountID"] not in self._accounts for c in chats)
        due = self._accounts_at is None or time.monotonic() - self._accounts_at > ACCOUNTS_EVERY
        if due or (unknown and time.monotonic() - self._accounts_at > 30):
            self._accounts_at = time.monotonic()
            try:
                self._accounts = {a["accountID"]: a for a in self.client.list_accounts()
                                  if isinstance(a, dict) and a.get("accountID")}
            except (BeeperError, AttributeError, KeyError, TypeError) as e:
                log.info("couldn't list Beeper's accounts: %s", e)
        return self._accounts

    def accounts(self, rows: list[dict]) -> list[dict]:
        """The accounts that have chats, for choosing one: [{id, label}]. The label is the
        network's name, with the account's handle when there's more than one on a network
        ("Discord @sam1", "Discord @sam2")."""
        nets: dict[str, str] = {}
        for r in rows:
            if r["account"]:
                nets.setdefault(r["account"], r["network"] or r["account"])
        per_net: dict[str, int] = {}
        for net in nets.values():
            per_net[net] = per_net.get(net, 0) + 1
        out = []
        for acc, net in nets.items():
            label = net
            if per_net[net] > 1:
                user = (self._accounts.get(acc) or {}).get("user") or {}
                handle = str(user.get("username") or "").strip()
                if ":" in handle:  # a Matrix id, not a name people know
                    handle = ""
                if handle and not handle.startswith("@"):
                    handle = "@" + handle
                handle = handle or str(user.get("displayText") or user.get("fullName") or "").strip()
                label = f"{net} {handle or acc}"
            out.append({"id": acc, "label": label})
        out.sort(key=lambda a: a["label"].casefold())
        return out

    def chat_list(self, filter: str = "inbox", limit: int = 30, account: str | None = None) -> dict:
        """`account` (an id from the body's `accounts`) keeps only that account's chats;
        the other filters still apply."""
        if filter not in FILTERS:
            raise BridgeError(400, f"filter is one of {', '.join(FILTERS)}")
        chats = self._current_chats()
        self._account_objects(chats)
        rows = [render.chat_row(c, self.ids.chat(c["id"])) for c in chats]
        accounts = self.accounts(rows)
        if account:
            rows = [r for r in rows if r["account"] == account]
        if filter == "inbox":
            rows = [r for r in rows if not r["archived"]]
        elif filter == "unread":
            rows = [r for r in rows if not r["archived"] and (r["unread"] or r["marked_unread"])]
        elif filter == "archived":
            rows = [r for r in rows if r["archived"]]
        # Pinned chats first, as in Beeper's inbox; otherwise most recent first (by the last
        # real message: membership notices don't count, see _skip_notices).
        rows.sort(key=lambda r: r["updated"] or "", reverse=True)
        rows.sort(key=lambda r: not r["pinned"])
        body = {"v": self.list_v, "filter": filter, "chats": rows[:limit], "more": len(rows) > limit,
                "unread": sum(1 for r in rows if (r["unread"] or r["marked_unread"]) and not r["archived"]),
                "accounts": accounts, "ring": bool(self.ring_url)}
        if account:
            body["account"] = account
        if self.problem:
            body["notice"] = self.problem
        if self.updater:
            body["update"] = self.updater.info()
        return body

    def wait_list(self, v: int, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self.cond:
            while self.list_v == v:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.cond.wait(left)
            return True

    # ---- one chat ----------------------------------------------------------------

    def _chat_id(self, sid: str) -> str:
        long_id = self.ids.chat_id(sid)
        if long_id is None:
            # A restart lost nothing on disk, but a chat seen only by another bridge might
            # come up: look through the current list once.
            for c in self._current_chats():
                if self.ids.chat(c["id"]) == sid:
                    return c["id"]
            raise BridgeError(404, "no such chat (go back to the chat list)")
        return long_id

    def _chat(self, chat_id: str) -> dict:
        with self.cond:
            for c in self._chats:
                if c["id"] == chat_id:
                    return c
        try:
            return self.client.get_chat(chat_id)
        except BeeperError as e:
            raise _from_beeper(e) from None

    def chat_view(self, sid: str, before: str | None = None, read: bool = False) -> dict:
        chat_id = self._chat_id(sid)
        unread_before = int(self._chat(chat_id).get("unreadCount") or 0) if not before else 0
        if read and not before:
            self._mark_read_quietly(chat_id)
        chat = self._chat(chat_id)
        try:
            page = self.client.list_messages(chat_id, cursor=before, direction="before" if before else None)
        except BeeperError as e:
            raise _from_beeper(e) from None
        messages = render.sort_messages(page.get("items") or [])
        self.names.fix_messages(chat_id, messages)
        me = self._self_ids(chat, messages)
        self._show_reacting(chat_id, messages, me)
        people = self._people(chat, messages)
        pending = [] if before else self._pending_texts(chat_id, messages)
        image_ids: list[str] = []

        def image_ref(att, alt):
            ref = self.images.ref(att, alt)
            if ref:
                image_ids.append(ref.split('src="bkimg:', 1)[1].split('"', 1)[0])
            return ref

        file_ids: list[str] = []

        def file_ref(att):
            ref = self.files.ref(att)
            if ref:
                file_ids.append(ref.split('href="bk:file:', 1)[1].split('"', 1)[0])
            return ref

        def ids(m):
            return self.ids.message(chat_id, str(m.get("id")))

        older = page.get("oldestCursor") if page.get("hasMore") else None
        html = render.chat_html(messages, ids, image_ref=image_ref, older=bool(older), pending=pending,
                                file_ref=file_ref)
        title = render.plain_emoji(render.clean_name(chat.get("title") or "")) or "Chat"
        row = render.chat_row(chat, sid)
        caps = chat.get("capabilities") if isinstance(chat.get("capabilities"), dict) else {}
        body = {
            "id": sid,
            "title": title,
            "network": row["network"],
            "net": row["net"],
            "group": row["group"],
            "archived": row["archived"],
            "unread": 0 if read else row["unread"],
            "html": html,
            "images": list(dict.fromkeys(image_ids)),
            "files": list(dict.fromkeys(file_ids)),
            "older": older,
            "can_send": not chat.get("isReadOnly") and caps.get("canSendMessages", True) is not False,
            "messages": [self._message_row(chat_id, m, me, people) for m in messages if render.visible(m)],
            "react_choices": [{"key": k, "label": render.plain_emoji(k)} for k in QUICK_REACTIONS],
        }
        # Where to start reading: the first of the unread messages from others.
        theirs = [r for r in body["messages"] if not r["you"]]
        body["first_unread"] = theirs[-unread_before]["id"] if 0 < unread_before <= len(theirs) else None
        body["v"] = hashlib.sha1((title + "\0" + html).encode()).hexdigest()[:12]
        return body

    def _message_row(self, chat_id: str, m: dict, me: set[str] = frozenset(), people: dict | None = None) -> dict:
        """What the device needs to offer "Reply to this" and reactions: who, a line of what,
        and who reacted with what."""
        images = [a for a in m.get("attachments") or [] if isinstance(a, dict) and a.get("type") == "img"]
        row = {
            "id": self.ids.message(chat_id, str(m.get("id"))),
            "sender": "You" if m.get("isSender") else render.plain_emoji(m.get("senderName") or ""),
            "you": bool(m.get("isSender")),
            "text": render.one_line(render.message_summary(m), 120),
            "image": render.short_id(u) if images and (u := asset_url(images[0])) else None,
        }
        reactions = []
        for key, who in render.reaction_groups(m):
            yours = any(pid in me for pid in who)
            names = [self._person(chat_id, pid, people or {}) for pid in who if pid not in me]
            reactions.append({"key": key, "label": render.plain_emoji(key), "you": yours,
                              "who": (["You"] if yours else []) + [render.plain_emoji(n) for n in names]})
        if reactions:
            row["reactions"] = reactions
        return row

    # ---- people, for reactions -------------------------------------------------------

    def _self_ids(self, chat: dict, messages: list[dict]) -> set[str]:
        """Your user ids in this chat: Beeper marks you in the participants, in your messages,
        and in your account."""
        me = {ME}
        for p in (chat.get("participants") or {}).get("items") or []:
            if isinstance(p, dict) and p.get("isSelf") and p.get("id"):
                me.add(p["id"])
        for m in messages:
            if m.get("isSender") and m.get("senderID"):
                me.add(m["senderID"])
        user = (self._accounts.get(chat.get("accountID")) or {}).get("user") or {}
        if isinstance(user, dict) and user.get("id"):
            me.add(user["id"])
        return me

    def _people(self, chat: dict, messages: list[dict]) -> dict[str, str]:
        """Names Beeper already gave: the chat's participants, and the messages' senders."""
        people: dict[str, str] = {}
        for p in (chat.get("participants") or {}).get("items") or []:
            if isinstance(p, dict) and p.get("id"):
                name = p.get("fullName") or p.get("username")
                if isinstance(name, str) and not looks_like_id(name, p["id"]):
                    people[p["id"]] = clean(name)
        for m in messages:
            sid, name = m.get("senderID"), m.get("senderName")
            if sid and isinstance(name, str) and not m.get("isSender") and not looks_like_id(name, sid):
                people.setdefault(sid, name)
        return people

    def _person(self, chat_id: str, user_id: str, people: dict[str, str]) -> str:
        if not user_id:
            return "Someone"
        return people.get(user_id) or self.names.name(chat_id, user_id)

    # ---- reactions -------------------------------------------------------------------

    def _show_reacting(self, chat_id: str, messages: list[dict], me: set[str]) -> None:
        """Reactions you sent that Beeper doesn't list yet (or still lists, for a removal),
        shown as done, in place. An entry goes once Beeper agrees, or after REACT_KEEP."""
        now = time.monotonic()
        with self._react_lock:
            for m in messages:
                key_ = (chat_id, str(m.get("id")))
                entries = self._reacting.get(key_)
                if not entries:
                    continue
                reactions = [r for r in m.get("reactions") or [] if isinstance(r, dict)]
                keep = []
                for when, key, added in entries:
                    mine = any(str(r.get("participantID")) in me and render.same_reaction(render.reaction_key(r), key)
                               for r in reactions)
                    if mine == added or now - when >= REACT_KEEP:
                        continue  # Beeper has it (or it's been too long)
                    keep.append((when, key, added))
                    if added:
                        reactions.append({"participantID": ME, "reactionKey": key})
                    else:
                        reactions = [r for r in reactions if not (
                            str(r.get("participantID")) in me and render.same_reaction(render.reaction_key(r), key))]
                m["reactions"] = reactions  # a new list: Beeper's message isn't changed
                if keep:
                    self._reacting[key_] = keep
                else:
                    self._reacting.pop(key_, None)

    def react(self, sid: str, message, key, remove: bool = False) -> dict:
        """Add your reaction `key` to `message` (an id from the chat's `messages`), or with
        `remove`, take it back. Returns the chat as it is after."""
        if not isinstance(key, str) or not key.strip():
            raise BridgeError(400, "send `key`, the emoji to react with")
        key = key.strip()
        if len(key) > MAX_REACTION:
            raise BridgeError(400, f"a reaction is at most {MAX_REACTION} characters")
        chat_id = self._chat_id(sid)
        found = self.ids.message_id(str(message or ""))
        if not found or found[0] != chat_id:
            raise BridgeError(409, "that message isn't in this chat any more; reopen the chat")
        message_id = found[1]
        try:
            if remove:
                self.client.remove_reaction(chat_id, message_id, key)
            else:
                self.client.add_reaction(chat_id, message_id, key)
        except BeeperError as e:
            raise _from_beeper(e) from None
        with self._react_lock:
            entries = [e for e in self._reacting.get((chat_id, message_id), [])
                       if not render.same_reaction(e[1], key)]
            entries.append((time.monotonic(), key, not remove))
            self._reacting[(chat_id, message_id)] = entries
        log.info("%s a reaction in %s", "removed" if remove else "added", sid)
        return self.chat_view(sid)

    def wait_view(self, sid: str, v: str, timeout: float, read: bool = False) -> tuple[bool, dict]:
        """`read`: a chat open on the device; what arrives in it is read, so say so to Beeper."""
        deadline = time.monotonic() + timeout
        while True:
            body = self.chat_view(sid)
            if body["v"] != v:
                if read:
                    self._mark_read_quietly(self._chat_id(sid))
                    body["unread"] = 0
                return True, body
            left = deadline - time.monotonic()
            if left <= 0:
                return False, body
            self._stop.wait(min(self.poll, left))

    # ---- actions -------------------------------------------------------------------

    def send(self, sid: str, text, reply_to=None, client_msg_id=None) -> dict:
        if not isinstance(text, str) or not text.strip():
            raise BridgeError(400, "send `text`")
        text = text.strip()
        if len(text) > MAX_TEXT:
            raise BridgeError(400, f"messages are at most {MAX_TEXT} characters")
        chat_id = self._chat_id(sid)
        reply_long = None
        if reply_to:
            found = self.ids.message_id(str(reply_to))
            if not found or found[0] != chat_id:
                raise BridgeError(409, "that message isn't in this chat any more; reopen the chat")
            reply_long = found[1]
        with self._send_lock:
            now = time.monotonic()
            self._sent = {k: e for k, e in self._sent.items() if now - e[0] < SENT_KEEP}
            key = str(client_msg_id) if client_msg_id else None
            if key and key in self._sent:
                log.info("duplicate send %s dropped", key)
                return self.chat_view(sid)
            try:
                result = self.client.send_message(chat_id, text, reply_to=reply_long)
            except BeeperError as e:
                raise _from_beeper(e) from None
            if key:
                self._sent[key] = (now, result)
            self._pending.setdefault(chat_id, []).append((now, text))
        log.info("sent a message to %s", sid)
        return self.chat_view(sid)

    def _pending_texts(self, chat_id: str, messages: list[dict]) -> list[str]:
        """Sent messages Beeper doesn't list yet (it adds them once the network confirms)."""
        entries = self._pending.get(chat_id)
        if not entries:
            return []
        now = time.monotonic()
        mine = [_match_key(render.message_text(m)) for m in messages[-20:] if m.get("isSender")]
        keep = []
        for when, text in entries:
            key = _match_key(text)
            if key in mine:
                mine.remove(key)
            elif now - when < PENDING_KEEP:
                keep.append((when, text))
        if keep:
            self._pending[chat_id] = keep
        else:
            self._pending.pop(chat_id, None)
        return [t for _w, t in keep]

    def _mark_read_quietly(self, chat_id: str) -> None:
        try:
            self.client.mark_read(chat_id)
        except BeeperError as e:
            log.warning("couldn't mark a chat read: %s", e)
            return
        self._after_action(chat_id, unreadCount=0, isMarkedUnread=False)

    def action(self, sid: str, action: str) -> dict:
        chat_id = self._chat_id(sid)
        try:
            if action == "read":
                self.client.mark_read(chat_id)
                self._after_action(chat_id, unreadCount=0, isMarkedUnread=False)
            elif action == "unread":
                self.client.mark_unread(chat_id)
                self._after_action(chat_id, isMarkedUnread=True)
            elif action == "archive":
                self.client.archive(chat_id, True)
                self._after_action(chat_id, isArchived=True)
            elif action == "unarchive":
                self.client.archive(chat_id, False)
                self._after_action(chat_id, isArchived=False)
            else:
                raise BridgeError(400, "action is read, unread, archive or unarchive")
        except BeeperError as e:
            raise _from_beeper(e) from None
        return {"ok": True, "v": self.list_v}

    def _after_action(self, chat_id: str, **fields) -> None:
        """Show an action in the list right away, before Beeper's own list catches up."""
        with self.cond:
            for c in self._chats:
                if c["id"] == chat_id:
                    c.update(fields)
            rows = [render.chat_row(c, self.ids.chat(c["id"])) for c in self._chats]
        self._note_change(render.list_fingerprint(rows))

    def ring(self, after: int, timeout: float) -> dict:
        """Dictation from a Pebble Index 01 ring, from the Index ring service: the notes
        after `after` that T3 KOde hasn't taken. Asking claims them for KO Beeper."""
        if not self.ring_url:
            raise BridgeError(404, "no Index ring is set up on this bridge")
        url = f"{self.ring_url}/v1/ring?" + urllib.parse.urlencode(
            {"app": "beeper", "after": after, "timeout": timeout})
        try:
            with urllib.request.urlopen(url, timeout=timeout + 10) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise BridgeError(503, f"the Index ring service isn't answering: {e}") from None

    def ring_settings(self, transcriber: str | None = None) -> dict:
        """The Index ring service's settings, shared by every app that uses the ring:
        {"transcriber": "openai"|"phone", "openai": bool, "phone_text_seen": bool|None}.
        With `transcriber`, changes whose words are used first."""
        if not self.ring_url:
            raise BridgeError(404, "no Index ring is set up on this bridge")
        data = json.dumps({"transcriber": transcriber}).encode() if transcriber else None
        req = urllib.request.Request(f"{self.ring_url}/v1/settings", data=data,
                                     method="POST" if data else "GET",
                                     headers={"content-type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            try:
                message = json.loads(e.read()).get("error") or str(e)
            except ValueError:
                message = str(e)
            raise BridgeError(400 if e.code == 400 else 503, message) from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise BridgeError(503, f"the Index ring service isn't answering: {e}") from None

    def health(self) -> dict:
        return {"ok": True, "list_v": self.list_v, "beeper": "ok" if not self.problem else "down",
                **({"notice": self.problem} if self.problem else {})}
