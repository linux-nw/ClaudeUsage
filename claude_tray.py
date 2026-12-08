#!/usr/bin/env python3
"""Claude Usage Tray

Shows the session limit (5h) and the reset countdown as tray icons.

Data sources, both end up in ~/.claude_tray_usage.json:
1. The usage endpoint behind Claude Code's /usage, asked with the login token
   Claude Code keeps in ~/.claude/.credentials.json. This also sees usage
   from claude.ai and the apps.
2. The official Claude Code status line (claude_statusline.py), which writes
   rate_limits.five_hour / seven_day whenever Claude Code answers. This is
   the fallback while the token is expired or the endpoint fails.
"""

import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from claude_statusline import save_usage

_CRASH_PATH = str(Path.home() / ".claude_tray_crash.txt")

def _show_error(title: str, msg: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, msg, title, 0x10)
    except Exception:
        pass
    try:
        with open(_CRASH_PATH, "w", encoding="utf-8") as _f:
            _f.write(f"{title}\n\n{msg}\n")
    except Exception:
        pass

try:
    import pystray
    from PIL import Image, ImageDraw, ImageFont
except ImportError as _e:
    _show_error(
        "Claude Usage - Import-Fehler",
        f"Fehlende Bibliothek: {_e}\n\nBitte start.bat erneut ausfuehren.",
    )
    sys.exit(1)

SETTINGS_PATH = str(Path.home() / ".claude_tray_settings.json")
USAGE_FILE    = str(Path.home() / ".claude_tray_usage.json")
CREDENTIALS   = Path.home() / ".claude" / ".credentials.json"
USAGE_API     = "https://api.anthropic.com/api/oauth/usage"
DEBUG_PATH    = str(Path.home() / ".claude_tray_debug.txt")
USAGE_URL     = "https://claude.ai/settings/usage"
APP_NAME      = "Claude Usage"
APP_NAME_RESET = "Claude Reset"
def _tray_icon_size() -> int:
    """Echte Tray-Icongroesse (DPI-bewusst), damit Windows nicht unscharf skaliert."""
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        n = int(ctypes.windll.user32.GetSystemMetrics(49))  # SM_CXSMICON
        if 16 <= n <= 64:
            return n
    except Exception:
        pass
    return 32

ICON_SIZE = _tray_icon_size()
REFRESH_SEC   = 120  # usage moves slowly; keeps the endpoint calls rare

DEFAULTS = {
    "weekly_pct":  None,
    "session_pct": None,
    "session_reset_at": None,
    "last_fetched": None,
    "last_error":  None,
}

# Graceful on non-Windows (WSL testing, etc.)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ---------------------------------------------------------------------------
# Autostart (HKCU Run) + Einzelinstanz

_RUN_KEY  = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "ClaudeUsageTray"
_MUTEX    = None

def _autostart_cmd() -> str:
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        w = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(w):
            exe = w
    return f'"{exe}" "{Path(__file__).resolve()}"'

def autostart_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
            val, _ = winreg.QueryValueEx(k, _RUN_NAME)
        return bool(val)
    except Exception:
        return False

def set_autostart(on: bool) -> None:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, _RUN_NAME, 0, winreg.REG_SZ, _autostart_cmd())
            else:
                try:
                    winreg.DeleteValue(k, _RUN_NAME)
                except FileNotFoundError:
                    pass
    except Exception:
        pass

def _single_instance() -> bool:
    global _MUTEX
    try:
        import ctypes
        _MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\ClaudeUsageTray")
        return ctypes.windll.kernel32.GetLastError() != 183
    except Exception:
        return True


# ---------------------------------------------------------------------------
# Settings / config

def load_settings():
    try:
        with open(SETTINGS_PATH) as f:
            return {**DEFAULTS, **json.load(f)}
    except (FileNotFoundError, json.JSONDecodeError):
        return dict(DEFAULTS)

def save_settings(s):
    with open(SETTINGS_PATH, "w") as f:
        json.dump(s, f, indent=2)


# ---------------------------------------------------------------------------
# Data sources: usage endpoint and the local file written by claude_statusline.py

