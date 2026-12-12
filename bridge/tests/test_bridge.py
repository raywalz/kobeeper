"""Bridge tests against an in-memory Beeper. Run: python3 -m unittest discover -s tests (from bridge/)."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from beeperbridge import render
from beeperbridge.beeper import BeeperError
from beeperbridge.core import Bridge, BridgeError
from beeperbridge.demo import DemoBeeper, _png
from beeperbridge.files import FileError, Files, size_text
from beeperbridge.images import Images, asset_url
from beeperbridge.install import InstallError, install, write_settings
from beeperbridge.server import serve


class FakeBeeper(DemoBeeper):
    """The demo's chats, with sends recorded and delivered at once, and failures on demand."""

    def __init__(self):
        super().__init__(reply_delay=0)
        self.sent = []
        self.down = False
        self.serve_calls = 0

    def _check(self):
        if self.down:
            raise BeeperError("down", "Beeper Desktop isn't answering")

    def list_chats(self, limit=50, cursor=None, direction=None):
        self._check()
        return super().list_chats(limit, cursor, direction)

    def send_message(self, chat_id, text, reply_to=None):
        self._check()
        self.sent.append((chat_id, text, reply_to))
        with self.lock:
            self._get(chat_id)
        return {"chatID": chat_id, "pendingMessageID": f"p{len(self.sent)}"}

    def serve_asset(self, url):
        self.serve_calls += 1
        return super().serve_asset(url)


def by_title(body, title):
    return next(c for c in body["chats"] if c["title"] == title)


class ListTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBeeper()
        self.bridge = Bridge(self.fake, poll=60)

    def test_inbox_hides_archived_and_puts_pinned_first(self):
        body = self.bridge.chat_list("inbox")
        titles = [c["title"] for c in body["chats"]]
        self.assertEqual(titles[0], "Family")  # pinned
        self.assertNotIn("Book club", titles)
        self.assertEqual(by_title(body, "Family")["net"], "WA")
        self.assertEqual(body["unread"], 3)  # Family, Sam, #launch

    def test_filters(self):
        unread = [c["title"] for c in self.bridge.chat_list("unread")["chats"]]
        self.assertEqual(sorted(unread), ["#launch (rocket)", "Family", "Sam Rivera"])
        archived = [c["title"] for c in self.bridge.chat_list("archived")["chats"]]
        self.assertEqual(archived, ["Book club"])
        with self.assertRaises(BridgeError):
            self.bridge.chat_list("bogus")

    def test_account_filter(self):
        body = self.bridge.chat_list("all")
        labels = {a["label"]: a["id"] for a in body["accounts"]}
        self.assertIn("WhatsApp", labels)
        self.assertNotIn("account", body)
        signal = self.bridge.chat_list("all", account=labels["Signal"])
        self.assertEqual([c["title"] for c in signal["chats"]], ["Sam Rivera"])
        self.assertEqual(signal["account"], labels["Signal"])
        self.assertEqual(signal["accounts"], body["accounts"])  # still every account, to switch
        self.assertEqual(signal["unread"], 1)
        self.assertEqual(self.bridge.chat_list("all", account="nope")["chats"], [])

    def test_two_accounts_on_one_network_are_told_apart(self):
        with self.fake.lock:
            self.fake.chats["!dm:dc2"] = {**self.fake.chats["!sam:signal"], "id": "!dm:dc2",
                                          "accountID": "discord-b", "network": "Discord", "title": "Pat"}
            self.fake.chats["!dm:dc1"] = {**self.fake.chats["!sam:signal"], "id": "!dm:dc1",
                                          "accountID": "discord-a", "network": "Discord", "title": "Lee"}
        self.fake.list_accounts = lambda: [
            {"accountID": "discord-a", "network": "Discord", "user": {"username": "sam1"}},
            {"accountID": "discord-b", "network": "Discord", "user": {"displayText": "@sam2"}},
            {"accountID": "matrix", "network": "Beeper", "user": {"username": "ray:beeper.com"}},
        ]
        self.bridge.refresh_chats()
        body = self.bridge.chat_list("all")
        labels = {a["label"]: a["id"] for a in body["accounts"]}
        self.assertEqual(labels["Discord @sam1"], "discord-a")
        self.assertEqual(labels["Discord @sam2"], "discord-b")
        self.assertIn("Signal", labels)  # one account: just the network
        only = self.bridge.chat_list("all", account="discord-b")
        self.assertEqual([c["title"] for c in only["chats"]], ["Pat"])

    def test_group_preview_names_sender_and_media_is_labelled(self):
        body = self.bridge.chat_list("all")
        self.assertEqual(by_title(body, "Family")["preview"], "Jo: [voice message]")
        self.assertEqual(by_title(body, "Alex Chen")["preview"], "You: He's so big now!")

    def test_version_only_moves_on_visible_change(self):
        self.bridge.refresh_chats()
        v = self.bridge.list_v
        self.bridge.refresh_chats()
        self.assertEqual(self.bridge.list_v, v)
        self.assertFalse(self.bridge.wait_list(v, 0))
        with self.fake.lock:
            self.fake._add("!self:imsg", "Someone", "new")
        self.bridge.refresh_chats()
        self.assertGreater(self.bridge.list_v, v)
        self.assertTrue(self.bridge.wait_list(v, 0))

    def test_beeper_down_shows_a_notice_once(self):
        self.bridge.refresh_chats()
        self.fake.down = True
        with self.assertRaises(BeeperError):
            self.bridge.refresh_chats()
        v = self.bridge.list_v
        with self.assertRaises(BeeperError):
            self.bridge.refresh_chats()
        self.assertEqual(self.bridge.list_v, v)  # failing again isn't a change
        self.bridge._chats_at = 0  # stale: chat_list tries Beeper, keeps the last list
        body = self.bridge.chat_list()
        self.assertIn("isn't answering", body["notice"])
        self.assertTrue(body["chats"])
        self.fake.down = False
        self.bridge.refresh_chats()
        self.assertNotIn("notice", self.bridge.chat_list())

    def test_ids_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            b1 = Bridge(self.fake, poll=60, state_dir=Path(d))
            sid = by_title(b1.chat_list(), "Sam Rivera")["id"]
            b1.close()
            b2 = Bridge(self.fake, poll=60, state_dir=Path(d))
            self.assertEqual(b2.ids.chat_id(sid), "!sam:signal")


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBeeper()
        self.bridge = Bridge(self.fake, poll=60)
        self.list = self.bridge.chat_list("all")

    def sid(self, title):
        return by_title(self.list, title)["id"]

    def test_family_view(self):
        view = self.bridge.chat_view(self.sid("Family"))
        html = view["html"]
        self.assertTrue(view["group"])
        self.assertIn('<div class="quote">Dad: [photo] Photos from the beach yesterday</div>', html)
        self.assertIn("Running late, save me a seat", html)
        dad = next(m for m in view["messages"] if m["sender"] == "Dad")
        self.assertIn(f'<div class="react"><a href="bk:msg:{dad["id"]}">❤</a></div>', html)
        self.assertEqual(len(view["images"]), 1)
        self.assertIn(f'src="bkimg:{view["images"][0]}"', html)
        self.assertEqual(dad["image"], view["images"][0])
        self.assertIn(f'bk:msg:{dad["id"]}', html)
        # Oldest first.
        self.assertLess(html.index("Sunday lunch"), html.index("Running late"))

    def test_mine_are_marked_and_html_is_escaped(self):
        with self.fake.lock:
            self.fake._add("!sam:signal", "Sam Rivera", "<script>x</script> & co")
        html = self.bridge.chat_view(self.sid("Sam Rivera"))["html"]
        self.assertIn("&lt;script&gt;x&lt;/script&gt; &amp; co", html)
        self.assertIn('<div class="msg me">', html)
        self.assertIn("Coffee tomorrow at 10?<br/>Same place", html)

    def test_files_and_paging(self):
        view = self.bridge.chat_view(self.sid("#launch (rocket)"))
        # A PDF is a link the device opens; other files stay a line of text.
        self.assertEqual(len(view["files"]), 1)
        self.assertIn(f'<a href="bk:file:{view["files"][0]}">release-notes.pdf<br/>', view["html"])
        self.assertIn("PDF, 177 KB · tap to open", view["html"])
        data, ctype = self.bridge.files.get(view["files"][0])
        self.assertEqual(ctype, "application/pdf")
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertFalse(view["older"])  # 5 messages, one page
        with self.fake.lock:
            for i in range(8):
                self.fake._add("!work:slack", "Priya", f"msg {i}")
        view = self.bridge.chat_view(self.sid("#launch (rocket)"))
        self.assertTrue(view["older"])
        self.assertIn('href="bk:older"', view["html"])
        earlier = self.bridge.chat_view(self.sid("#launch (rocket)"), before=view["older"])
        # 13 messages in pages of 6: the second page is the 6 before the newest 6.
        self.assertIn("Shipping at 3.", earlier["html"])
        self.assertNotIn("Staging is green", earlier["html"])
        self.assertNotIn("msg 7", earlier["html"])
        self.assertTrue(earlier["older"])

    def test_open_marks_read(self):
        sid = self.sid("Sam Rivera")
        view = self.bridge.chat_view(sid, read=True)
        coffee = next(m for m in view["messages"] if m["text"].startswith("Coffee"))
        self.assertEqual(view["first_unread"], coffee["id"])  # Sam had 1 unread
        self.assertIsNone(self.bridge.chat_view(sid)["first_unread"])
        self.assertEqual(self.fake.chats["!sam:signal"]["unreadCount"], 0)
        self.assertEqual(by_title(self.bridge.chat_list("all"), "Sam Rivera")["unread"], 0)

    def test_wait_view(self):
        sid = self.sid("Sam Rivera")
        view = self.bridge.chat_view(sid)
        changed, same = self.bridge.wait_view(sid, view["v"], 0)
        self.assertFalse(changed)
        with self.fake.lock:
            self.fake._add("!sam:signal", "Sam Rivera", "?")
        changed, body = self.bridge.wait_view(sid, view["v"], 0)
        self.assertTrue(changed)
        self.assertNotEqual(body["v"], view["v"])

    def test_wait_with_read_marks_new_messages_read(self):
        sid = self.sid("Sam Rivera")
        view = self.bridge.chat_view(sid, read=True)
        with self.fake.lock:
            self.fake._add("!sam:signal", "Sam Rivera", "still there?")
        self.assertEqual(self.fake.chats["!sam:signal"]["unreadCount"], 1)
        changed, body = self.bridge.wait_view(sid, view["v"], 0, read=True)
        self.assertTrue(changed)
        self.assertEqual(self.fake.chats["!sam:signal"]["unreadCount"], 0)

    def test_unknown_chat(self):
        with self.assertRaises(BridgeError) as e:
            self.bridge.chat_view("zzzzzzzz")
        self.assertEqual(e.exception.status, 404)


class ReactionTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBeeper()
        self.bridge = Bridge(self.fake, poll=60)
        self.sid = by_title(self.bridge.chat_list("all"), "Family")["id"]

    def row(self, view, text):
        return next(m for m in view["messages"] if m["text"].startswith(text))

    def test_who_reacted(self):
        view = self.bridge.chat_view(self.sid)
        dessert = self.row(view, "Yes! I'll bring dessert")
        self.assertEqual(dessert["reactions"], [
            {"key": "😍", "label": "(smiling face with heart-shaped eyes)", "you": False, "who": ["Mum", "Dad"]},
            {"key": "👍", "label": "(thumbs up)", "you": False, "who": ["Jo"]}])
        self.assertIn("(smiling face with heart-shaped eyes) 2  (thumbs up)", view["html"])
        photo = self.row(view, "[photo]")
        self.assertEqual(photo["reactions"], [{"key": "❤", "label": "❤", "you": True, "who": ["You"]}])
        self.assertNotIn("reactions", self.row(view, "Are we still on"))
        self.assertEqual([c["key"] for c in view["react_choices"]][:2], ["👍", "❤️"])

    def test_emoji_pictures(self):
        token = render.RAW_EMOJI.set(True)
        try:
            view = self.bridge.chat_view(self.sid)
        finally:
            render.RAW_EMOJI.reset(token)
        self.assertEqual(self.row(view, "Yes! I'll bring dessert")["reactions"][1]["label"], "👍")

    def test_react_and_take_back(self):
        view = self.bridge.chat_view(self.sid)
        mum = self.row(view, "Are we still on")
        after = self.bridge.react(self.sid, mum["id"], "👍")
        self.assertEqual(self.row(after, "Are we still on")["reactions"],
                         [{"key": "👍", "label": "(thumbs up)", "you": True, "who": ["You"]}])
        after = self.bridge.react(self.sid, mum["id"], "👍", remove=True)
        self.assertNotIn("reactions", self.row(after, "Are we still on"))
        with self.assertRaises(BridgeError) as e:
            self.bridge.react(self.sid, mum["id"], " ")
        self.assertEqual(e.exception.status, 400)
        with self.assertRaises(BridgeError) as e:
            self.bridge.react(self.sid, "zzzzzzzz", "👍")
        self.assertEqual(e.exception.status, 409)

    def test_shows_your_reaction_until_beeper_lists_it(self):
        view = self.bridge.chat_view(self.sid)
        mum = self.row(view, "Are we still on")
        self.fake.add_reaction = lambda *a: {"success": True}  # queued; not listed yet
        self.fake.remove_reaction = lambda *a: {"success": True}
        after = self.bridge.react(self.sid, mum["id"], "🙏")
        self.assertEqual(self.row(after, "Are we still on")["reactions"][0]["who"], ["You"])
        # Beeper lists it (with the variation selector its network uses): one, not two.
        with self.fake.lock:
            self.fake.messages["!fam:wa"][0]["reactions"] = [
                {"id": "x", "reactionKey": "🙏\ufe0f", "participantID": "@me:beeper.local"}]
        again = self.bridge.chat_view(self.sid)
        self.assertEqual(len(self.row(again, "Are we still on")["reactions"]), 1)
        self.assertEqual(self.bridge._reacting, {})
        # Taking back the photo's ❤ hides it while Beeper still lists it.
        photo = self.row(again, "[photo]")
        after = self.bridge.react(self.sid, photo["id"], "❤", remove=True)
        self.assertNotIn("reactions", self.row(after, "[photo]"))
        self.assertNotIn('<div class="react"><a href="bk:msg:' + photo["id"], after["html"])


class SendTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBeeper()
        self.bridge = Bridge(self.fake, poll=60)
        self.sid = by_title(self.bridge.chat_list("all"), "Family")["id"]

    def test_send_shows_pending_until_listed(self):
        view = self.bridge.send(self.sid, "  On my way  ", client_msg_id="a1")
        self.assertEqual(self.fake.sent, [("!fam:wa", "On my way", None)])
        self.assertIn("You · sending…", view["html"])
        with self.fake.lock:
            self.fake._add("!fam:wa", None, "On my way")
        view = self.bridge.chat_view(self.sid)
        self.assertNotIn("sending…", view["html"])
        self.assertEqual(view["html"].count("On my way"), 1)

    def test_pending_matches_markdown_beeper_formatted(self):
        self.bridge.send(self.sid, "within reach\n\n- sent from my ereader", client_msg_id="md")
        with self.fake.lock:
            self.fake._add("!fam:wa", None,
                           "<p>within reach</p>\n<ul>\n<li>sent from my ereader</li>\n</ul>")
        view = self.bridge.chat_view(self.sid)
        self.assertNotIn("sending…", view["html"])
        self.assertEqual(view["html"].count("sent from my ereader"), 1)

    def test_retry_with_same_id_sends_once(self):
        self.bridge.send(self.sid, "hi", client_msg_id="same")
        self.bridge.send(self.sid, "hi", client_msg_id="same")
        self.assertEqual(len(self.fake.sent), 1)
        self.bridge.send(self.sid, "hi", client_msg_id="other")
        self.assertEqual(len(self.fake.sent), 2)

    def test_reply_to_a_message(self):
        view = self.bridge.chat_view(self.sid)
        dad = next(m for m in view["messages"] if m["sender"] == "Dad")
        self.bridge.send(self.sid, "Me!", reply_to=dad["id"], client_msg_id="r")
        dad_long = next(m["id"] for m in self.fake.messages["!fam:wa"] if m.get("senderName") == "Dad")
        self.assertEqual(self.fake.sent[-1][2], dad_long)
        other = self.bridge.chat_view(by_title(self.bridge.chat_list("all"), "Sam Rivera")["id"])
        with self.assertRaises(BridgeError) as e:
            self.bridge.send(self.sid, "x", reply_to=other["messages"][0]["id"])
        self.assertEqual(e.exception.status, 409)

    def test_bad_text(self):
        for text in (None, "", "   ", 5, "x" * 4001):
            with self.assertRaises(BridgeError):
                self.bridge.send(self.sid, text)
        self.assertEqual(self.fake.sent, [])

    def test_send_when_beeper_is_down(self):
        self.fake.down = True
        with self.assertRaises(BridgeError) as e:
            self.bridge.send(self.sid, "hi", client_msg_id="x")
        self.assertEqual(e.exception.status, 503)
        self.fake.down = False
        self.bridge.send(self.sid, "hi", client_msg_id="x")  # a failed send isn't remembered
        self.assertEqual(len(self.fake.sent), 1)


