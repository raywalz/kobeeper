"""Run the bridge: python3 -m beeperbridge [--env PATH] [--demo]  (from the bridge/ directory)

Or install the plugin onto an e-reader: python3 -m beeperbridge install-plugin <drive>
Or go back to the version before the last update: python3 -m beeperbridge rollback
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from .beeper import BeeperClient
from .config import REPO, Config, is_loopback, load_dotenv
from .core import Bridge
from .server import serve
from .update import Updater, UpdateError, rollback


def main() -> None:
    if sys.argv[1:2] == ["install-plugin"]:
        from .install import main as install_main
        raise SystemExit(install_main(sys.argv[2:]))
    if sys.argv[1:2] == ["rollback"]:
        try:
            print(rollback())
        except UpdateError as e:
            raise SystemExit(f"rollback: {e}")
        return
    ap = argparse.ArgumentParser(prog="beeperbridge",
                                 epilog="Also: beeperbridge install-plugin --help, beeperbridge rollback")
    ap.add_argument("--env", type=Path, default=REPO / ".env",
                    help="dotenv file to read (default: .env at the repo root)")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--demo", action="store_true",
                    help="serve made-up chats without Beeper (BRIDGE_HOST, BRIDGE_PORT and "
                         "BRIDGE_TOKEN still apply)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv(args.env)
    if args.demo:
        from .demo import DemoBeeper
        host = os.environ.get("BRIDGE_HOST", "127.0.0.1")
        port = int(os.environ.get("BRIDGE_PORT", "8788"))
        token = os.environ.get("BRIDGE_TOKEN", "")
        if not token and not is_loopback(host):
            raise SystemExit(f"BRIDGE_HOST={host} is reachable from other machines; set BRIDGE_TOKEN too.")
        updater = Updater(enabled=os.environ.get("UPDATE_CHECK", "1").strip().lower()
                          not in ("0", "false", "off", "no"))
        bridge = Bridge(DemoBeeper(), poll=3, updater=updater)
        bridge.ring_url = os.environ.get("RING_URL", "").strip().rstrip("/")
        label = "demo (made-up chats)"
    else:
        cfg = Config.from_env()
        host, port, token = cfg.host, cfg.port, cfg.device_token
        bridge = Bridge(BeeperClient(cfg.beeper_url, cfg.beeper_token), poll=cfg.poll, state_dir=cfg.state_dir,
                        updater=Updater(enabled=cfg.update_check))
        bridge.ring_url = cfg.ring_url
        label = f"Beeper at {cfg.beeper_url}: {bridge.check()}"
    bridge.start()
    httpd = serve(bridge, host, port, token, restart=lambda: _restart(bridge))
    logging.info("listening on http://%s:%d; %s", host, port, label)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
        httpd.server_close()


def _restart(bridge: Bridge) -> None:
    """Run the updated code: replace this process with a fresh bridge, same arguments.
    The same process ID, so a service manager such as systemd doesn't notice."""
    time.sleep(1)  # let the reply that started the update reach the device
    bridge.close()
    logging.shutdown()
    os.chdir(REPO / "bridge")
    os.execv(sys.executable, [sys.executable, "-m", "beeperbridge", *sys.argv[1:]])


if __name__ == "__main__":
    main()
