"""Install the plugin onto a connected e-reader:

    python3 -m beeperbridge install-plugin /media/$USER/KOBOeReader [--url URL]

or onto one reachable over SSH (KOReader's own SSH server, or the device's):

    python3 -m beeperbridge install-plugin --ssh root@kobo [--port 2222]

Finds KOReader's folder on the device (or takes it directly), copies plugin/beeper.koplugin
into its plugins folder, and writes the bridge address and token from .env into
settings/beeper.lua, so nothing has to be typed on the e-reader.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import REPO, load_dotenv

PLUGIN = REPO / "plugin" / "beeper.koplugin"
# Where KOReader lives, relative to the device's root: Kobo, Kindle, PocketBook.
# "." covers being given KOReader's folder itself (or a desktop KOReader's settings folder).
LAYOUTS = (".", ".adds/koreader", "koreader", "applications/koreader")


class InstallError(Exception):
    pass


def find_koreader(root: Path) -> Path:
    for rel in LAYOUTS:
        d = (root / rel).resolve()
        if (d / "plugins").is_dir():
            return d
    tried = ", ".join(str(root / rel) for rel in LAYOUTS)
    raise InstallError(f"No KOReader folder (one with a plugins folder) found. Looked in: {tried}")


def bridge_url(env: dict[str, str]) -> str:
    host = env.get("BRIDGE_HOST", "127.0.0.1")
    port = env.get("BRIDGE_PORT", "8788")
    try:
        ip = ipaddress.ip_address(host)
        local_only = ip.is_loopback or ip.is_unspecified
    except ValueError:
        local_only = host == "localhost"
    if local_only:
        raise InstallError(
            f"BRIDGE_HOST={host} isn't an address the e-reader can reach. Pass --url with one "
            "that is, e.g. --url http://192.168.1.20:8788 (or your tunnel's https:// address).")
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{port}"


def lua_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def write_settings(path: Path, values: dict[str, str]) -> None:
    """Set keys in a KOReader settings file, keeping whatever else it holds."""
    lines = {k: f"    [{lua_string(k)}] = {lua_string(v)}," for k, v in values.items()}
    text = path.read_text() if path.exists() else ""
    if not re.search(r"^return\s*\{", text, re.M):
        text = "return {\n}\n"
    for key, line in lines.items():
        pattern = re.compile(rf"^\s*\[{re.escape(lua_string(key))}\]\s*=.*,\s*$", re.M)
        if pattern.search(text):
            text = pattern.sub(lambda _m: line, text, count=1)
        else:
            text = re.sub(r"^return\s*\{[ \t]*\n?", lambda m: "return {\n" + line + "\n", text,
                          count=1, flags=re.M)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def install(target: Path, url: str, token: str, plugin: Path = PLUGIN) -> tuple[Path, Path]:
    """Copy the plugin and write its settings. Returns (plugin folder, settings file)."""
    if not (plugin / "_meta.lua").exists():
        raise InstallError(f"Plugin not found at {plugin}")
    ko = find_koreader(target)
    dest = ko / "plugins" / plugin.name
    if dest.exists():
        meta = dest / "_meta.lua"
        if not (meta.exists() and re.search(r'name\s*=\s*"beeper"', meta.read_text())):
            raise InstallError(f"{dest} exists and isn't this plugin; not replacing it.")
        shutil.rmtree(dest)
    shutil.copytree(plugin, dest, ignore=shutil.ignore_patterns("__pycache__", "*.part"))
    settings = ko / "settings" / "beeper.lua"
    write_settings(settings, {"bridge_url": url, "bridge_token": token})
    return dest, settings


# Where KOReader lives on devices, for installs over SSH: Kobo, Kindle, PocketBook.
SSH_LAYOUTS = ("/mnt/onboard/.adds/koreader", "/mnt/us/koreader", "/mnt/ext1/applications/koreader")


def _ssh(ssh: list[str], command: str, data: bytes | None = None) -> str:
    try:
        out = subprocess.run([*ssh, command], input=data, capture_output=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError(f"ssh failed: {e}") from None
    if out.returncode != 0:
        detail = out.stderr.decode(errors="replace").strip().splitlines()
        raise InstallError(f"ssh failed: {detail[-1] if detail else out.returncode}")
    return out.stdout.decode(errors="replace")


def install_ssh(host: str, url: str, token: str, port: int | None = None, koreader: str | None = None,
                ssh_command: str = "ssh", plugin: Path = PLUGIN) -> tuple[str, str]:
    """Like install(), onto a device over SSH. Returns (plugin folder, settings file) there."""
    ssh = [ssh_command, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if port:
        ssh += ["-p", str(port)]
    ssh.append(host)
    candidates = [koreader] if koreader else list(SSH_LAYOUTS)
    found = _ssh(ssh, "for d in " + " ".join(shlex.quote(c) for c in candidates)
                 + '; do [ -d "$d/plugins" ] && echo "$d" && break; done').strip()
    if not found:
        raise InstallError(f"No KOReader folder on {host}. Looked in: {', '.join(candidates)}. "
                           "Pass --koreader with the folder that holds KOReader's plugins folder.")
    ko = shlex.quote(found)
    name = plugin.name
    meta = _ssh(ssh, f"cat {ko}/plugins/{name}/_meta.lua 2>/dev/null || true")
    if meta.strip() and not re.search(r'name\s*=\s*"beeper"', meta):
        raise InstallError(f"{found}/plugins/{name} exists and isn't this plugin; not replacing it.")
    old_settings = _ssh(ssh, f"cat {ko}/settings/beeper.lua 2>/dev/null || true")
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "koreader"
        (local / "plugins").mkdir(parents=True)
        if old_settings.strip():
            (local / "settings").mkdir()
            (local / "settings" / "beeper.lua").write_text(old_settings)
        install(local, url, token, plugin)
        tar = subprocess.run(["tar", "-C", str(local), "-cf", "-", f"plugins/{name}", "settings/beeper.lua"],
                             capture_output=True, check=True).stdout
    _ssh(ssh, f"rm -rf {ko}/plugins/{name} && mkdir -p {ko}/settings && tar -C {ko} -xf - && sync", tar)
    return f"{found}/plugins/{name}", f"{found}/settings/beeper.lua"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="beeperbridge install-plugin",
        description="Copy the plugin onto a connected e-reader and set its bridge address and token.")
    ap.add_argument("target", type=Path, nargs="?",
                    help="the e-reader's drive (e.g. /media/$USER/KOBOeReader, /Volumes/KOBOeReader) "
                         "or its KOReader folder")
    ap.add_argument("--ssh", metavar="USER@HOST",
                    help="install over SSH instead (e.g. root@kobo); KOReader's own SSH server is on "
                         "port 2222 (Settings → Network → SSH server)")
    ap.add_argument("--port", type=int, help="SSH port (default: 22)")
    ap.add_argument("--koreader", help="KOReader's folder on the device, if not a usual place")
    ap.add_argument("--url", help="bridge address for the e-reader (default: from BRIDGE_HOST and "
                                  "BRIDGE_PORT); use this for a tunnel's https:// address")
    ap.add_argument("--env", type=Path, default=REPO / ".env",
                    help="dotenv file to read (default: .env at the repo root)")
    args = ap.parse_args(argv)
    if bool(args.target) == bool(args.ssh):
        ap.error("give the e-reader's drive, or --ssh USER@HOST")
    load_dotenv(args.env)
    try:
        url = (args.url or bridge_url(dict(os.environ))).rstrip("/")
        token = os.environ.get("BRIDGE_TOKEN", "")
        if args.ssh:
            dest, settings = install_ssh(args.ssh, url, token, port=args.port, koreader=args.koreader)
        else:
            dest, settings = install(args.target, url, token)
    except InstallError as e:
        print(f"install-plugin: {e}")
        return 1
    print(f"Copied the plugin to {dest}")
    print(f"Wrote {settings}: bridge address {url}, " + ("with your BRIDGE_TOKEN" if token else "no token"))
    print(("Restart KOReader" if args.ssh else "Eject the e-reader and restart KOReader")
          + " (or, if KOBeeper was already installed, choose Reload KOBeeper).")
    return 0
