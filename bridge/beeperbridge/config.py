"""Bridge configuration, read from environment variables (optionally via a .env file)."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def load_dotenv(path: Path) -> None:
    """Minimal KEY=VALUE loader. Real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Config:
    beeper_url: str
    beeper_token: str
    host: str = "127.0.0.1"
    port: int = 8788  # T3 KOde's bridge has 8787
    # Token the device sends to the bridge. Required unless the bridge only listens on loopback.
    device_token: str = ""
    # Seconds between checks of Beeper's chat list.
    poll: float = 10.0
    state_dir: Path = REPO / "state"
    # Look for new KOBeeper releases on the checkout's git remote about once a day.
    update_check: bool = True
    # The Index ring service (index-ring) on this machine, whose GET
    # /v1/ring has dictation from a Pebble Index 01 ring. Off when empty.
    ring_url: str = ""

    @classmethod
    def from_env(cls) -> "Config":
        env = os.environ
        token = env.get("BEEPER_TOKEN", "").strip()
        if not token:
            raise SystemExit("BEEPER_TOKEN is not set. In Beeper Desktop: Settings → Integrations → "
                             "Approved connections → +. See .env.example.")
        cfg = cls(
            beeper_url=env.get("BEEPER_URL", "http://127.0.0.1:23373").rstrip("/"),
            beeper_token=token,
            host=env.get("BRIDGE_HOST", "127.0.0.1"),
            port=int(env.get("BRIDGE_PORT", "8788")),
            device_token=env.get("BRIDGE_TOKEN", ""),
            poll=float(env.get("POLL", "10")),
            state_dir=Path(env.get("STATE_DIR", "") or REPO / "state"),
            update_check=env.get("UPDATE_CHECK", "1").strip().lower() not in ("0", "false", "off", "no"),
            ring_url=env.get("RING_URL", "").strip().rstrip("/"),
        )
        if not cfg.device_token and not is_loopback(cfg.host):
            raise SystemExit(f"BRIDGE_HOST={cfg.host} is reachable from other machines; set BRIDGE_TOKEN too.")
        host = cfg.beeper_url.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
        if not is_loopback(host):
            # Allowed (Beeper on another machine over Tailscale), but worth a word: that needs
            # Beeper's Remote Access, which listens on every interface.
            import logging
            logging.getLogger("beeperbridge").warning(
                "BEEPER_URL %s isn't on this machine; Beeper's Remote Access exposes it on every "
                "network interface", cfg.beeper_url)
        return cfg
