#!/usr/bin/env bash
# First contact with a real Beeper Desktop: check the token, list a few chats, and show
# the shape of one chat's messages and attachments. Read-only: it sends nothing and
# marks nothing read.
#
#   contrib/spike.sh            (reads BEEPER_URL and BEEPER_TOKEN from .env)
#   contrib/spike.sh "Note to self"   (show that chat's messages)
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a
URL="${BEEPER_URL:-http://127.0.0.1:23373}"
: "${BEEPER_TOKEN:?set BEEPER_TOKEN in .env}"
WANT="${1:-}"

get() { curl -sS --fail-with-body -H "Authorization: Bearer $BEEPER_TOKEN" "$URL$1"; }

echo "== /v1/info"
get /v1/info | python3 -I -m json.tool | head -30
echo
echo "== /v1/chats (first 8)"
CHATS=$(get "/v1/chats?limit=8")
python3 -I - "$CHATS" <<'EOF'
import json, sys
body = json.loads(sys.argv[1])
for c in body["items"]:
    print(f'{c.get("network",""):12} {c.get("type",""):6} unread={c.get("unreadCount")} '
          f'archived={c.get("isArchived")} {c.get("title")!r}  id={c["id"]}')
print("keys:", sorted(body["items"][0].keys()) if body["items"] else "-")
EOF
CHAT_ID=$(python3 -I - "$CHATS" "$WANT" <<'EOF'
import json, sys
items = json.loads(sys.argv[1])["items"]
want = sys.argv[2]
pick = next((c for c in items if want and want.lower() in (c.get("title") or "").lower()), items[0] if items else None)
print(pick["id"] if pick else "")
EOF
)
[ -z "$CHAT_ID" ] && { echo "no chats"; exit 0; }
ENC=$(python3 -I -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$CHAT_ID")
echo
echo "== /v1/chats/$CHAT_ID/messages"
MSGS=$(get "/v1/chats/$ENC/messages")
python3 -I - "$MSGS" <<'EOF'
import json, sys
body = json.loads(sys.argv[1])
print("hasMore:", body.get("hasMore"), "| cursors:", body.get("oldestCursor"), body.get("newestCursor"))
items = body.get("items") or []
print("order: first", items[0].get("timestamp") if items else "-", "last", items[-1].get("timestamp") if items else "-")
for m in items[:12]:
    who = "me" if m.get("isSender") else m.get("senderName")
    print(f'{m.get("timestamp")} {m.get("type") or "":8} {who!r}: {(m.get("text") or "")[:60]!r}')
    for a in m.get("attachments") or []:
        print("    attachment:", {k: a.get(k) for k in ("type", "id", "srcURL", "mimeType", "posterImg")})
print("message keys:", sorted(items[0].keys()) if items else "-")
EOF
