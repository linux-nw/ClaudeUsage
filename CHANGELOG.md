# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## 1.1.0 - 2026-12-01

### Added

- Usage data from the official Claude Code status line (`claude_statusline.py`, registered by `install_statusline.py`).
- Autostart entry in the tray menu. The app only runs once.

### Changed

- The session icon fills with the usage and turns from green to amber to red. One magenta reset icon shows whole hours, or tenths of an hour below one hour.
- Icons are drawn at the real tray icon size of the display.
- `start.bat` installs only pystray and Pillow and registers the status line on first start.

### Removed

- claude.ai login, stored cookies and browser automation (Playwright), including the "Erneut einloggen" menu entry.
- `wheels/`, `setup.bat` and `pystray_test.py`.

### Fixed

- `start.bat` no longer reports a failed install right after a successful `pip install`.

## 1.0.0

- First version of the tray app (untagged).
