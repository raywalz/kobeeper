# KOBeeper

Your Beeper chats (WhatsApp, Signal, iMessage, Telegram, Slack, …) on a KOReader
e-reader: an inbox, chats with photos, replies, and inbox triage. The T3 KOde
setup, used for messages instead.

<img src="docs/screenshots/inbox.png" width="32%" alt="Inbox: unread chats in bold with a dot, network and time on the right">
<img src="docs/screenshots/chat.png" width="32%" alt="A group chat: day headings, your messages indented, a grayscale photo, a quoted reply, a voice note's transcript">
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
  and Archived.
- **Chats**: day headings, sender names, your own messages indented, replies with the
  message they answer, reactions, photos (tap for full screen), video preview frames, and
  voice notes with their transcript when Beeper has one. **Earlier messages** at the top
  loads more. Emoji show as black-and-white pictures, using the bundled [Noto Emoji](https://fonts.google.com/noto/specimen/Noto+Emoji) font (SIL Open Font License, `NotoEmoji-OFL.txt`). Settings can switch to names instead (`(thumbs up)`).
- **Replying**: **Reply** at the bottom, or tap a message's name or time and choose
  **Reply to this**. If you close the text box without sending, it keeps what you typed, and
  so does a failed send.
- **Triage**: hold a chat in the list, or the title of an open chat, to mark it read or
  unread, or archive it. Opening a chat marks it read (Settings can turn this off).
- **Staying current**: the list checks every 30 s and an open chat every 15 s. Neither
  redraws unless something changed. Wi-Fi comes back on when needed after sleep.

## Set up

On the machine that will run Beeper Desktop (always on; it can be the same box as the
T3 KOde bridge):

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

This works the same way as T3 KOde's updates.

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
- The plugin forks T3 KOde's HTTP client (`beeper_api.lua`), full-screen view
  (`beeper_threadview.lua`) and gesture pass-through (`beeper_gestures.lua`).
- After copying new plugin files to the device, use **menu → Reload KOBeeper**.

## Limits

- Beeper warns that sending a lot can get a network account flagged. This only sends
  what you type, one message at a time.
- Beeper Desktop has to be running. Chats on Beeper's cloud bridges can show history
  late, while Beeper indexes it.
- New messages are found by checking; the bridge doesn't use Beeper's experimental
  WebSocket yet.