def fetch_api_usage() -> dict:
    """Asks the usage endpoint. Returns the usage file format, raises on failure."""
    try:
        with open(CREDENTIALS, encoding="utf-8") as f:
            oauth = json.load(f)["claudeAiOauth"]
    except (OSError, ValueError, KeyError):
        raise RuntimeError("kein Claude-Code-Login gefunden")
    # Refreshing the token here would rotate Claude Code's refresh token and log
    # Claude Code out, so an expired token simply waits for the next Claude Code start.
    if oauth.get("expiresAt", 0) / 1000 <= time.time():
        raise RuntimeError("Token abgelaufen, Claude Code einmal starten")

    req = urllib.request.Request(USAGE_API, headers={
        "Authorization":  f"Bearer {oauth['accessToken']}",
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent":     "claude-usage-tray",
    })
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = json.load(r)
    five = raw.get("five_hour") or {}
    week = raw.get("seven_day") or {}
    return {
        "session_pct":      five.get("utilization"),
        "session_reset_at": five.get("resets_at"),
        "weekly_pct":       week.get("utilization"),
        "weekly_reset_at":  week.get("resets_at"),
        "updated_at":       datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _window_value(pct, reset_iso):
    """Returns (pct, reset_iso). After a reset the window is empty (0 %)."""
    if pct is None:
        return None, reset_iso
    if reset_iso:
        try:
            if datetime.fromisoformat(reset_iso) <= datetime.now(timezone.utc):
                return 0, None
        except ValueError:
            pass
    return pct, reset_iso


def read_usage() -> dict:
    """Reads the status line cache. Raises on missing/broken data."""
    try:
        with open(USAGE_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise RuntimeError("Noch keine Daten - Claude Code starten und einmal etwas schreiben")
    except json.JSONDecodeError:
        raise RuntimeError("Usage-Datei unlesbar")

    sp, s_reset = _window_value(raw.get("session_pct"), raw.get("session_reset_at"))
    wp, _       = _window_value(raw.get("weekly_pct"),  raw.get("weekly_reset_at"))
    if sp is None and wp is None:
        raise RuntimeError("Claude Code liefert keine Limits (nur Pro/Max, nach der 1. Antwort)")

    return {
        "session_pct":      None if sp is None else int(round(sp)),
        "weekly_pct":       None if wp is None else int(round(wp)),
        "session_reset_at": s_reset,
        "updated_at":       raw.get("updated_at"),
    }


# ---------------------------------------------------------------------------
# Icon rendering

WHITE  = (255, 255, 255)
BLACK  = (0, 0, 0)
RED    = (220, 60, 60)
BLUE   = (30, 90, 200)

def _load_font(size):
    for path in [r"C:\Windows\Fonts\arialbd.ttf",
                 r"C:\Windows\Fonts\arial.ttf",
                 r"C:\Windows\Fonts\segoeui.ttf"]:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()

_FONT_CACHE: dict = {}

def _font(size: int):
    if size not in _FONT_CACHE:
        _FONT_CACHE[size] = _load_font(size)
    return _FONT_CACHE[size]

def _text_centered(draw, cx, cy, text, fill, font):
    """Draw text centered at (cx, cy); compatible with TrueType and bitmap fonts."""
    try:
        draw.text((cx, cy), text, fill=fill, font=font, anchor="mm")
    except (ValueError, TypeError):
        try:
            bb = draw.textbbox((0, 0), text, font=font)
            w, h = bb[2] - bb[0], bb[3] - bb[1]
            draw.text((cx - w // 2, cy - h // 2 - bb[1]), text, fill=fill, font=font)
        except Exception:
            draw.text((max(0, cx - len(text) * 4), max(0, cy - 8)), text, fill=fill, font=font)


def _text_two_lines(draw, cx, cy, top, bottom, fill, font, gap=2):
    """Draw two centered lines stacked vertically around (cx, cy)."""
    try:
        bb = draw.textbbox((0, 0), top, font=font)
        line_h = bb[3] - bb[1]
    except Exception:
        line_h = 20
    offset = line_h // 2 + gap
    _text_centered(draw, cx, cy - offset, top, fill, font)
    _text_centered(draw, cx, cy + offset, bottom, fill, font)


_GLYPHS = {
    "0": ["01110","10001","10001","10001","10001","10001","10001","10001","01110"],
    "1": ["00100","01100","00100","00100","00100","00100","00100","00100","01110"],
    "2": ["01110","10001","00001","00001","00010","00100","01000","10000","11111"],
    "3": ["11110","00001","00001","00001","01110","00001","00001","00001","11110"],
    "4": ["00010","00110","01010","10010","10010","11111","00010","00010","00010"],
    "5": ["11111","10000","10000","11110","00001","00001","00001","10001","01110"],
    "6": ["01110","10000","10000","11110","10001","10001","10001","10001","01110"],
    "7": ["11111","00001","00001","00010","00100","00100","01000","01000","01000"],
    "8": ["01110","10001","10001","10001","01110","10001","10001","10001","01110"],
    "9": ["01110","10001","10001","10001","01111","00001","00001","00001","01110"],
    ".": ["0","0","0","0","0","0","0","0","1"],
    "?": ["01110","10001","00001","00010","00100","00100","00000","00100","00100"],
    "!": ["00100","00100","00100","00100","00100","00100","00000","00100","00100"],
}

SHOW_BAR = False   # True = zusaetzlich Fortschrittsbalken unter der Zahl

# (Kachel, Balken-Spur, Balken-Fuellung)
_PAL_GREEN   = ((4, 120, 87),  (6, 78, 59),    (167, 243, 208))
_PAL_AMBER   = ((180, 83, 9),  (120, 53, 15),  (253, 230, 138))
_PAL_RED     = ((190, 18, 60), (136, 19, 55),  (254, 205, 211))
_PAL_GRAY    = ((71, 85, 105), (51, 65, 85),   (203, 213, 225))
_PAL_MAGENTA = ((190, 24, 93), (131, 24, 67),  (251, 207, 232))


def _bold(g, ch):
    """Ziffern um ein Pixel nach rechts verdoppeln = 2px Strichstaerke (Punkt bleibt 1px)."""
    if ch == ".":
        return g
    out = []
    for row in g:
        r = ["0"] * (len(row) + 1)
        for i, c in enumerate(row):
            if c == "1":
                r[i] = "1"
                r[i + 1] = "1"
        out.append("".join(r))
    return out


def _state_palette(pct):
    if pct is None:
        return _PAL_GRAY
    if pct >= 85:
        return _PAL_RED
    if pct >= 60:
        return _PAL_AMBER
    return _PAL_GREEN


def _pixel_tile(pal, text, frac):
    """16x16-Raster ohne Kantenglaettung: Zahl oben, Balken unten.
    Wird auf andere Tray-Groessen pixelgenau hochgerechnet."""
    bg, track, fill = pal
    G = 16
    grid = [[bg] * G for _ in range(G)]
    for cx, cy in ((0, 0), (G - 1, 0), (0, G - 1), (G - 1, G - 1)):
        grid[cy][cx] = None

    glyphs = [_bold(_GLYPHS.get(ch, _GLYPHS["?"]), ch) for ch in text]
    xs, cur, prev = [], 0, None
    for ch, g in zip(text, glyphs):
        if prev is not None:
            gap = 1
            if ch == ".":
                gap = 1 if prev[-1][-1] == "1" else 0
            cur += gap
        xs.append(cur)
        cur += len(g[0])
        prev = g
    x0 = (G - cur) // 2
    top = 2 if SHOW_BAR else 3
    for g, gx in zip(glyphs, xs):
        for ry, row in enumerate(g):
            for rx, c in enumerate(row):
                if c == "1":
                    grid[top + ry][x0 + gx + rx] = WHITE

    if not SHOW_BAR:
        return grid
    bar_w = 12
    on = 0 if not frac or frac <= 0 else max(1, min(bar_w, int(round(bar_w * frac))))
    for i in range(bar_w):
        for yy in (12, 13):
            grid[yy][2 + i] = fill if i < on else track
    return grid


def _grid_to_image(grid):
    S = ICON_SIZE
    f = S / 16.0
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for y, row in enumerate(grid):
        for x, c in enumerate(row):
            if c is None:
                continue
            x0, x1 = int(round(x * f)), int(round((x + 1) * f)) - 1
            y0, y1 = int(round(y * f)), int(round((y + 1) * f)) - 1
            d.rectangle([x0, y0, max(x0, x1), max(y0, y1)], fill=c)
    return img


def _ss(S, painter, K=8):
    """Formen 8x gross zeichnen und glatt herunterrechnen (nie Text)."""
    B = S * K
    im = Image.new("RGBA", (B, B), (0, 0, 0, 0))
    painter(ImageDraw.Draw(im), B)
    return im.resize((S, S), Image.LANCZOS)


def _smooth_tile(pal, text, frac):
    """Ab ~24 px Tray-Groesse: echtes Pixelraster, Schrift ohne Glaettung (scharf)."""
    S = ICON_SIZE
    bg, track, fill = pal
    img = _ss(S, lambda d, B: d.rounded_rectangle([0, 0, B - 1, B - 1],
                                                  radius=int(B * 0.2), fill=bg))
    d = ImageDraw.Draw(img)
    try:
        d.fontmode = "1"
    except Exception:
        pass

    area = S * 0.74 if SHOW_BAR else S
    n_dig = sum(ch.isdigit() for ch in text) or 1
    wf = n_dig * 0.556 + (0.278 if "." in text else 0)
    size = int(round(min(0.9 * S / wf, 0.82 * S)))
    font = _font(size)
    try:
        bb  = d.textbbox((0, 0), text, font=font, anchor="ls")
        cap = d.textbbox((0, 0), "0", font=font, anchor="ls")
        x = int(round(S / 2 - (bb[0] + bb[2]) / 2))
        y = int(round(area / 2 + (-cap[1]) / 2))
        d.text((x, y), text, fill=WHITE, font=font, anchor="ls")
    except Exception:
        _text_centered(d, S // 2, int(area // 2), text, WHITE, font)

    if SHOW_BAR:
        bh  = max(2, int(round(S * 0.12)))
        bx0 = int(round(S * 0.16))
        bx1 = int(round(S * 0.84))
        by0 = int(round(S * 0.80))
        d.rectangle([bx0, by0, bx1 - 1, by0 + bh - 1], fill=track)
        on = 0 if not frac or frac <= 0 else max(1, int(round((bx1 - bx0) * min(1.0, frac))))
        if on:
            d.rectangle([bx0, by0, bx0 + on - 1, by0 + bh - 1], fill=fill)
    return img


def _render_tile(pal, text, frac):
    if ICON_SIZE >= 24:
        return _smooth_tile(pal, text, frac)
    return _grid_to_image(_pixel_tile(pal, text, frac))


_GLYPHS["h"] = ["10000","10000","10000","10110","11001","10001","10001","10001","10001"]
_GLYPHS["m"] = ["00000","00000","00000","11010","10101","10101","10101","10101","10101"]

# key: (gefuellt, leer)
_FILL = {
    "green":   ((22, 190, 90),   (18, 100, 62)),
    "amber":   ((245, 140, 10),  (130, 78, 14)),
    "red":     ((240, 64, 80),   (135, 40, 52)),
    "magenta": ((236, 72, 160),  (130, 42, 95)),
    "gray":    ((110, 126, 150), (58, 70, 90)),
}


def _fill_key(pct):
    if pct is None:
        return "gray"
    if pct >= 85:
        return "red"
    if pct >= 60:
        return "amber"
    return "green"


def _smooth_fill(key, text, frac):
    """Kasten als Fortschrittsbalken: fuellt sich von unten, Zahl in der Mitte."""
    S = ICON_SIZE
    bright, dark = _FILL[key]
    B = S * 8
    rad = int(B * 0.2)
    base = Image.new("RGBA", (B, B), (0, 0, 0, 0))
    bd = ImageDraw.Draw(base)
    bd.rounded_rectangle([0, 0, B - 1, B - 1], radius=rad, fill=dark)
    f = max(0.0, min(1.0, frac or 0))
    if f > 0:
        top = int(round(B * (1 - f)))
        layer = Image.new("RGBA", (B, B), (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle([0, 0, B - 1, B - 1], radius=rad, fill=bright)
        mask = Image.new("L", (B, B), 0)
        ImageDraw.Draw(mask).rectangle([0, top, B - 1, B - 1], fill=255)
        base.paste(layer, (0, 0), mask)
    bd.rounded_rectangle([0, 0, B - 1, B - 1], radius=rad, outline=bright,
                         width=max(8, int(B * 0.07)))
    img = base.resize((S, S), Image.LANCZOS)

    d = ImageDraw.Draw(img)
    try:
        d.fontmode = "1"
    except Exception:
        pass
    wref = d.textlength(text, font=_font(100))
    size = int(round(min(0.82 * S, 0.84 * S * 100 / max(wref, 1))))
    font = _font(size)
    try:
        bb = d.textbbox((0, 0), text, font=font, anchor="ls")
        x = int(round(S / 2 - (bb[0] + bb[2]) / 2))
        y = int(round(S / 2 + size * 0.716 / 2))
        d.text((x, y), text, fill=WHITE, font=font, anchor="ls")
    except Exception:
        _text_centered(d, S // 2, S // 2, text, WHITE, font)
    return img


def _pixel_fill(key, text, frac):
    """Notloesung fuer 16-px-Tray: Pixelraster, Kasten fuellt sich von unten."""
    bright, dark = _FILL[key]
    if len(text) > 2 and text[-1] in "hm":
        text = text[:-1]
    grid = _pixel_tile((dark, dark, bright), text, 0)
    rows = int(round(16 * max(0.0, min(1.0, frac or 0))))
    for y in range(16):
        for x in range(16):
            c = grid[y][x]
            if c is None or c == WHITE:
                continue
            edge = x in (0, 15) or y in (0, 15)
            grid[y][x] = bright if (edge or y >= 16 - rows) else dark
    return _grid_to_image(grid)


_ONE_NARROW = ["01", "11", "01", "01", "01", "01", "01", "01", "01"]
_DOT_BIG    = ["313", "121", "313"]   # Punkt: 1 weiss, 2 dunkelgrauer Kern, 3 weiche Ecke (Verlauf)
_H_NARROW   = ["1000", "1000", "1000", "1110", "1001", "1001", "1001", "1001", "1001"]
DOT_CORE    = (70, 70, 70)
DOT_SOFT    = 0.45                    # Ecken: Anteil Weiss ueber dem Hintergrund (0..1)


def _classic_glyphs(text):
    """Alter Pixelstil; nur wo es nicht passt, wird das Layout angepasst."""
    if text.startswith("."):                                   # .7h -> dicker Punkt, Ziffer, h (passt nur duenn)
        return [_DOT_BIG, _GLYPHS[text[1]], _H_NARROW]
    if len(text) == 3:                                         # 100 -> schmale 1, normale 0en
        return [_ONE_NARROW if c == "1" else _GLYPHS[c] for c in text]
    return [_bold(_GLYPHS[c], c) for c in text]


def _pixel_classic(key, text, frac):
    """16 px, scharf: fette Pixelziffern mit dunkler Kontur, heller Rand, Kasten fuellt sich von unten."""
    bright, dark = _FILL[key]
    rows = int(round(16 * max(0.0, min(1.0, frac or 0))))
    grid = [[None if (x in (0, 15) and y in (0, 15)) else
             (bright if (x in (0, 15) or y in (0, 15) or y >= 16 - rows) else dark)
             for x in range(16)] for y in range(16)]
    glyphs = _classic_glyphs(text)
    h = max(len(g) for g in glyphs)
    w = sum(len(g[0]) for g in glyphs) + len(glyphs) - 1
    x0, y0 = (16 - w) // 2, (16 - h) // 2 + (1 if h <= 9 else 0) - 1
    on, dots, soft = set(), set(), set()
    x = x0
    for g in glyphs:
        gy = y0 + h - len(g)
        for ry, row in enumerate(g):
            for rx, c in enumerate(row):
                if c == "1":
                    on.add((x + rx, gy + ry))
                elif c == "2":
                    dots.add((x + rx, gy + ry))
                elif c == "3":
                    soft.add((x + rx, gy + ry))
        x += len(g[0]) + 1
    deep = tuple(int(v * 0.5) for v in dark)
    for (px, py) in on:
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            X, Y = px + dx, py + dy
            if 1 <= X <= 14 and 1 <= Y <= 14 and (X, Y) not in on | dots | soft:
                grid[Y][X] = deep
    for (px, py) in on:
        if 0 <= px < 16 and 0 <= py < 16:
            grid[py][px] = WHITE
    for (px, py) in dots:
        grid[py][px] = DOT_CORE
    for (px, py) in soft:
        bg = grid[py][px]
        grid[py][px] = tuple(int(b + (255 - b) * DOT_SOFT) for b in bg[:3])
    return _grid_to_image(grid)


def _render_fill(key, text, frac):
    if ICON_SIZE >= 24:
        return _smooth_fill(key, text, frac)
    try:
        return _pixel_classic(key, text, frac)
    except KeyError:                                   # "!" / "?" -> altes Raster
        return _pixel_fill(key, text, frac)


def _reset_parts(reset_at_iso):
    """'2026-07-05T20:49:59+00:00' -> (hours, minutes) remaining until reset."""
    if not reset_at_iso:
        return None
    try:
        reset_dt = datetime.fromisoformat(reset_at_iso)
        now = datetime.now(timezone.utc)
        total_min = max(0, int((reset_dt - now).total_seconds() // 60))
        return divmod(total_min, 60)
    except Exception:
        return None


def make_icon(pct, error=False):
    """Session: Kasten fuellt sich mit dem Verbrauch, Zahl = Prozent."""
    if error:
        return _render_fill("red", "!", 1.0)
    if pct is None:
        return _render_fill("gray", "?", 0)
    return _render_fill(_fill_key(pct), str(min(int(pct), 100)), pct / 100.0)


def make_reset_icon(reset_at_iso, error=False, style="A"):
    """Reset: immer komplett pink. Ab 1 h ganze Stunden (4h), darunter Zehntelstunden (.7h)."""
    if error:
        return _render_fill("red", "!", 1.0)
    parts = _reset_parts(reset_at_iso)
    if parts is None:
        return _render_fill("gray", "?", 0)
    if parts[0] >= 1:
        txt = f"{min(parts[0], 9)}h"
    else:
        txt = f".{min(9, max(1, int(round(parts[1] / 6))))}h"
    return _render_fill("magenta", txt, 1.0)


# ---------------------------------------------------------------------------
# Tray app

class ClaudeUsageTray:
    def __init__(self):
        self.s          = load_settings()
        self.icon       = None
        self.icon_reset = None
        self._stop      = threading.Event()
        self._refresh   = threading.Event()
        self._api_error = None

    def _fetch(self):
        # The endpoint result goes through the usage file too, so a failed call
        # falls back to the newest known values from either source.
        try:
            save_usage(fetch_api_usage())
            self._api_error = None
        except Exception as e:
            self._api_error = str(e)
        try:
            data = read_usage()
        except Exception as e:
            self.s["last_error"] = str(e)
            save_settings(self.s)
            self._refresh_icon()
            return

        self.s.update({
            "weekly_pct":       data["weekly_pct"],
            "session_pct":      data["session_pct"],
            "session_reset_at": data["session_reset_at"],
            "last_fetched":     data.get("updated_at"),
            "last_error":       None,
        })
        save_settings(self.s)
        self._refresh_icon()

    def _refresh_icon(self):
        if not self.icon:
            return
        sp  = self.s.get("session_pct")
        err = bool(self.s.get("last_error"))

        self.icon.icon = make_icon(sp, error=err)

        api = f"\nAPI: {self._api_error}" if self._api_error else ""
        if err:
            title = f"Claude Usage — {self.s['last_error']}{api}"
        else:
            ts = (self.s.get("last_fetched") or "—")[:16].replace("T", " ")
            rp = _reset_parts(self.s.get("session_reset_at"))
            rs = f"\nReset in {rp[0]}h {rp[1]:02d}min" if rp else ""
            title = f"Session: {sp if sp is not None else '?'}%{rs}\nStand (UTC): {ts}{api}"
        # Windows tooltips hold 127 characters; pystray raises on longer ones.
        self.icon.title = title[:127]

        self._refresh_reset_icons()

    def _refresh_reset_icons(self):
        reset_at = self.s.get("session_reset_at")
        err      = bool(self.s.get("last_error")) and not reset_at
        parts    = _reset_parts(reset_at)
        title    = f"Session Reset in {parts[0]}h {parts[1]:02d}min" if parts else "Reset — keine Daten"

        if self.icon_reset:
            self.icon_reset.icon  = make_reset_icon(reset_at, error=err,
                                                    style="A")
            self.icon_reset.title = title

    def _on_refresh(self, *_):
        self._refresh.set()

    def _set_style(self, key):
        def _do(icon, item):
            self.s["reset_style"] = key
            save_settings(self.s)
            self._refresh_reset_icons()
        return _do

    _STYLES = (("A", "Reset A: Komma in Gelb (4,5)"),
               ("C", "Reset C: zwei Zeilen (4h / 30)"),
               ("D", "Reset D: halbe Stunden (4 und Halb)"))

    def _cycle_style(self, *_):
        keys = [k for k, _ in self._STYLES]
        cur = self.s.get("reset_style", "A")
        nxt = keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]
        self.s["reset_style"] = nxt
        save_settings(self.s)
        self._refresh_reset_icons()

    def _build_menu(self, reset=False):
        return pystray.Menu(
            pystray.MenuItem("Aktualisieren",  self._on_refresh, default=True),
            pystray.MenuItem("Claude oeffnen", self._on_open),
            pystray.MenuItem("Autostart",      self._on_autostart,
                             checked=lambda item: autostart_enabled()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Debug-Datei",      self._on_debug),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Beenden",          self._on_quit),
        )

    def _on_autostart(self, *_):
        set_autostart(not autostart_enabled())
        self.s["autostart_init"] = True
        save_settings(self.s)

    def _on_open(self, *_):
        subprocess.Popen(
            ["cmd", "/c", "start", USAGE_URL],
            creationflags=_NO_WINDOW,
        )

    def _on_debug(self, *_):
        if os.path.exists(DEBUG_PATH):
            subprocess.Popen(["notepad.exe", DEBUG_PATH], creationflags=_NO_WINDOW)

    def _on_quit(self, icon, item):
        self._stop.set()
        self._refresh.set()
        if self.icon:
            self.icon.stop()
        if self.icon_reset:
            self.icon_reset.stop()

    def _loop(self):
        """Background thread: reads the local usage file periodically."""
        while not self._stop.is_set():
            try:
                self._refresh.clear()
                self._fetch()
            except Exception:
                try:
                    with open(DEBUG_PATH, "a", encoding="utf-8") as _f:
                        _f.write(f"\n=== EXCEPTION {datetime.now().isoformat()} ===\n")
                        _f.write(traceback.format_exc())
                except Exception:
                    pass
            self._refresh.wait(timeout=REFRESH_SEC)

    def run(self):
        if not self.s.get("autostart_init"):
            set_autostart(True)
            self.s["autostart_init"] = True
            save_settings(self.s)
        _log("run: make_icon")
        img      = make_icon(self.s.get("session_pct"))
        reset_at = self.s.get("session_reset_at")
        img_reset = make_reset_icon(reset_at, style="A")
        _log("run: menu")
        menu       = self._build_menu(False)
        menu_reset = self._build_menu(True)
        _log("run: pystray.Icon()")
        self.icon      = pystray.Icon(APP_NAME, img, APP_NAME, menu)
        self.icon_reset = pystray.Icon(APP_NAME_RESET, img_reset, APP_NAME_RESET, menu_reset)
        _log("run: calling icon.run()")

        # Tray-Reihenfolge (links -> rechts): Session % | Reset (Dezimalstunden).
        # Windows setzt das ZULETZT registrierte Icon nach LINKS, also zuerst
        # Reset registrieren, danach Session.
        ready_reset = threading.Event()

        def _on_ready_reset(icon):
            icon.visible = True
            self._refresh_reset_icons()
            ready_reset.set()

        def _on_ready(icon):
            _log("_on_ready: setting visible")
            icon.visible = True
            _log("_on_ready: visible set, refreshing")
            self._refresh_icon()
            _log("_on_ready: done, starting loop")
            threading.Thread(target=self._loop, daemon=True).start()

        # 1. Reset — wird zuerst registriert -> landet rechts
        threading.Thread(
            target=self.icon_reset.run,
            kwargs={"setup": _on_ready_reset},
            daemon=True,
        ).start()
        ready_reset.wait(timeout=10)

        # 2. Session % — zuletzt registriert -> landet ganz links.
        #    Laeuft im Hauptthread und haelt den Prozess am Leben.
        self.icon.run(setup=_on_ready)
        _log("run: icon.run() returned")


_LOG_PATH = str(Path.home() / ".claude_tray_launch.log")

def _log(msg):
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat()} {msg}\n")
    except Exception:
        pass


if __name__ == "__main__":
    if not _single_instance():
        sys.exit(0)
    open(_LOG_PATH, "w").close()  # reset log each run
    _log("__main__: start")
    _log(f"tray icon size: {ICON_SIZE}px")
    try:
        ClaudeUsageTray().run()
        _log("__main__: run() returned normally")
    except Exception:
        msg = traceback.format_exc()
        _log(f"__main__: CRASH\n{msg}")
        _show_error("Claude Usage - Absturz", msg)