class DiscordNamesTests(unittest.TestCase):
    """Discord channels: Beeper's senderName is the Matrix ID; names come from room state."""

    def setUp(self):
        self.fake = FakeBeeper()
        self.fake.state_calls = self.fake.profile_calls = 0
        cid = "!chan:discord"
        self.fake.chats[cid] = {"id": cid, "title": "#general", "network": "Discord", "type": "group",
                                "unreadCount": 0, "participants": {"items": [], "total": 1}}
        self.fake.messages[cid] = []
        for i, uid in enumerate(["@discordgo_1:beeper.local", "@discordgo_2:beeper.local",
                                 "@discordgo_3:beeper.local"]):
            self.fake._add(cid, uid, f"hello {i}", senderID=uid)
        state = [{"type": "m.room.member", "state_key": "@discordgo_1:beeper.local",
                  "content": {"displayname": "Amanda"}},
                 {"type": "m.room.member", "state_key": "@discordgo_2:beeper.local",
                  "content": {"displayname": "Ҡ𝖊𝖓𝖉𝖆𝖑𝖎𝖓𝖆"}},
                 {"type": "m.room.topic", "state_key": "", "content": {}}]

        def room_state(chat_id):
            self.fake.state_calls += 1
            return state if chat_id == cid else []

        def profile(user_id):
            self.fake.profile_calls += 1
            return {"displayname": "mistermarvel"} if user_id == "@discordgo_3:beeper.local" else {}
        self.fake.room_state, self.fake.profile = room_state, profile
        self.bridge = Bridge(self.fake, poll=60)

    def test_names_in_chat_and_list(self):
        sid = by_title(self.bridge.chat_list("all"), "#general")["id"]
        self.assertEqual(by_title(self.bridge.chat_list("all"), "#general")["preview"], "mistermarvel: hello 2")
        html = self.bridge.chat_view(sid)["html"]
        self.assertIn("Amanda ·", html)
        self.assertIn("Ҡendalina ·", html)  # fancy letters made plain (Ҡ is a real Cyrillic letter)
        self.assertIn("mistermarvel ·", html)  # not in the room's state: their profile
        self.assertNotIn("discordgo", html)
        self.bridge.chat_view(sid)
        self.assertEqual(self.fake.state_calls, 1)  # kept, not asked again

    def test_bare_previews_are_filled_in(self):
        cid = "!chan:discord"
        gif = self.fake._add(cid, "@discordgo_1:beeper.local", "", senderID="@discordgo_1:beeper.local",
                             type="VIDEO", attachments=[{"type": "video", "isGif": True, "mimeType": "video/mp4"}])
        bare = {k: gif[k] for k in ("id", "chatID", "senderID", "senderName", "timestamp", "sortKey")}
        self.fake.chats[cid]["preview"] = bare  # as Beeper's list gives it
        calls = []

        def get_message(chat_id, message_id):
            calls.append(message_id)
            return next(dict(m) for m in self.fake.messages[chat_id] if m["id"] == message_id)
        self.fake.get_message = get_message
        self.assertEqual(by_title(self.bridge.chat_list("all"), "#general")["preview"], "Amanda: [GIF]")
        self.bridge.refresh_chats()
        self.assertEqual(calls, [gif["id"]])  # once, then from memory

    def test_membership_notices_are_hidden(self):
        cid = "!chan:discord"
        for i, m in enumerate(self.fake.messages[cid]):  # a quiet channel
            m["timestamp"] = f"2020-01-01T00:00:0{i}.000Z"
        real = self.fake.messages[cid][-1]
        self.fake._add(cid, "@discordgobot:beeper.local", "Zed was invited to the chat", type=None,
                       senderID="@discordgobot:beeper.local")
        self.fake._add(cid, "Zed", "Zed joined the chat", type=None, senderID="@discordgo_9:beeper.local")
        self.fake.chats[cid]["lastActivity"] = "2099-01-01T00:00:00.000Z"  # the notice bumped it
        rows = self.bridge.chat_list("all")["chats"]
        row = by_title({"chats": rows}, "#general")
        self.assertEqual(row["preview"], "mistermarvel: hello 2")
        self.assertEqual(row["updated"], real["timestamp"])
        titles = [r["title"] for r in rows]
        self.assertEqual(titles[-1], "#general")  # the notice doesn't move it to the top
        html = self.bridge.chat_view(row["id"])["html"]
        self.assertNotIn("joined the chat", html)
        self.assertNotIn("invited to the chat", html)
        # Someone typing it is a real message.
        self.assertFalse(render.is_membership_notice({"type": "TEXT", "text": "Bob joined the chat"}))
        self.assertTrue(render.is_membership_notice({"text": "Bob changed their profile picture"}))

    def test_reaction_previews(self):
        self.assertEqual(render.message_summary({"type": "REACTION", "isHidden": True}), "reacted to a message")
        self.assertEqual(render.message_summary({"type": "REACTION", "text": "👍"}), "reacted 👍")
        self.assertEqual(render.chat_preview({"type": "single", "preview": {"type": "REACTION", "isSender": True}}),
                         "You: reacted to a message")

    def test_send_status(self):
        ok = {"isSender": True, "text": "hi", "timestamp": "2026-11-28T07:55:27.622Z",
              "sendStatus": {"status": "SUCCESS", "timestamp": "2026-11-28T07:55:27.973Z"}}
        html = render.message_html(ok, "m1", image_ref=lambda a, alt: None, quote=None, show_sender=True)
        self.assertNotIn("status", html)
        self.assertNotIn("2026", html)
        self.assertIsNone(render.send_status_label({"sendStatus": "sent"}))
        self.assertEqual(render.send_status_label({"sendStatus": {"status": "FAILED"}}), "not sent")
        self.assertEqual(render.send_status_label({"sendStatus": {"status": "PENDING"}}), "sending…")

    def test_clean_name(self):
        from beeperbridge.names import clean, looks_like_id
        self.assertEqual(clean("𝓐𝓶𝔂  Lee"), "Amy Lee")
        self.assertEqual(clean("Zoë"), "Zoë")
        self.assertTrue(looks_like_id("@x:beeper.local"))
        self.assertFalse(looks_like_id("Amanda"))


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBeeper()
        self.bridge = Bridge(self.fake, poll=60)
        self.bridge.refresh_chats()
        self.sid = by_title(self.bridge.chat_list("all"), "Sam Rivera")["id"]

    def test_actions_show_in_the_list_at_once(self):
        v = self.bridge.list_v
        self.bridge.action(self.sid, "read")
        self.assertGreater(self.bridge.list_v, v)
        self.assertEqual(by_title(self.bridge.chat_list(), "Sam Rivera")["unread"], 0)
        self.bridge.action(self.sid, "unread")
        self.assertTrue(by_title(self.bridge.chat_list("unread"), "Sam Rivera")["marked_unread"])
        self.bridge.action(self.sid, "archive")
        self.assertNotIn("Sam Rivera", [c["title"] for c in self.bridge.chat_list()["chats"]])
        self.assertTrue(self.fake.chats["!sam:signal"]["isArchived"])
        self.bridge.action(self.sid, "unarchive")
        self.assertIn("Sam Rivera", [c["title"] for c in self.bridge.chat_list()["chats"]])
        with self.assertRaises(BridgeError):
            self.bridge.action(self.sid, "explode")


