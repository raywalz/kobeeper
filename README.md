# KOBeeper

[![tests](https://github.com/raywalz/kobeeper/actions/workflows/tests.yml/badge.svg)](https://github.com/raywalz/kobeeper/actions/workflows/tests.yml)

**Your [Beeper](https://www.beeper.com) chats on an e-reader.**

A [KOReader](https://koreader.rocks) plugin (Lua) and a small bridge (Python) that bring
every chat Beeper connects (WhatsApp, Signal, Instagram, Discord, Telegram, Slack, iMessage
and more) to a Kobo, Kindle, PocketBook, or anything else that runs KOReader: an inbox,
chats with photos, replies, and inbox triage, drawn for e-ink.

It's a sibling of [T3 KOde](https://github.com/raywalz/t3kode), which does the same for
[T3 Code](https://github.com/pingdotgg/t3code) agent threads, and shares its design: a thin
plugin on the e-reader, and a bridge on a computer that does the network-specific work.

<img src="docs/screenshots/inbox.png" width="32%" alt="Inbox: unread chats in bold with a dot, network and time on the right">
<img src="docs/screenshots/chat.png" width="32%" alt="A group chat: day headings, your messages marked with a bar, a grayscale photo, a quoted reply, a voice note's transcript">
<img src="docs/screenshots/reply.png" width="32%" alt="Replying to a specific message, with the message quoted above the text box">

```
Kobo (beeper.koplugin) ──HTTP/JSON, Bearer──▶ beeperbridge (Python stdlib, LAN/Tailscale)
                                                  └─ localhost:23373 ──▶ Beeper Desktop
```

The e-reader never holds your Beeper token. The bridge runs next to Beeper Desktop, talks
to its [local API](https://developers.beeper.com/desktop-api), and sends the device short
ids, pre-rendered HTML, and photos shrunk to grayscale.

## What it does

- **Inbox**: unread chats get a dot and bold, with a count, network and time. Pinned chats
  come first; muted ones are dimmed. The menu button switches between Inbox, Unread only,
  and Archived, and with more than one account, narrows the list to one (WhatsApp, Signal, or
  each Discord account on its own). The list remembers the account you chose.
- **Chats**: day headings, sender names (in Discord channels, each member's name in that
  server), your own messages marked with a bar on the left, replies with the
  message they answer, reactions, photos (tap for full screen), video preview frames, and
  voice notes with their transcript when Beeper has one. Tap a PDF to read it a page at a
  time (tap the sides or swipe to turn, pinch to zoom). **Earlier messages** at the top
  loads more. Emoji show as black-and-white pictures, using the bundled [Noto Emoji](https://fonts.google.com/noto/specimen/Noto+Emoji) font (SIL Open Font License, `NotoEmoji-OFL.txt`). Settings can switch to names instead (`(thumbs up)`).
- **Reactions**: hold a message (or tap its name, time or reactions) to react with 👍 ❤️ 😂
  😮 😢 🙏 or any emoji already on it, or **More emoji…** for every emoji the emoji keyboard
  has, recent ones first. The same menu shows who reacted with what. Tap one of yours
  (ticked) to take it back.
- **Replying**: **Reply** at the bottom, or hold a message (or tap its name or time) and
  choose **Reply to this**. If you close the text box without sending, it keeps what you typed, and
  so does a failed send. The keyboard is iPhone-style by default: four rows of bigger keys,
  123 and #+= pages, shift for one letter (tap twice or hold for caps lock), capitals at the
  start of a sentence, two spaces for ". ", a swipe on the space bar to move the cursor, and
  backspace that repeats while held (letters, then words). The emoji key beside 123 opens
  about 1,100 emoji in categories, with the ones you've used lately first; tap a category
  again or swipe sideways on the emoji for its next page. Settings → Keyboard switches to
  an Android (Gboard) layout, with digits in the top row's hold popups, or KOReader's own.
- **Dictation with a Pebble Index 01 ring** (optional): hold the ring's button and talk.
  The words go into the open text box; else into the open chat's draft, shown as a row with
  **Send** and **Clear**; else they wait for your next message. End a note with "send it",
  or use double-click and hold, to send; "scratch that" clears. It needs the
  [Index ring](https://github.com/raywalz/index-ring) service on the bridge's machine and
  `RING_URL` in `.env`. The same ring works with T3 KOde: a note goes only to whichever app
  is open.
- **Triage**: hold a chat in the list, or the title of an open chat, to mark it read or
  unread, or archive it. Opening a chat marks it read (Settings can turn this off).
- **Staying current**: the list checks every 30 s and an open chat every 15 s. Neither
  redraws unless something changed. Wi-Fi comes back on when needed after sleep.

## What you need

- **An e-reader with [KOReader](https://koreader.rocks)** (tested on a Kobo Clara BW with
  KOReader 2025.08), on Wi-Fi.
- **A computer that's always on**, running [Beeper Desktop](https://www.beeper.com/download)
  signed in to your Beeper account (the free plan works), and Python 3.10 or newer for the
  bridge. The bridge uses only Python's standard library. Tested on Linux, where Beeper
  Desktop can run without a screen; see below. iMessage needs Beeper Desktop on a Mac.
- **A network path from the e-reader to that computer**: the same Wi-Fi, or
  [Tailscale](https://tailscale.com) (on the e-reader too) to reach it from anywhere.

## Set up

On the machine that will run Beeper Desktop (it can be the same one that runs the
T3 KOde bridge, if you use that):

1. **Beeper Desktop**: install it, log in, and turn on **Settings → Integrations → Desktop
   API**. Leave **Remote Access** off; the bridge connects locally. On a machine with no
   screen, see [contrib/beeper-desktop.service](contrib/beeper-desktop.service) (runs it under
   `xvfb-run`).
2. **Token**: **Settings → Integrations → Approved connections → +**. Then:
   ```sh
   cp .env.example .env    # set BEEPER_TOKEN, BRIDGE_HOST (e.g. your Tailscale IP), BRIDGE_TOKEN
   contrib/spike.sh        # read-only check: lists a few chats and one chat's messages
   ```
3. **Bridge**: `cd bridge && python3 -m beeperbridge`. To keep it running, use
   [contrib/beeper-bridge.service](contrib/beeper-bridge.service). It needs Python 3.10+
   and nothing else; Pillow or ImageMagick makes photos smaller and faster to draw.
4. **E-reader**: connect it over USB, then
   `python3 -m beeperbridge install-plugin /media/$USER/KOBOeReader` (from `bridge/`).
   This copies the plugin and writes the bridge address and token, so nothing needs typing.
   Eject, restart KOReader, and open **Tools → KOBeeper**.

   Or, over SSH, with no cable:
   `python3 -m beeperbridge install-plugin --ssh root@<e-reader's address>`. It finds
   KOReader's folder on Kobo, Kindle and PocketBook layouts (`--koreader` if yours is
   elsewhere). KOReader's own SSH server (**Settings → Network → SSH server**) listens on
   port 2222, so add `--port 2222` for that; add your public key there, or allow logins
   without a password while you install. Then restart KOReader.

## Updating

When there's a new release, the chat list says so at the top. Tap it, then **Update**:
the bridge tests the new version, updates itself and restarts, and then the plugin
updates from the bridge. If the new version's tests fail, nothing changes. A plugin
older than its bridge (say, after you updated the bridge by hand) gets an **Update
KOBeeper on this e-reader** row of its own.

The bridge updates itself only when it runs from a git clone with no local changes,
and only by fast-forwarding to a release tag (`vX.Y.Z`) of that clone's own remote.
Otherwise the row says what's in the way, and you update by hand: `git pull`, restart
the bridge, then tap **Update KOBeeper on this e-reader** (or run `install-plugin` again).

- `python3 -m beeperbridge rollback` goes back to the version before the last update;
  restart the bridge afterwards.
- The bridge looks for releases about once a day by asking its git remote for tags.
  `UPDATE_CHECK=0` in `.env` turns that off. An `https://` remote works without keys.
- A release bumps both `__version__` (bridge/beeperbridge/__init__.py) and the plugin's
  `_meta.lua` version (a test checks they match), then tags `vX.Y.Z`.

This works the same way as [T3 KOde's updates](https://github.com/raywalz/t3kode#updating).

## Try it without Beeper

```sh
cd bridge && python3 -m beeperbridge --demo
```

This serves made-up chats on port 8788. What you send appears, and in one-on-one chats
the other side answers a few seconds later.

## Development

- Tests: `cd bridge && python3 -m unittest discover -s tests`. CI also checks that the
  plugin's Lua files parse.
- API between the device and the bridge: [docs/bridge-api.md](docs/bridge-api.md).
- The plugin forks [T3 KOde](https://github.com/raywalz/t3kode)'s HTTP client
  (`beeper_api.lua`), full-screen view (`beeper_threadview.lua`) and gesture pass-through
  (`beeper_gestures.lua`); the bridge forks its server and updater.
- After copying new plugin files to the device, use **menu → Reload KOBeeper**.

## Limits

- Beeper warns that sending a lot can get a network account flagged. This only sends
  what you type, one message at a time.
- Beeper Desktop has to be running. Chats on Beeper's cloud bridges can show history
  late, while Beeper indexes it. Accounts you connected "on device" on another computer
  (shown under **On Other Devices** in Beeper's settings) aren't on this one; connect
  them here too to see those chats.
- New messages are found by checking; the bridge doesn't use Beeper's experimental
  WebSocket yet.
