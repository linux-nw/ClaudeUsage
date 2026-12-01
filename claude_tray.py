#!/usr/bin/env python3
"""Claude Usage Tray
Login once (visible Edge window):
  -> captures internal API responses
  -> stores cookies + endpoint
After that: curl.exe calls the API directly.
Fallback: Playwright scrapes headless if curl fails.
"""

import json
import os
import re
import queue
import subprocess
import sys
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path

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
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError as _e:
    _show_error(
        "Claude Usage - Import-Fehler",
        f"Fehlende Bibliothek: {_e}\n\nBitte start.bat erneut ausfuehren.",
    )
    sys.exit(1)

BROWSER_DIR   = str(Path.home() / ".claude_tray_browser")
SETTINGS_PATH = str(Path.home() / ".claude_tray_settings.json")
API_CFG_PATH  = str(Path.home() / ".claude_tray_api.json")
DEBUG_PATH    = str(Path.home() / ".claude_tray_debug.txt")
LOGIN_URL     = "https://claude.ai/login"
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
REFRESH_SEC   = 60

DEFAULTS = {
    "weekly_pct":  None,
    "session_pct": None,
    "session_reset_at": None,
    "last_fetched": None,
    "last_error":  None,
}

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/136.0.0.0 Safari/537.36 Edg/136.0.0.0"
)
_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-infobars",
    "--no-first-run",
    "--no-default-browser-check",
]
_STEALTH = """
(() => {
    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
    delete navigator.__proto__.webdriver;
    window.chrome = {runtime: {}, loadTimes: () => {}, csi: () => {}, app: {}};
    Object.defineProperty(navigator, 'languages', {get: () => ['de-DE','de','en-US','en']});
})();
"""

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

