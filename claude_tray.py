#!/usr/bin/env python3
"""
Claude Usage Tracker -- Windows System Tray
===========================================
Shows real-time Claude AI session and weekly usage in the Windows
notification area (system tray), using the same API as the macOS tracker.

Session usage  = 5-hour rolling window
Weekly usage   = 7-day rolling total
Opus usage     = 7-day Opus-specific total

The icon colour shifts green -> amber -> orange -> red as you use more.
Hover over the icon for a full summary including reset time.

Requirements:  pip install pystray pillow requests curl_cffi
Run silently:  pythonw claude_tray.py
Run with log:  python  claude_tray.py

Several accounts or organisations
---------------------------------
Run one copy per account, each with its own profile:

    pythonw claude_tray.py --profile personal --label "Personal"
    pythonw claude_tray.py --profile work     --label "Work"

Each profile keeps its own session key and organisation, gets its own
tray icon with a coloured border, and its own Start with Windows entry.
With no --profile, the original single-account settings file is used.
"""

import os, re, sys, json, time, argparse, threading, webbrowser
import requests
try:
    # Connects the way Chrome does, so Cloudflare does not challenge it
    from curl_cffi import requests as _http
    _IMPERSONATE = {"impersonate": "chrome"}
except ImportError:
    _http = requests
    _IMPERSONATE = {}
from PIL import Image, ImageDraw
import pystray
from pystray import MenuItem as Item, Menu

# ---------------------------------------------------------------------------
REFRESH_SECS = 60

# Border colours handed out to named profiles, in order of a stable hash.
ACCENTS = {
    "blue":   (59, 130, 246),
    "purple": (168, 85, 247),
    "teal":   (20, 184, 166),
    "pink":   (236, 72, 153),
    "white":  (230, 230, 240),
}


def _safe_profile(name):
    return re.sub(r"[^A-Za-z0-9_-]", "", name or "")[:32]


def config_path(profile):
    home = os.path.expanduser("~")
    if not profile:
        return os.path.join(home, ".claude_usage_tracker.json")
    return os.path.join(home, f".claude_usage_tracker-{profile}.json")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Claude usage in the Windows system tray")
    p.add_argument("--profile", default="",
                   help="Name for this account (letters, numbers, - and _). "
                        "Each profile keeps its own key and organisation.")
    p.add_argument("--label", default="",
                   help="Name shown in the tooltip and menu, e.g. \"Personal\"")
    p.add_argument("--accent", default="",
                   help="Icon border colour: " + ", ".join(ACCENTS) + ", none, or a hex value like #3b82f6")
    a = p.parse_args(argv)
    a.profile = _safe_profile(a.profile)
    return a


def resolve_accent(value, profile):
    v = (value or "").strip().lower()
    if v == "none":
        return None
    if v in ACCENTS:
        return ACCENTS[v]
    if re.fullmatch(r"#?[0-9a-f]{6}", v):
        v = v.lstrip("#")
        return tuple(int(v[i:i+2], 16) for i in (0, 2, 4))
    if not profile:
        return None          # original single-account look
    names = list(ACCENTS)
    return ACCENTS[names[sum(map(ord, profile)) % len(names)]]


ARGS        = parse_args() if __name__ == "__main__" else parse_args([])
PROFILE     = ARGS.profile
CONFIG_PATH = config_path(PROFILE)
TOOLTIP_MAX  = 127   # Windows tray tooltip limit

API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"session_key": "", "org_id": ""}


def _log(msg):
    """Overwrite a small status file beside the settings file (never the key)."""
    try:
        path = CONFIG_PATH[:-5] + ".log" if CONFIG_PATH.endswith(".json") else CONFIG_PATH + ".log"
        with open(path, "w", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "  " + msg + "\n")
    except Exception:
        pass


def _block(data, name):
    """Return a usage block as a dict, even when the API sends null or omits it."""
    v = (data or {}).get(name)
    return v if isinstance(v, dict) else {}


def _pct(data, name):
    try:
        return float(_block(data, name).get("utilization") or 0)
    except (TypeError, ValueError):
        return 0.0


