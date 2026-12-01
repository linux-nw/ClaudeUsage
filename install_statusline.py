#!/usr/bin/env python3
"""Registers claude_statusline.py as the Claude Code status line.

  python install_statusline.py              install (refuses to overwrite a foreign status line)
  python install_statusline.py --force      overwrite an existing status line (backup is made)
  python install_statusline.py --uninstall  remove it again

Also offers to delete the leftovers of the old claude.ai login (cookies, browser profile).
"""

import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "claude_statusline.py"
CONFIG_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
SETTINGS = CONFIG_DIR / "settings.json"

OLD_LOGIN_LEFTOVERS = [
    Path.home() / ".claude_tray_api.json",      # session cookie in plain text
    Path.home() / ".claude_tray_browser",       # logged-in browser profile
]


def command() -> str:
    # Forward slashes work on Windows and survive shell quoting.
    return f'"{Path(sys.executable).as_posix()}" "{SCRIPT.as_posix()}"'


def load() -> dict:
    if not SETTINGS.exists():
        return {}
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        sys.exit(f"{SETTINGS} is not valid JSON. Fix it first, nothing was changed.")
    if not isinstance(data, dict):
        sys.exit(f"{SETTINGS} has an unexpected format. Nothing was changed.")
    return data


def backup() -> None:
    if SETTINGS.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = SETTINGS.with_name(f"settings.json.bak-{stamp}")
        shutil.copy2(SETTINGS, target)
        print(f"Backup: {target}")


def save(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def is_ours(entry) -> bool:
    return isinstance(entry, dict) and "claude_statusline.py" in str(entry.get("command", ""))


def install(force: bool) -> None:
    data = load()
    current = data.get("statusLine")
    if current and not is_ours(current) and not force:
        print("You already have a status line configured:")
        print(f"  {json.dumps(current)}")
        print("Nothing changed. Run with --force to replace it (a backup is made),")
        print("or call claude_statusline.py from inside your own script.")
        sys.exit(1)
    backup()
    data["statusLine"] = {"type": "command", "command": command()}
    save(data)
    print(f"Status line installed in {SETTINGS}")
    print(f"  {data['statusLine']['command']}")
    print("Start Claude Code (new session) and send one message. The tray fills after the first answer.")


def uninstall() -> None:
    data = load()
    if is_ours(data.get("statusLine")):
        backup()
        del data["statusLine"]
        save(data)
        print("Status line removed.")
    else:
        print("Our status line is not installed. Nothing changed.")


def cleanup_old_login() -> None:
    found = [p for p in OLD_LOGIN_LEFTOVERS if p.exists()]
    if not found:
        return
    print("\nLeftovers of the old claude.ai login found:")
    for p in found:
        print(f"  {p}")
    if input("Delete them? [y/N] ").strip().lower() != "y":
        print("Kept. You can delete them by hand at any time.")
        return
    for p in found:
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            print(f"Deleted: {p}")
        except OSError as e:
            print(f"Could not delete {p}: {e}")


if __name__ == "__main__":
    args = set(sys.argv[1:])
    if "--uninstall" in args:
        uninstall()
    else:
        install(force="--force" in args)
        cleanup_old_login()
