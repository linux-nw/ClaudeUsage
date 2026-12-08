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

The app has two data sources and shows the newest values of both:

- **Usage endpoint.** Every 2 minutes the app asks the same endpoint that Claude Code's `/usage` command uses, with the login token Claude Code keeps in `~/.claude/.credentials.json`. This also counts usage from claude.ai and the mobile and desktop apps. The token is valid for about 8 hours after Claude Code last ran. The app never refreshes it itself, because that would log Claude Code out.
- **Status line of Claude Code**, an official Claude Code feature. Claude Code passes your rate-limit percentages and reset times (`rate_limits.five_hour` / `seven_day`) to a local script, `claude_statusline.py`, whenever it answers. This is the fallback while the token is expired.

Both write to `~/.claude_tray_usage.json`, and the tray shows that file. When the endpoint fails, the tooltip says why.

- Limits are only included for Claude Pro/Max plans.
- After a reset time has passed the tray shows 0 % until one of the sources reports new data.

Already have your own status line? Call `claude_statusline.py` from inside your script (pipe the same stdin to it), or run `python install_statusline.py --force` to replace yours.

Remove the status line again: `python install_statusline.py --uninstall`.

Manual: `pip install pystray Pillow`, then `run.bat` (or `debug_run.bat` with a visible console).

---

## Repo structure

```
claude_tray.py          the tray app (usage endpoint, reads the local file)
claude_statusline.py    status line hook, called by Claude Code
install_statusline.py   registers or removes the hook in settings.json
requirements.txt        Python dependencies
start.bat               starts and installs if needed
run.bat                 starts without installing
debug_run.bat           starts with a console
```

---

## Privacy

No login of its own, no cookies, no browser automation, no telemetry. The only network request is the usage call to `api.anthropic.com` described above. It sends the Claude Code token only there, the same way Claude Code does. `~/.claude_tray_usage.json` only contains percentages and reset times. Settings are stored in `~/.claude_tray_settings.json`.

---

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Personal and non-commercial use is free. For commercial use, please get in touch.