def _to_local(value):
    """Turn an ISO string or a Unix time (seconds or ms) into a local datetime."""
    from datetime import datetime, timezone
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
            n = float(value)
            if n > 1e12:
                n /= 1000.0
            return datetime.fromtimestamp(n, tz=timezone.utc).astimezone()
        v = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone()
    except Exception:
        return None


def _reset_dt(data, name):
    """Find the reset time of a usage block, whatever Claude now calls the field."""
    b = _block(data, name)
    for k in ("resets_at", "reset_at", "resetsAt", "resetAt", "reset_time", "next_reset", "window_end", "ends_at"):
        dt = _to_local(b.get(k))
        if dt:
            return dt
    for k, v in b.items():
        if "reset" in k.lower() or k.lower().endswith(("_end", "_until")):
            dt = _to_local(v)
            if dt:
                return dt
    return None


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


# ---------------------------------------------------------------------------
# Claude API
# ---------------------------------------------------------------------------

class ApiError(Exception):
    """An error reply from claude.ai; cloudflare=True when it was a bot check, not a login problem."""
    def __init__(self, code, cloudflare=False):
        self.code, self.cloudflare = code, cloudflare
        super().__init__(f"HTTP {code}" + (" (Cloudflare check)" if cloudflare else ""))


def _hdrs(key):
    # With impersonation, curl_cffi sets Chrome's own User-Agent; a mismatched one gets challenged
    base = {"Accept": "application/json"} if _IMPERSONATE else API_HEADERS
    return {**base, "Cookie": f"sessionKey={key}"}


def _get(url, key):
    r = _http.get(url, headers=_hdrs(key), timeout=15, **_IMPERSONATE)
    if r.status_code >= 400:
        cf = bool(r.headers.get("cf-mitigated")) or "Just a moment" in (r.text or "")[:2000]
        raise ApiError(r.status_code, cf)
    return r.json()


def api_get_orgs(key):
    return _get("https://claude.ai/api/organizations", key)


def api_get_usage(key, org_id):
    return _get(f"https://claude.ai/api/organizations/{org_id}/usage", key)


# ---------------------------------------------------------------------------
# Icon drawing
# ---------------------------------------------------------------------------

def _col(pct):
    if pct < 50: return (59, 165, 93)
    if pct < 75: return (245, 158, 11)
    if pct < 90: return (249, 115, 22)
    return (220, 38, 38)


def make_icon(session_pct=0, weekly_pct=0, error=False, accent=None, has_session=True):
    W = H = 64
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d   = ImageDraw.Draw(img)

    # Dark card background, with a coloured border when a profile has one
    if accent:
        d.rounded_rectangle([0, 0, W-1, H-1], radius=10, fill=(*accent, 255))
        d.rounded_rectangle([5, 5, W-6, H-6], radius=6, fill=(28, 28, 36, 255))
    else:
        d.rounded_rectangle([0, 0, W-1, H-1], radius=10, fill=(28, 28, 36, 245))

    if error:
        d.ellipse([22, 10, 42, 30], fill=(220, 38, 38))
        d.text((32, 20), "!", fill="white", anchor="mm")
        return img

    pad       = 9 if accent else 6
    bx0, bx1  = pad, W - pad
    bw        = bx1 - bx0
    track     = (55, 55, 68)

    # Session bar (top)
    sy0, sy1 = (10, 27) if accent else (8, 26)
    d.rounded_rectangle([bx0, sy0, bx1, sy1], radius=4, fill=track)
    if has_session:
        fw = max(4, int(bw * min(session_pct, 100) / 100))
        d.rounded_rectangle([bx0, sy0, bx0+fw, sy1], radius=4, fill=_col(session_pct))
    d.text((bx0+3, sy0+1), "S", fill=(200, 200, 215), anchor="lt")

    # Weekly bar (bottom)
    wy0, wy1 = (36, 53) if accent else (36, 54)
    d.rounded_rectangle([bx0, wy0, bx1, wy1], radius=4, fill=track)
    fw2 = max(4, int(bw * min(weekly_pct, 100) / 100))
    d.rounded_rectangle([bx0, wy0, bx0+fw2, wy1], radius=4, fill=_col(weekly_pct))
    d.text((bx0+3, wy0+1), "W", fill=(200, 200, 215), anchor="lt")

    return img


