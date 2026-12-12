"""Beeper chats and messages → what the e-reader draws: short rows and plain HTML.

The HTML targets KOReader's HTML widget (MuPDF): simple tags, a few classes the
plugin's CSS knows (see beeper_threadview.lua), links as `bk:` URIs the plugin handles:

- bk:older            load earlier messages
- bk:msg:<id>         a message (tap for Reply to this)
- bk:img:<id>         an image (tap to view full screen); <img src="bkimg:<id>"> is
                      swapped by the device for its downloaded copy
- bk:file:<id>        a PDF (tap to read it on the device)
"""

from __future__ import annotations

import base64
import bisect
import contextvars
import hashlib
import html
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

from .names import clean as clean_name

NETWORK_SHORT = {
    "whatsapp": "WA", "signal": "Signal", "telegram": "TG", "instagram": "IG",
    "messenger": "FB", "facebook": "FB", "facebook messenger": "FB", "imessage": "iMsg",
    "discord": "Discord", "slack": "Slack", "linkedin": "LI", "twitter": "X", "x": "X",
    "google messages": "SMS", "googlechat": "GChat", "google chat": "GChat", "sms": "SMS",
    "matrix": "Matrix", "beeper": "Beeper", "bluesky": "Bsky",
}

TYPE_LABEL = {
    "IMAGE": "photo", "VIDEO": "video", "VOICE": "voice message", "AUDIO": "audio",
    "FILE": "file", "STICKER": "sticker", "LOCATION": "location",
}


def short_id(long_id: str) -> str:
    """Stable 8-character alias for an opaque Beeper ID."""
    digest = hashlib.sha1(long_id.encode()).digest()
    return base64.b32encode(digest).decode()[:8].lower()


def network_short(network: str | None) -> str:
    n = (network or "").strip()
    return NETWORK_SHORT.get(n.lower(), n[:8])


# Emoji, two ways, per request (RAW_EMOJI):
# - names (the default): KOReader's own fonts have no emoji, so 👍 goes out as
#   "(thumbs up)". Joiners, variation selectors and skin tones are dropped.
# - pictures: the device has Noto Emoji (a black-and-white emoji font, in the plugin).
#   Emoji stay as they are, and in HTML a run of them is wrapped in
#   <span class="emo">…</span>, which the device's stylesheet draws with that font.
#   Anything the font lacks still goes out as its name.
RAW_EMOJI: contextvars.ContextVar[bool] = contextvars.ContextVar("raw_emoji", default=False)

_EMOJI = re.compile("[\U0001F000-\U0001FAFF]")
_EMOJI_MODIFIERS = re.compile("[\u200d\ufe0e\ufe0f\u20e3\U0001F3FB-\U0001F3FF]")
_EMOJI_NAME_TRIM = re.compile(r" (sign|symbol|emoji)$")


def _load_font_ranges() -> list[tuple[int, int]]:
    ranges = []
    for line in (Path(__file__).with_name("emoji_codepoints.txt")).read_text().split():
        a, _, b = line.partition("-")
        ranges.append((int(a, 16), int(b or a, 16)))
    return ranges


_FONT_RANGES = _load_font_ranges()
_FONT_STARTS = [a for a, _ in _FONT_RANGES]


def in_emoji_font(cp: int) -> bool:
    i = bisect.bisect_right(_FONT_STARTS, cp) - 1
    return i >= 0 and _FONT_RANGES[i][0] <= cp <= _FONT_RANGES[i][1]


# Symbols below U+1F000 that are emoji by default (drawn as emoji without U+FE0F).
_BMP_EMOJI = set()
for _a, _b in ((0x231A, 0x231B), (0x23E9, 0x23EC), (0x23F0, 0x23F0), (0x23F3, 0x23F3),
               (0x25FD, 0x25FE), (0x2614, 0x2615), (0x2648, 0x2653), (0x267F, 0x267F),
               (0x2693, 0x2693), (0x26A1, 0x26A1), (0x26AA, 0x26AB), (0x26BD, 0x26BE),
               (0x26C4, 0x26C5), (0x26CE, 0x26CE), (0x26D4, 0x26D4), (0x26EA, 0x26EA),
               (0x26F2, 0x26F3), (0x26F5, 0x26F5), (0x26FA, 0x26FA), (0x26FD, 0x26FD),
               (0x2705, 0x2705), (0x270A, 0x270B), (0x2728, 0x2728), (0x274C, 0x274C),
               (0x274E, 0x274E), (0x2753, 0x2755), (0x2757, 0x2757), (0x2764, 0x2764),
               (0x2795, 0x2797), (0x27B0, 0x27B0), (0x27BF, 0x27BF), (0x2B1B, 0x2B1C),
               (0x2B50, 0x2B50), (0x2B55, 0x2B55)):
    _BMP_EMOJI.update(range(_a, _b + 1))
