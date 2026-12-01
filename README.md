# Claude Usage

**Status:** 🟢 Active

Small Windows tray app that shows your Claude session limit (5h) and the countdown to the reset as icons in the taskbar.

**Name:** The name says what it does: Claude usage at a glance.

---

## Usage

Requirements: Windows 10 or 11, Python 3.8 or newer, Claude Code.

1. Run `start.bat`. It installs the dependencies, registers the status line in `~/.claude/settings.json` (with a backup, and without overwriting a status line you already have) and starts the app in the background.
2. Open Claude Code and send a message. The icons fill after the first answer.
3. Right-click the tray icon: Refresh, Open Claude, Autostart, Debug file, Quit.

The app uses the **status line of Claude Code**, an official Claude Code feature. Claude Code passes your rate-limit percentages and reset times (`rate_limits.five_hour` / `seven_day`) to a local script, `claude_statusline.py`. That script writes them to `~/.claude_tray_usage.json`, and the tray app reads this file.

- Limits are only included for Claude Pro/Max plans and only after the first answer of a Claude Code session.
- The values update when Claude Code answers. Usage from other places (claude.ai chat, mobile) shows up with the next Claude Code answer.
- After a reset time has passed the tray shows 0 % until Claude Code reports new data.

Already have your own status line? Call `claude_statusline.py` from inside your script (pipe the same stdin to it), or run `python install_statusline.py --force` to replace yours.

Remove the status line again: `python install_statusline.py --uninstall`.

Manual: `pip install pystray Pillow`, then `run.bat` (or `debug_run.bat` with a visible console).

---

## Repo structure

```
claude_tray.py          the tray app (reads the local file)
claude_statusline.py    status line hook, called by Claude Code
install_statusline.py   registers or removes the hook in settings.json
requirements.txt        Python dependencies
start.bat               starts and installs if needed
run.bat                 starts without installing
debug_run.bat           starts with a console
```

---

## Privacy

No login, no cookies, no browser automation. The app never contacts claude.ai or api.anthropic.com, nothing is sent anywhere. It reads `~/.claude_tray_usage.json`, which only contains percentages and reset times. Settings are stored in `~/.claude_tray_settings.json`.

---

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Personal and non-commercial use is free. For commercial use, please get in touch.
