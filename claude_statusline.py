#!/usr/bin/env python3
"""Status line hook for Claude Code (official feature, see the Claude Code docs).

Claude Code pipes a JSON document to this script on stdin. If you have a Pro or
Max plan it contains rate_limits.five_hour / seven_day. This script stores the
percentages and reset times in ~/.claude_tray_usage.json, which the tray app
reads. No network access, no credentials, no third-party packages.

It also prints a short line, which Claude Code shows as its status line.
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

USAGE_FILE = Path.home() / ".claude_tray_usage.json"


def _iso(epoch):
    try:
        return datetime.fromtimestamp(float(epoch), tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _load_old():
    try:
        with open(USAGE_FILE, encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_usage(data):
    # Atomic write, so the tray never reads a half-written file.
    fd, tmp = tempfile.mkstemp(dir=str(USAGE_FILE.parent), prefix=".claude_tray_usage.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, USAGE_FILE)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
    except json.JSONDecodeError:
        payload = {}

    limits = payload.get("rate_limits") if isinstance(payload, dict) else None
    limits = limits if isinstance(limits, dict) else {}
    five = limits.get("five_hour") if isinstance(limits.get("five_hour"), dict) else {}
    week = limits.get("seven_day") if isinstance(limits.get("seven_day"), dict) else {}

    sp = _num(five.get("used_percentage"))
    wp = _num(week.get("used_percentage"))

    # Claude Code drops a window after its reset time, so a missing window means
    # "nothing new". We keep the last known values and the tray handles the reset.
    if sp is not None or wp is not None:
        data = _load_old()
        if sp is not None:
            data["session_pct"] = sp
            data["session_reset_at"] = _iso(five.get("resets_at"))
        if wp is not None:
            data["weekly_pct"] = wp
            data["weekly_reset_at"] = _iso(week.get("resets_at"))
        data["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_usage(data)

    parts = []
    if sp is not None:
        parts.append(f"5h {sp:.0f}%")
    if wp is not None:
        parts.append(f"7d {wp:.0f}%")
    print(" | ".join(parts) if parts else "")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # A status line must never crash Claude Code's UI.
        print("")