class ImageTests(unittest.TestCase):
    def test_asset_urls(self):
        self.assertEqual(asset_url({"id": "mxc://a/b", "srcURL": "file:///x"}), "mxc://a/b")
        self.assertEqual(asset_url({"id": "x", "srcURL": "/tmp/p.jpg"}), "file:///tmp/p.jpg")
        self.assertIsNone(asset_url({"id": "x", "srcURL": "https://cdn/p.jpg"}))
        self.assertEqual(asset_url({"_poster": True, "posterImg": "localmxc://v"}), "localmxc://v")

    def test_shrunk_grayscale_and_cached(self):
        fake = FakeBeeper()
        with tempfile.TemporaryDirectory() as d:
            images = Images(fake, Path(d))
            ref = images.ref({"type": "img", "id": "mxc://demo/beach"}, "beach")
            image_id = ref.split("bkimg:")[1].split('"')[0]
            data, ctype = images.get(image_id, 200)
            # Grayscale JPEG with Pillow or ImageMagick; without either, the original (a PNG here).
            self.assertEqual(ctype, "image/jpeg" if images.pillow or images.converter else "image/png")
            if images.pillow:
                from PIL import Image
                with Image.open(io.BytesIO(data)) as im:
                    self.assertEqual(im.mode, "L")
                    self.assertEqual(im.width, 200)
            again = Images(fake, Path(d))  # a restart: the disk cache still has it
            again.registry[image_id] = "mxc://demo/beach"
            self.assertEqual(again.get(image_id, 200), (data, ctype))
            self.assertEqual(fake.serve_calls, 1)
            with self.assertRaises(Exception):
                images.get("unknown1", 200)

    def test_transparent_png_goes_on_white(self):
        images = Images(None, None)
        if not images.pillow:
            self.skipTest("Pillow isn't installed")
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(buf, "PNG")
        data, _ = images.for_eink(buf.getvalue(), "image/png", 100)
        with Image.open(io.BytesIO(data)) as im:
            self.assertGreater(im.getpixel((5, 5)), 240)


class FileTests(unittest.TestCase):
    def test_only_pdfs_beeper_can_serve_are_links(self):
        files = Files(FakeBeeper())
        self.assertIsNone(files.ref({"type": "unknown", "id": "mxc://a/b", "fileName": "notes.docx"}))
        self.assertIsNone(files.ref({"type": "unknown", "srcURL": "https://cdn/x.pdf", "fileName": "x.pdf"}))
        ref = files.ref({"type": "unknown", "id": "mxc://a/b", "mimeType": "application/pdf"})
        self.assertIn("document.pdf", ref)
        ref = files.ref({"type": "unknown", "id": "mxc://a/c", "fileName": "Big <Plan>.PDF",
                         "fileSize": 5 * 1024 * 1024})
        self.assertIn("Big &lt;Plan&gt;.PDF", ref)
        self.assertIn("PDF, 5.0 MB", ref)
        html = render.attachment_html({"type": "unknown", "id": "mxc://a/d", "fileName": "a.zip",
                                       "fileSize": 4096}, lambda a, alt: None, files.ref)
        self.assertEqual(html, '<p class="att">[file: a.zip, 4 KB]</p>')

    def test_something_else_named_pdf_isnt_sent(self):
        fake = FakeBeeper()
        fake.assets["mxc://a/fake"] = b"<html>not a pdf</html>"
        files = Files(fake)
        ref = files.ref({"type": "unknown", "id": "mxc://a/fake", "fileName": "x.pdf"})
        file_id = ref.split("bk:file:")[1].split('"')[0]
        with self.assertRaises(FileError) as e:
            files.get(file_id)
        self.assertEqual(e.exception.status, 415)
        with self.assertRaises(FileError) as e:
            files.get("unknown1")
        self.assertEqual(e.exception.status, 404)

    def test_sizes(self):
        self.assertEqual([size_text(n) for n in (None, 0, 100, 182000, 2.5 * 1024 * 1024)],
                         ["", "", "1 KB", "177 KB", "2.5 MB"])