# ---------------------------------------------------------------------------
# Windows startup helper
# ---------------------------------------------------------------------------

def _startup_bat():
    name = f"claude_usage_tracker-{PROFILE}.bat" if PROFILE else "claude_usage_tracker.bat"
    return os.path.join(
        os.environ.get("APPDATA", ""),
        "Microsoft", "Windows", "Start Menu", "Programs", "Startup", name
    )

def _in_startup():
    return os.path.exists(_startup_bat())

def _add_startup():
    script = os.path.abspath(__file__)
    exe    = sys.executable or "pythonw"
    if exe.lower().endswith("python.exe"):
        exe = exe[:-len("python.exe")] + "pythonw.exe"
    args = ""
    if PROFILE:
        args += f' --profile "{PROFILE}"'
    if ARGS.label:
        args += f' --label "{ARGS.label}"'
    if ARGS.accent:
        args += f' --accent "{ARGS.accent}"'
    with open(_startup_bat(), "w") as f:
        f.write(f'@echo off\nstart "" /B "{exe}" "{script}"{args}\n')

def _rem_startup():
    p = _startup_bat()
    if os.path.exists(p):
        os.remove(p)


# ---------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------

class Tracker:

    def __init__(self):
        self.cfg    = load_config()
        self.data   = None
        self.err    = None
        self._lk    = threading.Lock()
        self.icon   = None
        self.accent = resolve_accent(ARGS.accent, PROFILE)

    @property
    def label(self):
        return ARGS.label or self.cfg.get("org_name") or PROFILE or "Claude"

    # --- Data properties ---

    @property
    def has_session(self):
        """False when the plan has no 5-hour session limit (e.g. Claude sends five_hour: null)."""
        if not self.data:
            return True
        if _block(self.data, "five_hour"):
            return True
        for lim in (self.data.get("limits") or []):
            if isinstance(lim, dict) and (lim.get("kind") == "session" or lim.get("group") == "session"):
                return True
        return False

    @property
    def session_line(self):
        if not self.has_session:
            return "Session: no limit on this plan"
        if self.reset_time == "--:--":
            return f"Session {self.session_pct:.0f}%, no window open"
        return f"Session {self.session_pct:.0f}%, resets {self.reset_time}"

    @property
    def session_pct(self):
        return _pct(self.data, "five_hour")

    @property
    def weekly_pct(self):
        return _pct(self.data, "seven_day")

    @property
    def opus_pct(self):
        return _pct(self.data, "seven_day_opus")

    @property
    def sonnet_pct(self):
        return _pct(self.data, "seven_day_sonnet")

    @property
    def reset_time(self):
        """Session (5-hour) reset: time only, with the day if it is not today."""
        dt = _reset_dt(self.data, "five_hour")
        if not dt:
            return "--:--"
        from datetime import datetime
        if dt.date() != datetime.now().astimezone().date():
            return dt.strftime("%a %H:%M")
        return dt.strftime("%H:%M")

    @property
    def weekly_reset(self):
        """Weekly (7-day) reset: day, date and time, e.g. Mon 10 Nov 14:00."""
        dt = _reset_dt(self.data, "seven_day")
        if not dt:
            return "--"
        return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b %H:%M')}"

    # --- Refresh ---

    def _refresh(self):
        if not self.cfg.get("session_key") or not self.cfg.get("org_id"):
            self.err = "Not configured -- right-click -> Set Session Key"
            return
        try:
            data = api_get_usage(self.cfg["session_key"], self.cfg["org_id"])
            with self._lk:
                self.data = data
                self.err  = None
            # Usage figures and reset times only; no key or personal data in this response
            _log("OK  " + json.dumps(data, default=str)[:3000])
        except ApiError as e:
            if e.cloudflare:
                self.err = "Blocked by Cloudflare check, retrying"
            elif e.code in (401, 403):
                self.err = "Session expired -- update key"
            else:
                self.err = f"HTTP {e.code}"
            _log(f"ERROR {e}  (client: {'curl_cffi' if _IMPERSONATE else 'requests'})")
        except Exception as e:
            self.err = str(e)[:80]
            _log(f"ERROR {type(e).__name__}: {self.err}")

    def _loop(self):
        while True:
            try:
                self._refresh()
                self._update()
            except Exception as e:
                # Never let one bad reading kill the loop and freeze the icon
                self.err = f"{type(e).__name__}: {e}"[:80]
                _log(f"LOOP ERROR {self.err}")
                try:
                    self._update()
                except Exception:
                    pass
            time.sleep(REFRESH_SECS)

    # --- Icon update ---

    def _update(self):
        if not self.icon:
            return
        self.icon.icon  = make_icon(self.session_pct, self.weekly_pct,
                                    error=bool(self.err), accent=self.accent,
                                    has_session=self.has_session)
        name = self.label[:30]
        tooltip = (
            f"{name}  [!]  {self.err}" if self.err else
            f"{name}\n{self.session_line}\n"
            f"Weekly {self.weekly_pct:.0f}%, resets {self.weekly_reset}"
        )
        self.icon.title = tooltip[:TOOLTIP_MAX]

    # --- Menu label callbacks ---

    def _lbl_session(self, item):
        if self.err:
            return f"[!]  {self.err}"
        if not self.has_session:
            return "Session (5h):   no limit on this plan"
        if self.reset_time == "--:--":
            return f"Session (5h):   {self.session_pct:.1f}%   no window open"
        return f"Session (5h):   {self.session_pct:.1f}%   resets {self.reset_time}"

    def _lbl_weekly(self, item):
        return (f"Weekly  (7d):   {self.weekly_pct:.1f}%   resets {self.weekly_reset}"
                if self.data else "Weekly  (7d):   --")

    def _lbl_opus(self, item):
        if not self.data:
            return "Sonnet (7d):    --"
        return f"Sonnet  (7d):   {self.sonnet_pct:.1f}%"

    def _lbl_startup(self, item):
        return "[x] Start with Windows" if _in_startup() else "[ ] Start with Windows"

    # --- Menu actions ---

    def _on_refresh(self, icon, item):
        threading.Thread(target=lambda: (self._refresh(), self._update()), daemon=True).start()

    def _on_set_key(self, icon, item):
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.title(f"Claude Usage Tracker - {self.label}" if PROFILE or ARGS.label else "Claude Usage Tracker")
        root.resizable(False, False)
        root.attributes("-topmost", True)

        tk.Label(root, text=(
            "Paste your sessionKey cookie from claude.ai\n\n"
            "How to get it:\n"
            "  1. Open https://claude.ai in Chrome or Edge\n"
            "  2. Press F12 -> Application tab -> Cookies\n"
            "  3. Click https://claude.ai in the left panel\n"
            "  4. Find the row called  sessionKey\n"
            "  5. Double-click its Value and copy the full text\n"
            "     (starts with  sk-ant-sid01-...)"
        ), justify="left", padx=12, pady=8).pack()

        entry_var = tk.StringVar()
        entry = tk.Entry(root, textvariable=entry_var, width=60, show="")
        entry.pack(padx=12, pady=4)
        entry.focus_set()

        def do_paste(event=None):
            try:
                entry.delete(0, tk.END)
                entry.insert(0, root.clipboard_get())
            except Exception:
                pass
        entry.bind("<Control-v>", do_paste)
        entry.bind("<Control-V>", do_paste)
        entry.bind("<Shift-Insert>", do_paste)

        # Shown only when the key belongs to more than one organisation
        state    = {"orgs": None, "key": None}
        org_box  = tk.Frame(root)
        tk.Label(org_box, justify="left", text=(
            "This login has more than one organisation.\n"
            "Pick the one this icon should track, then press OK."
        )).pack(anchor="w")
        org_list = tk.Listbox(org_box, height=5, width=60, exportselection=False)
        org_list.pack(pady=4)

        def _org_label(o):
            return o.get("name") or (o["uuid"][:12] + "...")

        def save_and_close(key, org):
            self.cfg["session_key"] = key
            self.cfg["org_id"]      = org["uuid"]
            self.cfg["org_name"]    = _org_label(org)
            save_config(self.cfg)
            self._refresh()
            self._update()
            messagebox.showinfo("Claude Usage Tracker",
                                f"Connected to: {_org_label(org)}\n\n"
                                f"{self.session_line}\n"
                                f"Weekly:  {self.weekly_pct:.1f}%\n"
                                f"Weekly resets:  {self.weekly_reset}", parent=root)
            root.destroy()

        def on_ok(event=None):
            if state["orgs"]:
                sel = org_list.curselection()
                if not sel:
                    messagebox.showerror("Claude Usage Tracker", "Pick an organisation first.", parent=root)
                    return
                save_and_close(state["key"], state["orgs"][sel[0]])
                return
            key = entry_var.get().strip()
            if not key:
                root.destroy()
                return
            try:
                orgs = api_get_orgs(key)
            except Exception as e:
                messagebox.showerror("Claude Usage Tracker", f"Could not connect:\n\n{e}", parent=root)
                return
            if not orgs:
                messagebox.showerror("Claude Usage Tracker", "No organisations found. Check your session key.", parent=root)
                return
            if len(orgs) == 1:
                save_and_close(key, orgs[0])
                return
            state["orgs"], state["key"] = orgs, key
            current = self.cfg.get("org_id")
            for i, o in enumerate(orgs):
                org_list.insert(tk.END, _org_label(o))
                if o["uuid"] == current:
                    org_list.selection_set(i)
            entry.config(state="disabled")
            org_box.pack(padx=12, pady=4, before=btn_frame)

        def on_cancel():
            root.destroy()

        btn_frame = tk.Frame(root)
        btn_frame.pack(pady=8)
        tk.Button(btn_frame, text="OK",     width=10, command=on_ok).pack(side="left",  padx=4)
        tk.Button(btn_frame, text="Cancel", width=10, command=on_cancel).pack(side="left", padx=4)
        root.bind("<Return>", on_ok)
        root.bind("<Escape>", lambda e: on_cancel())

        root.mainloop()


    def _on_startup(self, icon, item):
        _rem_startup() if _in_startup() else _add_startup()

    def _on_open(self, icon, item):
        webbrowser.open("https://claude.ai")

    def _on_quit(self, icon, item):
        icon.stop()

    # --- Build menu ---

    def _menu(self):
        return Menu(
            Item(lambda item: f"Claude Usage  -  {self.label}", None, enabled=False),
            Menu.SEPARATOR,
            Item(self._lbl_session, None, enabled=False),
            Item(self._lbl_weekly,  None, enabled=False),
            Item(self._lbl_opus,    None, enabled=False),
            Menu.SEPARATOR,
            Item("Refresh Now",        self._on_refresh),
            Item("Set Session Key...", self._on_set_key),
            Item("Open claude.ai",     self._on_open),
            Menu.SEPARATOR,
            Item(self._lbl_startup,    self._on_startup),
            Menu.SEPARATOR,
            Item("Quit",               self._on_quit),
        )

    # --- Entry point ---

    def run(self):
        threading.Thread(target=self._loop, daemon=True).start()

        self.icon = pystray.Icon(
            name  = f"claude_usage_{PROFILE}" if PROFILE else "claude_usage",
            icon  = make_icon(accent=self.accent),
            title = f"{self.label} -- loading...",
            menu  = self._menu(),
        )

        if not self.cfg.get("session_key"):
            # Prompt on first run
            # A custom setup replaces pystray's default, which is what makes
            # the icon visible, so show it here before opening the key window.
            def _first_run(ic):
                ic.visible = True
                threading.Thread(target=self._on_set_key, args=(ic, None), daemon=True).start()
            self.icon.run(setup=_first_run)
        else:
            self.icon.run()


# ---------------------------------------------------------------------------

if __name__ == "__main__":
    Tracker().run()