def load_api_cfg():
    try:
        with open(API_CFG_PATH) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def save_api_cfg(cfg):
    with open(API_CFG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


# ---------------------------------------------------------------------------
# Debug helper

def _write_debug(requests=None, responses=None, org_uuid="", usage_endpoint="", extra=""):
    try:
        with open(DEBUG_PATH, "w", encoding="utf-8") as f:
            f.write(f"=== Debug {datetime.now().isoformat()} ===\n")
            f.write(f"org_uuid:       {org_uuid}\n")
            f.write(f"usage_endpoint: {usage_endpoint}\n")
            if extra:
                f.write(f"extra: {extra}\n")
            f.write("\n")
            if requests:
                f.write("=== Requests ===\n")
                for r in requests:
                    f.write(f"{r.get('method','GET')} {r['url']}\n")
                f.write("\n")
            if responses:
                f.write("=== Responses ===\n")
                for r in responses:
                    body = r.get("body", "")
                    if isinstance(body, (dict, list)):
                        body_str = json.dumps(body, indent=2, ensure_ascii=False)
                    else:
                        body_str = str(body)
                    f.write(f"\n[{r.get('status','?')}] {r['url']}\n")
                    f.write(body_str[:4000])
                    f.write("\n")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Browser context factory

def _make_ctx(pw, headless=False):
    return pw.chromium.launch_persistent_context(
        user_data_dir=BROWSER_DIR,
        channel="msedge",
        headless=headless,
        user_agent=_USER_AGENT,
        args=_LAUNCH_ARGS,
        viewport={"width": 980, "height": 700},
    )


# ---------------------------------------------------------------------------
# Login (once, visible window)

def do_login() -> bool:
    captured_requests  = []
    captured_responses = []

    with sync_playwright() as pw:
        ctx = _make_ctx(pw, headless=False)
        ctx.add_init_script(_STEALTH)
        page = ctx.new_page()

        def on_request(req):
            if "claude.ai" in req.url and "/api/" in req.url:
                captured_requests.append({"url": req.url, "method": req.method})

        def on_response(resp):
            if "claude.ai" in resp.url and "/api/" in resp.url:
                try:
                    captured_responses.append({
                        "url":    resp.url,
                        "status": resp.status,
                        "body":   resp.json(),
                    })
                except Exception:
                    try:
                        text = resp.text()
                        if text.strip():
                            captured_responses.append({
                                "url":    resp.url,
                                "status": resp.status,
                                "body":   text,
                            })
                    except Exception:
                        pass

        page.on("request",  on_request)
        page.on("response", on_response)

        try:
            page.goto(LOGIN_URL, wait_until="domcontentloaded")

            # Wait for user to finish login
            page.wait_for_function(
                "() => {"
                "  const h = window.location.href;"
                "  return h.includes('claude.ai')"
                "      && !h.includes('/login')"
                "      && !h.includes('/sign');"
                "}",
                timeout=600_000,
            )

            # Navigate to usage page — try multiple URL variants
            for try_url in (USAGE_URL, "https://claude.ai/settings", "https://claude.ai/new"):
                try:
                    page.goto(try_url, wait_until="networkidle", timeout=20_000)
                    page.wait_for_timeout(2000)
                    if any(kw in r["url"].lower()
                           for r in captured_requests
                           for kw in ("limit", "rate", "usage", "entitlement", "quota")):
                        break
                except Exception:
                    pass
            page.wait_for_timeout(2000)

            # Try clicking any refresh/reload button
            for sel in [
                'button[aria-label*="Refresh"]',
                'button[aria-label*="refresh"]',
                'button[aria-label*="aktualisieren"]',
                'button[aria-label*="Reload"]',
                '[data-testid*="refresh"]',
            ]:
                try:
                    page.click(sel, timeout=2000)
                    page.wait_for_timeout(2000)
                    break
                except Exception:
                    pass

            # Extract org_uuid from captured requests
            uuid_pat = re.compile(
                r"/api/organizations/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}"
                r"-[0-9a-f]{4}-[0-9a-f]{12})"
            )
            org_uuid = ""
            for req in captured_requests:
                m = uuid_pat.search(req["url"])
                if m:
                    org_uuid = m.group(1)
                    break

            # Get session cookies
            claude_cookies = [
                c for c in ctx.cookies() if "claude.ai" in c.get("domain", "")
            ]
            cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in claude_cookies)

            # Find best usage endpoint from actual responses
            usage_endpoint = _find_best_endpoint(captured_responses)
            if not usage_endpoint:
                for req in captured_requests:
                    if any(kw in req["url"].lower()
                           for kw in ("usage", "limit", "rate", "quota", "entitlement")):
                        usage_endpoint = req["url"]
                        break

            _write_debug(
                requests=captured_requests,
                responses=captured_responses,
                org_uuid=org_uuid,
                usage_endpoint=usage_endpoint,
            )

            save_api_cfg({
                "cookie_str":     cookie_str,
                "org_uuid":       org_uuid,
                "usage_endpoint": usage_endpoint,
                "saved_at":       datetime.now(timezone.utc).isoformat(),
            })
            return True

        except PWTimeout:
            return False
        finally:
            ctx.close()


_SKIP_ENDPOINT_KEYWORDS = ("conversation", "chat", "message_list", "projects", "artifacts")

def _find_best_endpoint(responses: list) -> str:
    for resp in responses:
        url = resp.get("url", "")
        if any(kw in url.lower() for kw in _SKIP_ENDPOINT_KEYWORDS):
            continue
        body = resp.get("body")
        body_str = json.dumps(body) if isinstance(body, (dict, list)) else str(body)
        parsed = _parse_json_or_text(body_str)
        if parsed.get("weekly_pct") is not None or parsed.get("session_pct") is not None:
            return url
    return ""


def api_cfg_valid() -> bool:
    return bool(load_api_cfg().get("cookie_str"))


# ---------------------------------------------------------------------------
# Fetch via curl.exe (no browser needed)

def _curl_get(url: str, cookie_str: str) -> str:
    cmd = [
        "curl.exe", "-s", "-L", "--compressed",
        "-H", f"Cookie: {cookie_str}",
        "-H", f"User-Agent: {_USER_AGENT}",
        "-H", "Accept: application/json, */*",
        "-H", "Referer: https://claude.ai/",
        url,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       timeout=20, creationflags=_NO_WINDOW)
    return r.stdout


