"""Run the bridge: python3 -m beeperbridge [--env PATH] [--demo]  (from the bridge/ directory)

Or install the plugin onto an e-reader: python3 -m beeperbridge install-plugin <drive>
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .beeper import BeeperClient
from .config import REPO, Config, is_loopback, load_dotenv
from .core import Bridge
from .server import serve


def main() -> None:
    if sys.argv[1:2] == ["install-plugin"]:
        from .install import main as install_main
        raise SystemExit(install_main(sys.argv[2:]))
    ap = argparse.ArgumentParser(prog="beeperbridge", epilog="Also: beeperbridge install-plugin --help")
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
        bridge = Bridge(DemoBeeper(), poll=3)
        label = "demo (made-up chats)"
    else:
        cfg = Config.from_env()
        host, port, token = cfg.host, cfg.port, cfg.device_token
        bridge = Bridge(BeeperClient(cfg.beeper_url, cfg.beeper_token), poll=cfg.poll, state_dir=cfg.state_dir)
        label = f"Beeper at {cfg.beeper_url}: {bridge.check()}"
    bridge.start()
    httpd = serve(bridge, host, port, token)
    logging.info("listening on http://%s:%d; %s", host, port, label)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
        httpd.server_close()


if __name__ == "__main__":
    main()