_JOINERS = {0x200D, 0xFE0E, 0xFE0F, 0x20E3} | set(range(0x1F3FB, 0x1F400)) | set(range(0xE0020, 0xE0080))


def _emoji_name(m: re.Match) -> str:
    ch = m.group(0)
    if 0x1F1E6 <= ord(ch) <= 0x1F1FF:  # half of a flag: the letter
        return chr(ord(ch) - 0x1F1E6 + ord("A"))
    name = unicodedata.name(ch, "").lower()
    return f"({_EMOJI_NAME_TRIM.sub('', name)})" if name else ""


def _missing_emoji_name(m: re.Match) -> str:
    return m.group(0) if in_emoji_font(ord(m.group(0))) else _emoji_name(m)


def plain_emoji(text: str) -> str:
    """Text for the device, emoji as pictures or names (see RAW_EMOJI)."""
    if not text or text.isascii():
        return text
    if RAW_EMOJI.get():
        return _EMOJI.sub(_missing_emoji_name, text)
    text = _EMOJI_MODIFIERS.sub("", text)
    return _EMOJI.sub(_emoji_name, text)


def _starts_emoji(text: str, i: int) -> bool:
    cp = ord(text[i])
    nxt = ord(text[i + 1]) if i + 1 < len(text) else 0
    if text[i] in "0123456789#*":  # keycap: 1️⃣
        return nxt == 0x20E3 or (nxt == 0xFE0F and text[i + 2:i + 3] == "\u20e3")
    if not in_emoji_font(cp) or cp < 0xA9:
        return False
    return cp >= 0x1F000 or cp in _BMP_EMOJI or nxt == 0xFE0F


def wrap_emoji(escaped: str) -> str:
    """Wrap each run of emoji in already-escaped HTML text in <span class="emo">."""
    out, i, n = [], 0, len(escaped)
    while i < n:
        if not _starts_emoji(escaped, i):
            out.append(escaped[i])
            i += 1
            continue
        j = i + 1
        while j < n and (ord(escaped[j]) in _JOINERS or _starts_emoji(escaped, j)
                         or (ord(escaped[j - 1]) == 0x200D and in_emoji_font(ord(escaped[j])))):
            j += 1
        out.append('<span class="emo">' + escaped[i:j] + "</span>")
        i = j
    return "".join(out)


def esc(s) -> str:
    text = html.escape(plain_emoji(str(s or "")), quote=False)
    return wrap_emoji(text) if RAW_EMOJI.get() and not text.isascii() else text