class RenderTests(unittest.TestCase):
    def test_network_short(self):
        self.assertEqual(render.network_short("WhatsApp"), "WA")
        self.assertEqual(render.network_short("Something Long Name"), "Somethin")

    def test_html_message_text(self):
        m = {"text": "<blockquote>Replied to @Ray Walz's story</blockquote><p><a href=\"https://ig/s/1\">"
                     "https://ig/s/1</a></p>"}
        self.assertEqual(render.message_text(m), "↪ Replied to @Ray Walz's story\nhttps://ig/s/1")
        self.assertEqual(render.message_text({"text": "<p>a &amp; b<br>c</p>"}), "a & b\nc")
        self.assertEqual(render.message_text({"text": "2 < 3 and 4 > 1"}), "2 < 3 and 4 > 1")  # not HTML
        self.assertEqual(render.message_summary({"text": "<p><b>hi</b></p>"}), "hi")
        html = render.message_html({"text": "<p>x</p>", "timestamp": "2026-11-27T10:00:00Z"}, "m1",
                                   image_ref=lambda a, alt: None, quote=None, show_sender=False)
        self.assertNotIn("&lt;p&gt;", html)

    def test_emoji_become_names(self):
        self.assertEqual(render.plain_emoji("ok 👍🏽!"), "ok (thumbs up)!")
        self.assertEqual(render.plain_emoji("🇺🇸 ❤️"), "US ❤")  # ❤ is in the fonts; the selector goes
        self.assertEqual(render.plain_emoji("👨‍👩‍👧"), "(man)(woman)(girl)")
        self.assertIn("(face with tears of joy)", render.text_html("lol 😂"))
        self.assertEqual(render.one_line("🎉 done"), "(party popper) done")

    def test_emoji_as_pictures(self):
        token = render.RAW_EMOJI.set(True)
        try:
            self.assertEqual(render.esc("ok 👍🏽 & 1️⃣"),
                             'ok <span class="emo">👍🏽</span> &amp; <span class="emo">1️⃣</span>')
            self.assertEqual(render.esc("👨‍👩‍👧 🇺🇸"),
                             '<span class="emo">👨‍👩‍👧</span> <span class="emo">🇺🇸</span>')
            self.assertEqual(render.esc("2 < 3 ↪ #1 ©"), "2 &lt; 3 ↪ #1 ©")  # text symbols stay text
            self.assertEqual(render.one_line("🎉 done"), "🎉 done")  # lists draw them with a fallback font
            self.assertTrue(render.in_emoji_font(0x1F44D))
            self.assertFalse(render.in_emoji_font(0x1F6DD + 0x900))  # not an emoji at all
        finally:
            render.RAW_EMOJI.reset(token)
        self.assertEqual(render.plain_emoji("1️⃣"), "1")

    def test_reactions_hidden_and_sender_shown_on_change(self):
        ms = [
            {"id": "1", "isSender": False, "senderID": "a", "senderName": "Ann", "text": "one",
             "timestamp": "2026-11-27T10:00:00Z"},
            {"id": "2", "isSender": False, "senderID": "a", "senderName": "Ann", "text": "two",
             "timestamp": "2026-11-27T10:01:00Z"},
            {"id": "3", "type": "REACTION", "text": "👍", "timestamp": "2026-11-27T10:02:00Z"},
            {"id": "4", "isSender": True, "text": "three", "timestamp": "2026-11-27T10:03:00Z"},
        ]
        html = render.chat_html(ms, lambda m: m["id"], image_ref=lambda a, alt: None, older=False)
        self.assertEqual(html.count("Ann ·"), 1)
        self.assertNotIn("👍", html)
        self.assertIn(">You · ", html)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBeeper()
        self.bridge = Bridge(self.fake, poll=60)
        self.httpd = serve(self.bridge, "127.0.0.1", 0, "secret")
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, method, path, body=None, token="secret"):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if token:
            req.add_header("authorization", f"Bearer {token}")
        if data:
            req.add_header("content-type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.headers.get("content-type"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("content-type"), e.read()

    def json(self, *a, **kw):
        status, _ct, raw = self.call(*a, **kw)
        return status, json.loads(raw)

    def test_auth(self):
        self.assertEqual(self.call("GET", "/v1/health", token=None)[0], 401)
        self.assertEqual(self.call("GET", "/v1/health", token="wrong")[0], 401)
        status, body = self.json("GET", "/v1/health")
        self.assertEqual((status, body["beeper"]), (200, "ok"))

    def test_flow(self):
        status, body = self.json("GET", "/v1/chats?filter=unread&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["chats"]), 2)
        self.assertTrue(body["more"])
        sid = body["chats"][0]["id"]
        status, view = self.json("GET", f"/v1/chats/{sid}?read=1")
        self.assertEqual(status, 200)
        status, waited = self.json("GET", f"/v1/chats/{sid}/wait?v={view['v']}&timeout=0")
        self.assertEqual((status, waited["changed"]), (200, False))
        status, sent = self.json("POST", f"/v1/chats/{sid}/send", {"text": "hello", "client_msg_id": "c1"})
        self.assertEqual(status, 200)
        self.assertIn("sending…", sent["html"])
        mid = view["messages"][0]["id"]
        status, reacted = self.json("POST", f"/v1/chats/{sid}/react", {"message": mid, "key": "👍"})
        self.assertEqual(status, 200)
        self.assertEqual(reacted["messages"][0]["reactions"][-1]["who"], ["You"])
        status, _b = self.json("POST", f"/v1/chats/{sid}/react", {"message": mid, "key": "👍", "remove": True})
        self.assertEqual(status, 200)
        self.assertEqual(self.json("POST", f"/v1/chats/{sid}/react", {"message": mid})[0], 400)
        status, body = self.json("POST", f"/v1/chats/{sid}/archive")
        self.assertEqual((status, body["ok"]), (200, True))
        status, img_ct, data = self.call("GET", f"/v1/img/{view['images'][0]}.jpg?w=300")
        converts = self.bridge.images.pillow or self.bridge.images.converter
        self.assertEqual((status, img_ct), (200, "image/jpeg" if converts else "image/png"))
        launch = next(c["id"] for c in self.json("GET", "/v1/chats?filter=all")[1]["chats"]
                      if c["title"] == "#launch (rocket)")
        pdf = self.json("GET", f"/v1/chats/{launch}")[1]["files"][0]
        status, pdf_ct, data = self.call("GET", f"/v1/file/{pdf}.pdf")
        self.assertEqual((status, pdf_ct), (200, "application/pdf"))
        self.assertTrue(data.startswith(b"%PDF-"))
        self.assertEqual(self.json("GET", "/v1/file/unknown1")[0], 404)
        status, waited = self.json("GET", f"/v1/chats/wait?v=0&timeout=0")
        self.assertTrue(waited["changed"])

    def test_unused_body_doesnt_spill_into_the_next_request(self):
        import http.client
        sid = self.json("GET", "/v1/chats")[1]["chats"][0]["id"]
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        headers = {"authorization": "Bearer secret", "content-type": "application/json"}
        conn.request("POST", f"/v1/chats/{sid}/read", body="{}", headers=headers)
        self.assertEqual(conn.getresponse().read() and 200, 200)
        conn.request("GET", "/v1/health", headers=headers)  # same connection
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertTrue(json.loads(resp.read())["ok"])
        conn.close()

    def test_emoji_mode_is_per_request(self):
        with self.fake.lock:
            self.fake._add("!sam:signal", "Sam Rivera", "great 🎉")
        sid = next(c["id"] for c in self.json("GET", "/v1/chats?filter=all")[1]["chats"]
                   if c["title"] == "Sam Rivera")
        names = self.json("GET", f"/v1/chats/{sid}")[1]
        pictures = self.json("GET", f"/v1/chats/{sid}?emoji=1")[1]
        self.assertIn("great (party popper)", names["html"])
        self.assertIn('great <span class="emo">🎉</span>', pictures["html"])
        rows = self.json("GET", "/v1/chats?filter=all&emoji=1")[1]["chats"]
        self.assertEqual(next(c for c in rows if c["title"] == "Sam Rivera")["preview"], "great 🎉")
        self.assertIn("(party popper)", self.json("GET", f"/v1/chats/{sid}")[1]["html"])  # not sticky

    def test_ring_passes_on_the_ring_services_notes_as_beeper(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        asked = []

        class Ring(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                data = json.dumps({"events": [{"n": 5, "kind": "text", "text": "hi"}], "last": 5}).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.assertEqual(self.json("GET", "/v1/ring")[0], 404)  # off
        self.assertFalse(self.json("GET", "/v1/chats")[1]["ring"])
        ring = ThreadingHTTPServer(("127.0.0.1", 0), Ring)
        threading.Thread(target=ring.serve_forever, daemon=True).start()
        try:
            self.bridge.ring_url = f"http://127.0.0.1:{ring.server_address[1]}"
            self.assertTrue(self.json("GET", "/v1/chats")[1]["ring"])
            status, body = self.json("GET", "/v1/ring?after=3&timeout=0")
            self.assertEqual((status, body["last"], body["events"][0]["text"]), (200, 5, "hi"))
            self.assertEqual(asked, ["/v1/ring?app=beeper&after=3&timeout=0"])
        finally:
            ring.shutdown()
            ring.server_close()
        self.assertEqual(self.json("GET", "/v1/ring")[0], 503)  # the service is down

    def test_ring_settings_go_to_the_ring_service(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        state = {"transcriber": "openai", "openai": True, "phone_text_seen": False}

        class Ring(BaseHTTPRequestHandler):
            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply(200, state)

            def do_POST(self):
                name = json.loads(self.rfile.read(int(self.headers["content-length"])))["transcriber"]
                if name not in ("openai", "phone"):
                    return self.reply(400, {"error": "transcriber is one of openai, phone"})
                state["transcriber"] = name
                self.reply(200, state)

            def log_message(self, *a):
                pass

        self.assertEqual(self.json("GET", "/v1/ring/settings")[0], 404)  # off
        ring = ThreadingHTTPServer(("127.0.0.1", 0), Ring)
        threading.Thread(target=ring.serve_forever, daemon=True).start()
        try:
            self.bridge.ring_url = f"http://127.0.0.1:{ring.server_address[1]}"
            self.assertEqual(self.json("GET", "/v1/ring/settings")[1]["transcriber"], "openai")
            status, body = self.json("POST", "/v1/ring/settings", {"transcriber": "phone"})
            self.assertEqual((status, body["transcriber"]), (200, "phone"))
            self.assertEqual(self.json("POST", "/v1/ring/settings", {"transcriber": "siri"})[0], 400)
        finally:
            ring.shutdown()
            ring.server_close()
        self.assertEqual(self.json("GET", "/v1/ring/settings")[0], 503)  # the service is down

    def test_errors(self):
        self.assertEqual(self.json("GET", "/v1/chats/nochat99")[0], 404)
        self.assertEqual(self.json("GET", "/v1/nope")[0], 404)
        self.assertEqual(self.json("GET", "/v1/chats?limit=x")[0], 400)
        sid = self.json("GET", "/v1/chats")[1]["chats"][0]["id"]
        self.assertEqual(self.json("POST", f"/v1/chats/{sid}/send", {"text": ""})[0], 400)
        self.assertEqual(self.json("GET", "/v1/img/unknown1")[0], 404)


class UpdateTests(unittest.TestCase):
    """Release checks, self-update and rollback against real git repos in a temp folder."""

    def setUp(self):
        import subprocess
        import tempfile
        from pathlib import Path
        self.sp = subprocess
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        self.origin, self.repo = root / "origin.git", root / "clone"
        self.git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=root)
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=root)
        self.git("remote", "add", "origin", str(self.origin))
        for d in ("bridge", "plugin/beeper.koplugin"):
            (self.repo / d).mkdir(parents=True)
        self.commit("0.1.1", "first")
        self.base = self.rev("HEAD")
        self.git("push", "-q", "-u", "origin", "main")

    def tearDown(self):
        self.dir.cleanup()

    def git(self, *args, cwd=None):
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.com", "PATH": __import__("os").environ["PATH"]}
        return self.sp.run(["git", *args], cwd=cwd or self.repo, check=True, capture_output=True,
                           text=True, env=env).stdout.strip()

    def rev(self, ref):
        return self.git("rev-parse", ref)

    def commit(self, version, msg):
        (self.repo / "plugin/beeper.koplugin/_meta.lua").write_text(f'return {{ name = "beeper", version = "{version}" }}\n')
        (self.repo / "bridge/v.txt").write_text(f"{version} {msg}")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def release(self, version):
        """A newer release on the remote, made from another clone."""
        other = self.repo.parent / f"rel-{version}"
        self.git("clone", "-q", str(self.origin), str(other), cwd=self.repo.parent)
        (other / "plugin/beeper.koplugin/_meta.lua").write_text(f'return {{ name = "beeper", version = "{version}" }}\n')
        self.git("commit", "-q", "-am", f"release {version}", cwd=other)
        self.git("tag", f"v{version}", cwd=other)
        self.git("push", "-q", "--tags", "origin", "HEAD:main", cwd=other)

    def updater(self, ok=True, version="0.1.1"):
        import sys
        from beeperbridge.update import Updater
        return Updater(repo=self.repo, version=version,
                       test_command=[sys.executable, "-c", f"raise SystemExit({0 if ok else 1})"])

    def test_versions_match(self):
        from beeperbridge import __version__
        from beeperbridge.update import plugin_version
        self.assertEqual(plugin_version(), __version__)  # bump both for a release

    def test_check_finds_the_newest_release_only(self):
        up = self.updater()
        up.check()
        self.assertIsNone(up.latest)
        self.release("0.1.2")
        self.git("tag", "v0.3.0-rc1", cwd=self.repo)  # not a release (and only local)
        up.check()
        self.assertEqual(up.latest, "v0.1.2")
        info = up.info()
        self.assertEqual((info["release"], info["self_update"], info["plugin"]), ("0.1.2", True, "0.1.1"))
        self.assertIsNone(self.updater(version="0.1.2").check() or self.updater(version="0.1.2").latest)

    def test_update_tests_first_then_fast_forwards_and_rolls_back(self):
        from beeperbridge.update import rollback
        self.release("0.1.2")
        up = self.updater()
        up.check()
        up.update_to(up.latest)
        self.assertEqual(self.rev("HEAD"), self.rev("v0.1.2^{commit}"))
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD"), "main")  # still on the branch
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)  # test checkout removed
        self.assertIn("0.1.1", rollback(repo=self.repo))
        self.assertEqual(self.rev("HEAD"), self.base)

    def test_failed_tests_change_nothing(self):
        from beeperbridge.update import UpdateError
        self.release("0.1.2")
        up = self.updater(ok=False)
        up.check()
        with self.assertRaises(UpdateError) as e:
            up.update_to(up.latest)
        self.assertIn("tests failed", str(e.exception))
        self.assertEqual(self.rev("HEAD"), self.base)
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)

    def test_refuses_local_changes_and_diverged_checkouts(self):
        from beeperbridge.update import UpdateError
        self.release("0.1.2")
        up = self.updater()
        up.check()
        (self.repo / "bridge/v.txt").write_text("edited")
        self.assertIn("local changes", up.blocker())
        self.assertFalse(up.info()["self_update"])
        self.assertIn("git pull", up.info()["manual"])
        with self.assertRaises(UpdateError):
            up.start(lambda: None)
        self.git("checkout", "--", ".")
        self.commit("0.1.1", "a local commit")
        with self.assertRaises(UpdateError) as e:
            up.update_to(up.latest)
        self.assertIn("by hand", str(e.exception))

    def test_start_runs_in_the_background_and_restarts(self):
        import time as _time
        self.release("0.1.2")
        up = self.updater()
        up.check()
        restarted = threading.Event()
        up.start(restarted.set)
        self.assertTrue(restarted.wait(30))
        self.assertEqual(up.status, "restarting")
        self.assertEqual(self.rev("HEAD"), self.rev("v0.1.2^{commit}"))
        _time.sleep(0)

    def test_failure_can_be_retried_and_a_newer_release_clears_it(self):
        self.release("0.1.2")
        up = self.updater(ok=False)
        up.check()
        for _attempt in range(2):  # a failed update can be tried again
            up.start(lambda: None)
            for _i in range(300):
                if up.status != "updating":
                    break
                time.sleep(0.05)
            self.assertEqual((up.status, up.failed_tag), ("failed", "v0.1.2"))
            self.assertIn("tests failed", up.info()["message"])
        up.check()  # the same release: the failure still applies
        self.assertEqual(up.status, "failed")
        self.release("0.1.3")
        up.check()
        self.assertEqual((up.status, up.latest, up.info().get("message")), ("idle", "v0.1.3", None))

    def test_no_remote_is_quiet(self):
        self.git("remote", "remove", "origin")
        up = self.updater()
        up.check()
        self.assertIsNone(up.latest)
        self.assertTrue(up.last_failed)

    def test_plugin_files_are_served_by_name_only(self):
        import hashlib
        from beeperbridge.update import UpdateError, plugin_file, plugin_manifest
        m = plugin_manifest()
        names = [f["path"] for f in m["files"]]
        self.assertIn("main.lua", names)
        self.assertIn("cacert.pem", names)
        main = next(f for f in m["files"] if f["path"] == "main.lua")
        self.assertEqual(hashlib.sha256(plugin_file("main.lua")).hexdigest(), main["sha256"])
        for bad in ("../README.md", ".hidden", "nope.lua", "sub/main.lua"):
            with self.assertRaises(UpdateError):
                plugin_file(bad)


class UpdateHttpTests(ServerTests):
    def setUp(self):
        from beeperbridge.update import Updater
        super().setUp()
        self.bridge.updater = Updater(enabled=False)

    def test_update_routes(self):
        import beeperbridge
        status, body = self.json("GET", "/v1/chats")
        self.assertEqual((status, body["update"]["bridge"], body["update"]["release"]),
                         (200, beeperbridge.__version__, None))
        status, manifest = self.json("GET", "/v1/plugin")
        self.assertEqual(status, 200)
        names = [f["path"] for f in manifest["files"]]
        self.assertIn("beeper_api.lua", names)
        self.assertIn("NotoEmoji-Regular.ttf", names)
        status, _ct, data = self.call("GET", "/v1/plugin/files/beeper_api.lua")
        self.assertEqual(status, 200)
        self.assertIn(b"HTTP client", data)
        self.assertEqual(self.call("GET", "/v1/plugin/files/..%2Fx")[0], 404)
        self.assertEqual(self.call("GET", "/v1/plugin", token="wrong")[0], 401)
        self.assertEqual(self.json("POST", "/v1/update", {"action": "update"})[0], 409)  # no restart
        self.assertEqual(self.json("POST", "/v1/update", {"action": "nope"})[0], 400)


class InstallTests(unittest.TestCase):
    def test_install_writes_settings_and_keeps_others(self):
        with tempfile.TemporaryDirectory() as d:
            ko = Path(d) / ".adds" / "koreader"
            (ko / "plugins").mkdir(parents=True)
            (ko / "settings").mkdir()
            (ko / "settings" / "beeper.lua").write_text('return {\n    ["mark_read"] = false,\n}\n')
            dest, settings = install(Path(d), "http://100.1.2.3:8788", "tok")
            self.assertTrue((dest / "main.lua").exists())
            text = settings.read_text()
            self.assertIn('["bridge_url"] = "http://100.1.2.3:8788",', text)
            self.assertIn('["bridge_token"] = "tok",', text)
            self.assertIn('["mark_read"] = false', text)
            install(Path(d), "http://100.1.2.3:8788", "tok2")  # again: replaces its own copy
            self.assertIn('"tok2"', settings.read_text())

    def test_wont_replace_another_plugin(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "plugins" / "beeper.koplugin").mkdir(parents=True)
            (Path(d) / "plugins" / "beeper.koplugin" / "_meta.lua").write_text('return { name = "other" }')
            with self.assertRaises(InstallError):
                install(Path(d), "http://x:1", "")

    def test_install_over_ssh(self):
        import stat
        from beeperbridge.install import install_ssh
        with tempfile.TemporaryDirectory() as d:
            ko = Path(d) / "dev" / "koreader"
            (ko / "plugins").mkdir(parents=True)
            (ko / "settings").mkdir()
            (ko / "settings" / "beeper.lua").write_text('return {\n    ["mark_read"] = false,\n}\n')
            (ko / "plugins" / "beeper.koplugin").mkdir()
            (ko / "plugins" / "beeper.koplugin" / "_meta.lua").write_text('return { name = "beeper" }')
            (ko / "plugins" / "beeper.koplugin" / "stale.lua").write_text("old")
            fake = Path(d) / "ssh"  # runs the remote command here, as sh would on the device
            fake.write_text('#!/bin/sh\nfor last; do :; done\nexec sh -c "$last"\n')
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            dest, settings = install_ssh("root@kobo", "http://100.1.2.3:8788", "tok",
                                         koreader=str(ko), ssh_command=str(fake))
            self.assertEqual(dest, f"{ko}/plugins/beeper.koplugin")
            self.assertTrue((ko / "plugins" / "beeper.koplugin" / "main.lua").exists())
            self.assertFalse((ko / "plugins" / "beeper.koplugin" / "stale.lua").exists())
            text = (ko / "settings" / "beeper.lua").read_text()
            self.assertIn('"tok"', text)
            self.assertIn('["mark_read"] = false', text)
            (ko / "plugins" / "beeper.koplugin" / "_meta.lua").write_text('return { name = "other" }')
            with self.assertRaises(InstallError):
                install_ssh("root@kobo", "http://x:1", "", koreader=str(ko), ssh_command=str(fake))
            with self.assertRaises(InstallError):  # no KOReader there
                install_ssh("root@kobo", "http://x:1", "", koreader=str(Path(d) / "nope"), ssh_command=str(fake))

    def test_write_settings_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.lua"
            write_settings(p, {"bridge_token": 'a"b\\c'})
            self.assertIn(r'"a\"b\\c"', p.read_text())


if __name__ == "__main__":
    unittest.main()