_UUID_PAT = re.compile(
    r"/api/organizations/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)

def _resolve_org_uuid(cfg: dict) -> str:
    """Returns org UUID from config or extracts it from stored endpoint URL."""
    uuid = cfg.get("org_uuid", "")
    if uuid:
        return uuid
    m = _UUID_PAT.search(cfg.get("usage_endpoint", ""))
    return m.group(1) if m else ""


def _curl_candidates(cfg: dict) -> list:
    seen, result = set(), []

    def add(url):
        if url and url not in seen:
            seen.add(url)
            result.append(url)

    uuid = _resolve_org_uuid(cfg)
    if uuid:
        base = f"https://claude.ai/api/organizations/{uuid}"
        # /usage first — confirmed working, contains limits[].percent + utilization
        for path in ("/usage", "/rate_limits", "/usage_limits", "/limit_status",
                     "/entitlements", "/active_subscription", "/billing_info", "/limits"):
            add(f"{base}{path}")

    # Generic endpoints
    for path in ("/api/rate_limit_status", "/api/usage_status",
                 "/api/rate_limits", "/api/account"):
        add(f"https://claude.ai{path}")

    # Previously stored endpoint last (may be wrong like chat_conversations)
    ep = cfg.get("usage_endpoint", "")
    if ep and "conversation" not in ep and "chat" not in ep:
        add(ep)

    return result


def _fetch_usage_curl() -> dict:
    cfg        = load_api_cfg()
    cookie_str = cfg.get("cookie_str", "")
    if not cookie_str:
        raise Exception("No cookies - please log in")

    # Resolve org_uuid even if it was empty in saved config
    resolved_uuid = _resolve_org_uuid(cfg)
    if resolved_uuid and not cfg.get("org_uuid"):
        cfg["org_uuid"] = resolved_uuid
        save_api_cfg(cfg)

    hits = []
    for url in _curl_candidates(cfg):
        try:
            body = _curl_get(url, cookie_str)
            s = body.strip()
            if s.startswith(("{", "[")):
                hits.append((url, body))
        except Exception:
            continue

    _write_debug(
        requests=[{"url": u, "method": "GET"} for u, _ in hits],
        responses=[{"url": u, "body": b, "status": "curl"} for u, b in hits],
        org_uuid=resolved_uuid,
        usage_endpoint=cfg.get("usage_endpoint", ""),
    )

    for url, body in hits:
        parsed = _parse_json_or_text(body)
        if parsed.get("weekly_pct") is not None or parsed.get("session_pct") is not None:
            if url != cfg.get("usage_endpoint"):
                cfg["usage_endpoint"] = url
                save_api_cfg(cfg)
            return parsed

    if not hits:
        raise Exception("Kein Endpoint erreichbar")
    raise Exception("Datenformat unbekannt — debug pruefen")


# ---------------------------------------------------------------------------
# Playwright fallback (headless, uses the stored session)

def _fetch_usage_playwright() -> dict:
    captured = []

    with sync_playwright() as pw:
        try:
            ctx = _make_ctx(pw, headless=True)
        except Exception:
            return {"weekly_pct": None, "session_pct": None}

        try:
            ctx.add_init_script(_STEALTH)
            page = ctx.new_page()

            def on_response(resp):
                if "claude.ai" in resp.url and "/api/" in resp.url:
                    try:
                        captured.append({
                            "url":    resp.url,
                            "body":   resp.json(),
                            "status": resp.status,
                        })
                    except Exception:
                        pass

            page.on("response", on_response)

            try:
                page.goto(USAGE_URL, wait_until="networkidle", timeout=30_000)
                page.wait_for_timeout(3000)
            except Exception:
                pass

            # 1. Try captured API responses
            for resp in captured:
                parsed = _parse_json_or_text(json.dumps(resp["body"]))
                if parsed.get("weekly_pct") is not None or parsed.get("session_pct") is not None:
                    cfg = load_api_cfg()
                    cfg["usage_endpoint"] = resp["url"]
                    save_api_cfg(cfg)
                    return parsed

            # 2. Scrape DOM (progress bars, page text)
            return _scrape_dom(page)

        finally:
            try:
                ctx.close()
            except Exception:
                pass


def _scrape_dom(page) -> dict:
    result = {"weekly_pct": None, "session_pct": None}

    # Try aria progress bars (most reliable)
    try:
        bars = page.query_selector_all('[role="progressbar"], [aria-valuenow]')
        pcts = []
        for bar in bars:
            now  = bar.get_attribute("aria-valuenow")
            maxv = bar.get_attribute("aria-valuemax") or "100"
            if now:
                try:
                    pct = round(float(now) * 100 / float(maxv))
                    if 0 <= pct <= 100:
                        pcts.append(pct)
                except Exception:
                    pass
        if pcts:
            result["weekly_pct"]  = pcts[0]
            result["session_pct"] = pcts[1] if len(pcts) > 1 else None
            return result
    except Exception:
        pass

    # Try page text content
    try:
        text = page.inner_text("body")

        # Text % patterns (e.g. "Weekly 45%")
        parsed = _parse_text(text)
        if parsed.get("weekly_pct") is not None:
            return parsed

        # Fraction patterns (e.g. "45 / 100")
        pairs = re.findall(r'(\d+)\s*/\s*(\d+)', text)
        pcts = []
        for used_s, total_s in pairs:
            u, t = int(used_s), int(total_s)
            if t > 0 and u <= t:
                pct = round(u * 100 / t)
                if 0 <= pct <= 100:
                    pcts.append(pct)
        if pcts:
            result["weekly_pct"]  = pcts[0]
            result["session_pct"] = pcts[1] if len(pcts) > 1 else None
    except Exception:
        pass

    return result


# ---------------------------------------------------------------------------
# JSON / text parsing

def _parse_json_or_text(body: str) -> dict:
    result = {"weekly_pct": None, "session_pct": None, "session_reset_at": None}

    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return _parse_text(body)

    if isinstance(data, list):
        for item in data:
            sub = _parse_json_or_text(json.dumps(item))
            if sub.get("weekly_pct") is not None:
                return sub
        return result

    if not isinstance(data, dict):
        return _parse_text(body)

    # 1. Claude.ai /usage format: limits[].{group/kind, percent}
    r = _parse_limits_array(data)
    if r["weekly_pct"] is not None or r["session_pct"] is not None:
        return r

    # 2. Claude.ai /usage format: five_hour.utilization / seven_day.utilization
    r = _parse_utilization(data)
    if r["weekly_pct"] is not None or r["session_pct"] is not None:
        return r

    # 3. Direct percentage fields
    for key in ("weekly_pct", "weekly", "week", "wochentlich", "weekly_usage"):
        val = _dig(data, key)
        if isinstance(val, (int, float)) and 0 <= val <= 100:
            result["weekly_pct"] = int(round(val))
            break

    for key in ("session_pct", "session", "conversation", "konversation", "session_usage"):
        val = _dig(data, key)
        if isinstance(val, (int, float)) and 0 <= val <= 100:
            result["session_pct"] = int(round(val))
            break

    # 4. used/remaining + limit pairs
    if result["weekly_pct"] is None:
        pcts = _find_pct_pairs(data)
        if pcts:
            result["weekly_pct"]  = pcts[0]
            result["session_pct"] = pcts[1] if len(pcts) > 1 else None

    return result


def _parse_limits_array(data: dict) -> dict:
    """Claude.ai /usage endpoint: limits[].{group, kind, percent, resets_at}"""
    result = {"weekly_pct": None, "session_pct": None, "session_reset_at": None}
    limits = data.get("limits")
    if not isinstance(limits, list):
        return result
    for item in limits:
        if not isinstance(item, dict):
            continue
        if item.get("scope"):
            continue  # per-model limit (e.g. weekly_scoped for one model), not the aggregate
        pct = item.get("percent")
        if not isinstance(pct, (int, float)) or not (0 <= pct <= 100):
            continue
        group = str(item.get("group", "")).lower()
        kind  = str(item.get("kind",  "")).lower()
        if "weekly" in group or "weekly" in kind or "seven" in kind:
            result["weekly_pct"] = int(round(pct))
        elif "session" in group or "session" in kind or "hour" in kind or "five" in kind:
            result["session_pct"] = int(round(pct))
            result["session_reset_at"] = item.get("resets_at")
    return result


def _parse_utilization(data: dict) -> dict:
    """Claude.ai /usage endpoint: five_hour.utilization / seven_day.utilization"""
    result = {"weekly_pct": None, "session_pct": None, "session_reset_at": None}
    fh = data.get("five_hour")
    if isinstance(fh, dict):
        u = fh.get("utilization")
        if isinstance(u, (int, float)) and 0 <= u <= 100:
            result["session_pct"] = int(round(u))
            result["session_reset_at"] = fh.get("resets_at")
    sd = data.get("seven_day")
    if isinstance(sd, dict):
        u = sd.get("utilization")
        if isinstance(u, (int, float)) and 0 <= u <= 100:
            result["weekly_pct"] = int(round(u))
    return result


def _dig(obj, key: str):
    """Case-insensitive recursive key search."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if key.lower() in k.lower():
                return v
            sub = _dig(v, key)
            if sub is not None:
                return sub
    elif isinstance(obj, list):
        for item in obj:
            sub = _dig(item, key)
            if sub is not None:
                return sub
    return None


def _find_pct_pairs(data) -> list:
    text = json.dumps(data)
    pcts = []

    # Pattern A: used/count/current + limit/total/max
    pat_a = re.compile(
        r'"(?:used|count|current|consumed|messages_used)"\s*:\s*(\d+(?:\.\d+)?)'
        r'.{0,300}?'
        r'"(?:limit|total|max|maximum|allowed|messages_limit|message_limit)"\s*:\s*(\d+(?:\.\d+)?)',
        re.DOTALL,
    )
    for m in pat_a.finditer(text):
        used, total = float(m.group(1)), float(m.group(2))
        if total > 0:
            pct = round(used * 100 / total)
            if 0 <= pct <= 100:
                pcts.append(pct)

    # Pattern B: remaining + limit/total (invert: pct = 1 - remaining/limit)
    pat_b = re.compile(
        r'"(?:remaining|left|available)"\s*:\s*(\d+(?:\.\d+)?)'
        r'.{0,300}?'
        r'"(?:limit|total|max|maximum|allowed)"\s*:\s*(\d+(?:\.\d+)?)',
        re.DOTALL,
    )
    for m in pat_b.finditer(text):
        remaining, total = float(m.group(1)), float(m.group(2))
        if total > 0 and remaining <= total:
            pct = round((total - remaining) * 100 / total)
            if 0 <= pct <= 100:
                pcts.append(pct)

    # Pattern C: limit + remaining (reversed order in JSON)
    pat_c = re.compile(
        r'"(?:limit|total|max|maximum|allowed)"\s*:\s*(\d+(?:\.\d+)?)'
        r'.{0,300}?'
        r'"(?:remaining|left|available)"\s*:\s*(\d+(?:\.\d+)?)',
        re.DOTALL,
    )
    for m in pat_c.finditer(text):
        total, remaining = float(m.group(1)), float(m.group(2))
        if total > 0 and remaining <= total:
            pct = round((total - remaining) * 100 / total)
            if 0 <= pct <= 100:
                pcts.append(pct)

    # Deduplicate preserving order
    seen, unique = set(), []
    for p in pcts:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return unique[:2]


def _parse_text(text: str) -> dict:
    result = {"weekly_pct": None, "session_pct": None}
    for label_re, key in [
        (r"(?:Weekly|Wöchentlich)\D{0,80}?(\d+)\s*%", "weekly_pct"),
        (r"(?:Session|Sitzung)\D{0,80}?(\d+)\s*%",    "session_pct"),
    ]:
        m = re.search(label_re, text, re.IGNORECASE)
        if m:
            result[key] = int(m.group(1))
    if result["weekly_pct"] is None:
        nums = re.findall(r"(\d+)\s*%", text)
        if nums:
            result["weekly_pct"]  = int(nums[0])
            result["session_pct"] = int(nums[1]) if len(nums) > 1 else None
    return result


# ---------------------------------------------------------------------------
# Worker thread

class FetchWorker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="FetchWorker")
        self._q    = queue.Queue()
        self._resp = queue.Queue()

    def run(self):
        while True:
            op = self._q.get()
            if op == "STOP":
                break
            if op != "USAGE":
                continue

            # Try curl first (fast, no browser)
            try:
                data = _fetch_usage_curl()
                if data.get("weekly_pct") is not None or data.get("session_pct") is not None:
                    self._resp.put(("OK", data))
                    continue
            except Exception:
                pass

            # Fallback: Playwright headless
            try:
                data = _fetch_usage_playwright()
                if data.get("weekly_pct") is not None or data.get("session_pct") is not None:
                    self._resp.put(("OK", data))
                else:
                    self._resp.put(("ERR", "Keine Nutzungsdaten — debug pruefen"))
            except Exception as e:
                self._resp.put(("ERR", str(e)))

    def get_usage(self, timeout=90):
        self._q.put("USAGE")
        try:
            status, result = self._resp.get(timeout=timeout)
            return result if status == "OK" else None
        except queue.Empty:
            return None

    def stop(self):
        self._q.put("STOP")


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
        self._fw        = None
        self._stop      = threading.Event()
        self._relogin   = threading.Event()
        self._fetch_lock = threading.Lock()

    def _start_worker(self):
        self._fw = FetchWorker()
        self._fw.start()

    def _stop_worker(self):
        if self._fw:
            self._fw.stop()
            self._fw = None

    def _fetch(self):
        if not self._fw:
            return
        if not self._fetch_lock.acquire(blocking=False):
            return  # Fetch already running
        try:
            data = self._fw.get_usage(timeout=90)
            has_cached = self.s.get("weekly_pct") is not None
            last_ts    = (self.s.get("last_fetched") or "")[:16]

            if data is None:
                if has_cached:
                    self.s["last_error"] = f"Aktualisierung fehlgeschlagen (Stand: {last_ts})"
                else:
                    self.s["last_error"] = "Fetch fehlgeschlagen — debug pruefen"
                save_settings(self.s)
                self._refresh_icon()
                return

            wp = data.get("weekly_pct")
            sp = data.get("session_pct")
            if wp is None and sp is None:
                if has_cached:
                    self.s["last_error"] = f"Keine neuen Daten (Stand: {last_ts})"
                else:
                    self.s["last_error"] = "Keine Nutzungsdaten — debug pruefen"
                save_settings(self.s)
                self._refresh_icon()
                return

            self.s.update({
                "weekly_pct":   wp,
                "session_pct":  sp,
                "session_reset_at": data.get("session_reset_at"),
                "last_fetched": datetime.now(timezone.utc).isoformat(timespec="minutes"),
                "last_error":   None,
            })
            save_settings(self.s)
            self._refresh_icon()
        finally:
            self._fetch_lock.release()

    def _refresh_icon(self):
        if not self.icon:
            return
        sp  = self.s.get("session_pct")
        err = bool(self.s.get("last_error"))

        self.icon.icon = make_icon(sp, error=err)

        if err:
            self.icon.title = f"Claude Usage — {self.s['last_error']}"
        else:
            ts = self.s.get("last_fetched", "—")
            rp = _reset_parts(self.s.get("session_reset_at"))
            rs = f"\nReset in {rp[0]}h {rp[1]:02d}min" if rp else ""
            self.icon.title = f"Session: {sp if sp is not None else '?'}%{rs}\nStand: {ts}"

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
        threading.Thread(target=self._fetch, daemon=True).start()

    def _on_relogin(self, *_):
        self._relogin.set()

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
            pystray.MenuItem("Erneut einloggen", self._on_relogin),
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
        self._stop_worker()
        if self.icon:
            self.icon.stop()
        if self.icon_reset:
            self.icon_reset.stop()

    def _loop(self):
        """Background thread: login + periodic fetch. Restarts after exceptions."""
        while not self._stop.is_set():
            try:
                self._relogin.clear()

                if not api_cfg_valid():
                    self.s["last_error"] = "Bitte einloggen..."
                    self._refresh_icon()
                    if not do_login():
                        self.s["last_error"] = "Login abgebrochen"
                        self._refresh_icon()
                        self._stop.wait(60)
                        continue
                    self.s["last_error"] = None

                self._start_worker()
                while not self._stop.is_set() and not self._relogin.is_set():
                    self._fetch()
                    self._relogin.wait(timeout=REFRESH_SEC)
                self._stop_worker()
            except Exception as e:
                self.s["last_error"] = f"Interner Fehler: {e}"
                save_settings(self.s)
                try:
                    with open(DEBUG_PATH, "a", encoding="utf-8") as _f:
                        _f.write(f"\n=== EXCEPTION {datetime.now().isoformat()} ===\n")
                        _f.write(traceback.format_exc())
                except Exception:
                    pass
                self._stop_worker()
                self._refresh_icon()
                self._stop.wait(30)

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