def text_html(text: str) -> str:
    """Plain message text as HTML: escaped, line breaks kept."""
    paras = [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    return "".join("<p>" + esc(p).replace("\n", "<br/>") + "</p>" for p in paras)


def one_line(text: str, limit: int = 90) -> str:
    t = " ".join(plain_emoji(text or "").split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def parse_time(s) -> datetime | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


# ---- message text ----------------------------------------------------------------

# Beeper gives some messages' text as HTML (Instagram story replies, links, formatting):
# "<blockquote>Replied to @Ray's story</blockquote><p><a href=…>…</a></p>".
_HTML_TAG = re.compile(r"</?(p|a|br|blockquote|b|i|u|s|strong|em|del|div|span|code|pre|ul|ol|li|h[1-6])\b[^>]*>",
                       re.I)
_BLOCK = {"p", "div", "blockquote", "li", "pre", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6"}


class _HtmlText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.href: str | None = None
        self.link_text: list[str] = []

    def _break(self):
        if self.out and not self.out[-1].endswith("\n"):
            self.out.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.out.append("\n")
        elif tag in _BLOCK:
            self._break()
            if tag == "blockquote":
                self.out.append("↪ ")
            elif tag == "li":
                self.out.append("• ")
        elif tag == "a":
            self.href = dict(attrs).get("href") or ""
            self.link_text = []

    def handle_endtag(self, tag):
        if tag in _BLOCK:
            self._break()
        elif tag == "a" and self.href is not None:
            text = "".join(self.link_text).strip()
            self.out.append(text or self.href)
            self.href = None

    def handle_data(self, data):
        (self.link_text if self.href is not None else self.out).append(data)


def message_text(m: dict) -> str:
    """A message's text as plain text (Beeper sends HTML for some)."""
    text = m.get("text") or ""
    if "<" in text and _HTML_TAG.search(text):
        parser = _HtmlText()
        parser.feed(text)
        parser.close()
        text = re.sub(r"\n{3,}", "\n\n", "".join(parser.out))
    return text.strip()


# ---- the chat list ---------------------------------------------------------------

def message_summary(m: dict | None) -> str:
    """One line for a message: its text, or what it is ("photo")."""
    if not isinstance(m, dict):
        return ""
    if m.get("isDeleted"):
        return "deleted message"
    text = message_text(m)
    if str(m.get("type") or "").upper() == "REACTION":
        # A reaction can be a chat's latest event; Beeper often leaves out which emoji.
        return f"reacted {text}" if text else "reacted to a message"
    kind = None
    atts = m.get("attachments") or []
    if atts and isinstance(atts[0], dict):
        # The attachment says more than the type: a Discord GIF is a VIDEO with isGif.
        a = atts[0]
        kind = ("sticker" if a.get("isSticker") else "GIF" if a.get("isGif")
                else "voice message" if a.get("isVoiceNote")
                else {"img": "photo", "video": "video", "audio": "audio"}.get(a.get("type")))
    kind = kind or TYPE_LABEL.get(str(m.get("type") or "").upper()) or ("file" if atts else None)
    if kind and len(atts) > 1:
        kind = f"{len(atts)} {'photos' if kind == 'photo' else kind + 's'}"
    if kind and text:
        return f"[{kind}] {text}"
    return text or (f"[{kind}]" if kind else "")


def chat_preview(chat: dict) -> str:
    m = chat.get("preview")
    summary = message_summary(m)
    if not isinstance(m, dict):
        return summary
    if not summary:
        # Beeper's list sometimes gives a preview with nothing in it (stickers, some media).
        summary = "[media]" if not m.get("isDeleted") else "deleted message"
    if m.get("isSender"):
        return "You: " + summary
    if chat.get("type") == "group" and m.get("senderName"):
        return f"{m['senderName'].split()[0]}: {summary}"
    return summary


def chat_row(chat: dict, sid: str) -> dict:
    unread = int(chat.get("unreadCount") or 0)
    return {
        "id": sid,
        "title": plain_emoji(clean_name(chat.get("title") or "")) or "Untitled chat",
        "network": chat.get("network") or "",
        "net": network_short(chat.get("network")),
        "account": chat.get("accountID") or "",
        "group": chat.get("type") == "group",
        "unread": unread,
        "marked_unread": bool(chat.get("isMarkedUnread")),
        "mentions": int(chat.get("unreadMentionsCount") or 0),
        "updated": chat.get("_activity") or chat.get("lastActivity"),
        "preview": one_line(chat_preview(chat)),
        "pinned": bool(chat.get("isPinned")),
        "muted": bool(chat.get("isMuted")),
        "archived": bool(chat.get("isArchived")),
    }


def list_fingerprint(rows: list[dict]) -> str:
    keys = [(r["id"], r["unread"], r["marked_unread"], r["updated"], r["preview"], r["pinned"],
             r["archived"], r["title"]) for r in rows]
    return hashlib.sha1(repr(keys).encode()).hexdigest()


# ---- one chat --------------------------------------------------------------------

def _local(dt: datetime) -> datetime:
    return dt.astimezone()


def day_label(dt: datetime, now: datetime | None = None) -> str:
    now = _local(now or datetime.now(timezone.utc))
    d = _local(dt).date()
    if d == now.date():
        return "Today"
    if d == now.date() - timedelta(days=1):
        return "Yesterday"
    if (now.date() - d).days < 7:
        return _local(dt).strftime("%A")
    if d.year == now.year:
        return _local(dt).strftime("%a %-d %b")
    return _local(dt).strftime("%-d %b %Y")


def clock(dt: datetime) -> str:
    return _local(dt).strftime("%-H:%M")


def sort_messages(items: list[dict]) -> list[dict]:
    def key(m):
        dt = parse_time(m.get("timestamp"))
        return (dt.timestamp() if dt else 0.0, str(m.get("sortKey") or ""))
    return sorted((m for m in items if isinstance(m, dict)), key=key)


# Membership notices ("ingy joined the chat", "ingy was invited to the chat"). Beeper's
# bridges add people to their copy of a chat when they first appear (in a Discord channel,
# when they first speak), so these say nothing about the real chat. Real messages always
# have a `type`; these don't.
_MEMBERSHIP = re.compile(
    r"^.{1,200}? (?:joined|left|rejoined) the (?:chat|room|group)"
    r"|^.{1,200}? was (?:invited to|removed from|kicked from|banned from|unbanned from) the (?:chat|room|group)"
    r"|^.{1,200}? (?:changed|set|removed) their (?:display name|name|profile picture|avatar)",
    re.S)


def is_membership_notice(m: dict | None) -> bool:
    if not isinstance(m, dict) or m.get("type") or m.get("attachments"):
        return False
    return bool(_MEMBERSHIP.match(message_text(m)))


def visible(m: dict) -> bool:
    if m.get("isHidden") or is_membership_notice(m):
        return False
    return str(m.get("type") or "").upper() != "REACTION"


def reaction_key(r) -> str:
    if not isinstance(r, dict):
        return ""
    key = r.get("reactionKey") or r.get("key") or ""
    return key if isinstance(key, str) else ""


def same_reaction(a: str, b: str) -> bool:
    """❤️ and ❤ are the same reaction (networks differ on the variation selector)."""
    return a.replace("\ufe0f", "") == b.replace("\ufe0f", "")


def reaction_groups(m: dict) -> list[tuple[str, list[str]]]:
    """[(key, [participant ids])], in the order each key first appears."""
    groups: dict[str, list[str]] = {}
    for r in m.get("reactions") or []:
        key = reaction_key(r)
        if key:
            match = next((k for k in groups if same_reaction(k, key)), key)
            groups.setdefault(match, []).append(str(r.get("participantID") or ""))
    return list(groups.items())


def _reactions(m: dict, mid: str) -> str:
    """The reactions as one line ("❤ 2  👍"), a link to the message: tapping it shows who."""
    groups = reaction_groups(m)
    if not groups:
        return ""
    parts = [k if len(who) == 1 else f"{k} {len(who)}" for k, who in groups]
    return f'<div class="react"><a href="bk:msg:{mid}">' + esc("  ".join(parts)) + "</a></div>"


def _duration(seconds) -> str:
    try:
        s = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ""
    return f" {s // 60}:{s % 60:02d}"


def attachment_html(att: dict, image_ref, file_ref=None) -> str:
    """`image_ref(att, alt)` registers an image and returns its HTML, or None;
    `file_ref(att)` does the same for a document the device can open (a PDF)."""
    kind = att.get("type")
    name = att.get("fileName") or ""
    if att.get("isVoiceNote") or kind == "audio":
        label = "voice message" if att.get("isVoiceNote") else (name or "audio")
        out = f'<p class="att">[{esc(label)}{_duration(att.get("duration"))}]</p>'
        tr = att.get("transcription")
        text = tr.get("transcription") if isinstance(tr, dict) else None
        if text:
            out += f'<p class="att"><i>“{esc(text)}”</i></p>'
        return out
    if kind == "img":
        alt = "sticker" if att.get("isSticker") else "GIF" if att.get("isGif") else "photo"
        ref = image_ref(att, alt)
        return ref or f'<p class="att">[{esc(alt)}]</p>'
    if kind == "video":
        ref = image_ref({**att, "_poster": True}, "video") if att.get("posterImg") else None
        label = f'<p class="att">[video{_duration(att.get("duration"))}]</p>'
        return (ref or "") + label
    ref = file_ref(att) if file_ref else None
    if ref:
        return ref
    size = att.get("fileSize")
    size_text = f", {int(size) // 1024} KB" if isinstance(size, (int, float)) and size else ""
    return f'<p class="att">[file: {esc(name or "attachment")}{size_text}]</p>'


def send_status_label(m: dict) -> str | None:
    """"sending…" or "not sent" for your own message, else None (sent is the normal case).
    Beeper gives sendStatus as {"status": "SUCCESS", "timestamp": …} (or, older, a string)."""
    raw = m.get("sendStatus")
    status = raw.get("status") if isinstance(raw, dict) else raw
    status = str(status or "").lower()
    if not status or status in ("sent", "delivered", "read", "success", "seen"):
        return None
    if any(w in status for w in ("fail", "error", "reject", "unsupported")):
        return "not sent"
    if any(w in status for w in ("pend", "send", "queue", "retri")):
        return "sending…"
    return None


def message_html(m: dict, mid: str, *, image_ref, quote: dict | None, show_sender: bool,
                 file_ref=None) -> str:
    you = bool(m.get("isSender"))
    dt = parse_time(m.get("timestamp"))
    head = []
    if show_sender:
        head.append("You" if you else (m.get("senderName") or "Someone"))
    if dt:
        head.append(clock(dt))
    if m.get("editedTimestamp"):
        head.append("edited")
    status = send_status_label(m) if you else None
    if status:
        head.append(status)
    label = f'<div class="sender"><a href="bk:msg:{mid}">{esc(" · ".join(head))}</a></div>'
    body = []
    if quote:
        who = "You" if quote.get("isSender") else (quote.get("senderName") or "")
        body.append(f'<div class="quote">{esc(who + ": " if who else "")}'
                    f'{esc(one_line(message_summary(quote), 120))}</div>')
    if m.get("isDeleted"):
        body.append("<p><i>deleted message</i></p>")
    else:
        for att in m.get("attachments") or []:
            if isinstance(att, dict):
                body.append(attachment_html(att, image_ref, file_ref))
        text = message_text(m)
        if text:
            if str(m.get("type") or "").upper() == "NOTICE":
                body.append(f"<p><i>{esc(text)}</i></p>")
            else:
                body.append(text_html(text))
        elif not m.get("attachments"):
            kind = TYPE_LABEL.get(str(m.get("type") or "").upper())
            body.append(f"<p><i>[{esc(kind or 'message')}]</i></p>")
    cls = "msg me" if you else "msg"
    return f'<div class="{cls}">{label}{"".join(body)}{_reactions(m, mid)}</div>'


def chat_html(messages: list[dict], ids, *, image_ref, older: bool,
              pending: list[str] = (), now: datetime | None = None, file_ref=None) -> str:
    """The chat as HTML, oldest first. `ids(message)` gives a message's short id."""
    by_id = {m.get("id"): m for m in messages}
    out = []
    if older:
        out.append('<div class="more"><a href="bk:older">Earlier messages</a></div>')
    last_day = None
    last_sender = None
    last_time = None
    for m in messages:
        if not visible(m):
            continue
        dt = parse_time(m.get("timestamp"))
        day = day_label(dt, now) if dt else None
        if day and day != last_day:
            out.append(f'<div class="day">{esc(day)}</div>')
            last_day = day
            last_sender = None
        sender = "you" if m.get("isSender") else m.get("senderID") or m.get("senderName")
        # Every message shows its time; the sender's name only when it changes or after a pause.
        gap = bool(dt and last_time and (dt - last_time).total_seconds() > 600)
        show_sender = sender != last_sender or gap
        quote = by_id.get(m.get("linkedMessageID")) if m.get("linkedMessageID") else None
        out.append(message_html(m, ids(m), image_ref=image_ref, quote=quote, show_sender=show_sender,
                                file_ref=file_ref))
        last_sender, last_time = sender, dt
    for text in pending:
        out.append(f'<div class="msg me pending"><div class="sender">You · sending…</div>'
                   f"{text_html(text)}</div>")
    if not out:
        out.append('<p class="note">No messages yet.</p>')
    return "".join(out)
