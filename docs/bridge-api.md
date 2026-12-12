# Bridge API (device-facing)

A small HTTP/JSON API for the KOReader plugin. The bridge holds the Beeper token
and does all of the Beeper-specific work, so the device only draws what it gets and
sends back short ids.

- Base path `/v1`. Responses are compact UTF-8 JSON with `content-length`.
- Auth: `authorization: Bearer <BRIDGE_TOKEN>` on every request when a token is set.
  The bridge refuses to listen on a non-loopback address without one.
- Errors: `{"error": "..."}` with 400 (bad input), 401, 404 (unknown chat or image),
  409 (replying or reacting to a message the bridge no longer knows: reopen the chat),
  413, 415 (a "PDF" that isn't one), 502 (Beeper refused), or 503 (Beeper Desktop isn't answering).
- Chat ids are 8 characters, stable, and kept on disk, so they survive a bridge
  restart. Message ids are only valid while the bridge runs.
- Emoji: by default they arrive as their names (`👍` → `(thumbs up)`), since KOReader's fonts have none.
  Add `emoji=1` to any request when the device has the plugin's Noto Emoji font: emoji then stay as
  they are, and in `html` each run is wrapped in `<span class="emo">`. Emoji the font lacks still
  arrive as names (the font's characters are listed in `bridge/beeperbridge/emoji_codepoints.txt`).

## Versions and waiting

The chat list has a counter `v` that goes up when anything a row shows changes
(the bridge checks Beeper every `POLL` seconds). A chat view has a version `v`, a
fingerprint of its HTML. The wait endpoints return as soon as what you'd draw
differs from the `v` you pass, or after `timeout` seconds (max 120) with
`changed: false`. The plugin always passes `timeout=0`: a quick "changed since?".

## Endpoints

### `GET /v1/health`

`{"ok": true, "list_v": 12, "beeper": "ok" | "down", "notice"?: "...", "version": "0.1.0"}`

### `GET /v1/chats?filter=inbox&limit=30`

`filter`: `inbox` (not archived; the default), `unread`, `archived`, or `all`. Pinned
chats first, then by latest activity. `account` (optional, an `id` from `accounts`): only
that account's chats. The body's `accounts` lists every account with chats (whatever the
filters) as `{"id", "label"}`; the label is the network's name, plus the account's handle
when you have more than one on that network ("Discord @sam1"). `account` echoes the one
asked for.

```json
{"v": 7, "filter": "inbox", "unread": 2, "more": false, "accounts": [
  {"id": "signal", "label": "Signal"}, {"id": "whatsapp.1555", "label": "WhatsApp"}], "chats": [
  {"id": "md3q74xf", "title": "Family", "network": "WhatsApp", "net": "WA", "account": "whatsapp.1555",
   "group": true, "unread": 3, "marked_unread": false, "mentions": 0, "updated": "2026-11-28T05:41:09.000Z",
   "preview": "Jo: [voice message]", "pinned": true, "muted": false, "archived": false}],
 "ring": false}
```

`notice` (string) is present while Beeper can't be reached; the list is then the
last one the bridge saw. Show it prominently.

### `GET /v1/chats/wait?v=7&timeout=0&filter=inbox&limit=30`

The list (as above, `account` too) plus `changed`.

### `GET /v1/chats/<id>?read=1` and `?before=<cursor>`

One chat, newest page of messages. `read=1` marks it read in Beeper first.
`before=<older>` returns the page before (its own `html`, `images`, `messages`, `older`).

```json
{"id": "md3q74xf", "title": "Family", "network": "WhatsApp", "net": "WA", "group": true,
 "archived": false, "unread": 0, "v": "8a5e2487d914", "can_send": true,
 "older": "cursor-or-null", "first_unread": "pvehdnug-or-null",
 "images": ["bjyhe7ky"], "files": [],
 "messages": [{"id": "wdmf2bz6", "sender": "Dad", "you": false,
               "text": "[photo] Photos from the beach yesterday", "image": "bjyhe7ky",
               "reactions": [{"key": "❤️", "label": "❤", "you": true, "who": ["You", "Mum"]}]}],
 "react_choices": [{"key": "👍", "label": "(thumbs up)"}, {"key": "❤️", "label": "❤"}],
 "html": "<div class=\"day\">Today</div><div class=\"msg\">…</div>"}
```

A message's `reactions` (left out when there are none) groups them by emoji, in the order
they came: `key` is Beeper's own (send it back to take yours away), `label` is it for showing
(a name without `emoji=1`), `who` names the people, `You` first, and `you` says whether one of
them is you. `react_choices` are the reactions to offer first (WhatsApp's six).

The HTML uses these classes (styled by `beeper_threadview.lua`): `day`, `msg`, `me`
(your own), `pending` (sent, not yet confirmed by the network), `sender`, `quote` (the
message a reply answers), `att`, `img`, `file`, `fileinfo`, `react`, `more`, `note`. Links:

- `bk:older`: load earlier messages (`older` cursor)
- `bk:msg:<id>`: a message's name and time, and its reactions line; the plugin offers
  reactions, Reply to this, and who reacted. Each message starts with this link, so a
  hold anywhere in a message goes to the nearest one above it
- `bk:img:<id>`: an image; `<img src="bkimg:<id>">` is swapped by the device for its
  downloaded copy (`GET /v1/img/<id>`)
- `bk:file:<id>`: a PDF (`GET /v1/file/<id>`), drawn as a box with its name, then
  `PDF, 177 KB · tap to open`. `files` lists the ids in the page. Other files stay a line of
  text (`[file: notes.docx, 12 KB]`)

`first_unread` is the first message from others that was unread when the chat was
opened, so the device can open on that page.

### `GET /v1/chats/<id>/wait?v=<v>&timeout=0&read=1`

The chat (as above) plus `changed`. With `read=1`, a change also marks the chat read
(the device has it on screen).

### `POST /v1/chats/<id>/send`

`{"text": "...", "reply_to": "<message id>"?, "client_msg_id": "<unique per tap>"}`

Returns the chat as it is after sending. Beeper lists a message once the network
confirms it; until then (up to 2 minutes) it shows at the end as `You · sending…`.
A retry with the same `client_msg_id` within 10 minutes isn't sent again.

### `POST /v1/chats/<id>/react`

`{"message": "<message id>", "key": "👍", "remove": true?}`

Adds your reaction to a message, or with `remove`, takes it back. Returns the chat as it is
after. Beeper lists the change once the network has it; until then (up to 2 minutes) the
chat shows it as done. Networks that allow one reaction each (WhatsApp, Signal) replace
your earlier one.

### `POST /v1/chats/<id>/read` · `/unread` · `/archive` · `/unarchive`

`{"ok": true, "v": 8}`. The list reflects the change at once.

### `GET /v1/ring?after=0&timeout=0`

Dictation from a Pebble Index 01 ring, passed on from the Index ring service (`RING_URL`;
404 when it isn't set, 503 when it isn't answering). The chat list's `ring` is `true`
when it's set. Asking claims the notes for KO Beeper, so T3 KOde won't get them too.

```json
{"events": [{"n": 1765400000123, "kind": "text", "text": "See you at six"},
            {"n": 1765400000124, "kind": "send", "steer": true}], "last": 1765400000124}
```

`kind`: `text` (words to add), `send` (send what's there), `clear` ("scratch that"), or
`test` (the Pebble app's test button). Pass `last` as `after` next time.

### `GET /v1/img/<id>?w=1072`

The image, at most `w` pixels wide, grayscale JPEG (with Pillow or ImageMagick on the
bridge; otherwise the original). Cached on disk. Only images in a chat the device has
opened since the bridge started are known.

### `GET /v1/file/<id>`

The PDF as Beeper has it (`application/pdf`), for the device to draw with KOReader's MuPDF.
Only PDFs in a chat the device has opened since the bridge started are known; 415 when
what Beeper serves isn't a PDF after all. Not cached on the bridge: the device keeps the
20 it opened last.

### Updates: `GET /v1/update`, `POST /v1/update`, `GET /v1/plugin`, `GET /v1/plugin/files/<name>`

As in T3 KOde. The chat list carries `update`:

```json
{"bridge": "0.1.1", "plugin": "0.1.1", "release": "0.1.2", "self_update": true, "status": "idle"}
```

`release` is a newer release tag, or null. With `self_update` false, `manual` says why the
bridge can't update itself. `status` is `idle`, `updating`, `restarting` or `failed` (with
`message`). `POST /v1/update {"action": "update"}` starts an update (`"check"` checks now).
`GET /v1/plugin` lists the plugin's files with sizes and SHA-256; the device downloads each
from `/v1/plugin/files/<name>`, checks it, and swaps the plugin folder.
