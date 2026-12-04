#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A simple always-on-top Linux desktop widget that shows Bahesab prayer times.
Data source: https://www.bahesab.ir/time/<city>/

Run:  python3 azan_widget.py
"""

import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib

import subprocess

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
BASE = "https://www.bahesab.ir"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Default city (Qom) — used on first run. A selected city is restored from disk.
DEFAULT_CITY = {"name": "قم ,  استان قم", "l1": 174.92000000000002, "l2": 247.16}

CONFIG_DIR = os.path.expanduser("~/.config/azan-widget")
POS_FILE = os.path.join(CONFIG_DIR, "pos.json")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
UPDATE_CHECK_INTERVAL = 24 * 60 * 60  # one check per day (seconds)
GIT_ENV = dict(
    os.environ,
    GIT_TERMINAL_PROMPT="0",  # never block waiting for credentials
    GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=10",
)

# The six events to display, in the desired order.
ORDER = ["sobh", "toloo", "zohr", "gharob", "maghrib", "nimeshab"]
LABELS = {
    "sobh": "اذان صبح",
    "toloo": "طلوع",
    "zohr": "اذان ظهر",
    "gharob": "غروب",
    "maghrib": "اذان مغرب",
    "nimeshab": "نیمه شب",
}

FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")

JALALI_MONTHS = [
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
]

GREGORIAN_MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


def to_fa(s: str) -> str:
    return s.translate(FA_DIGITS)


COOKIE_FILE = os.path.join(CONFIG_DIR, "cookies.txt")
CACHE_FILE = os.path.join(CONFIG_DIR, "data.json")


def _curl_post(path: str, payload: dict) -> dict:
    """POST to bahesab.ir via curl (its TLS fingerprint passes the WAF).

    The WAF requires the `clock` cookie, so a warm-up GET is done first.
    """
    os.makedirs(CONFIG_DIR, exist_ok=True)
    warm = [
        "curl", "-s", "--max-time", "15", "-A", UA,
        "-c", COOKIE_FILE, "-b", COOKIE_FILE,
        f"{BASE}/time/qom/",
    ]
    subprocess.run(warm, capture_output=True, text=True)
    data = "string_o=" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    cmd = [
        "curl", "-s", "--max-time", "15", "-A", UA,
        "-b", COOKIE_FILE, "-c", COOKIE_FILE,
        "-H", "Content-type: application/x-www-form-urlencoded",
        "-H", f"Referer: {BASE}/time/qom/",
        "-H", f"Origin: {BASE}",
        "-H", "X-Requested-With: XMLHttpRequest",
        "--data-urlencode", data,
        BASE + path,
    ]
    out = subprocess.check_output(cmd, text=True)
    return json.loads(out)


def search_cities(query: str):
    """Live city search — same data the site's combo uses. Returns list of dicts.

    Normalizes query: converts regular spaces to NBSP (U+00A0) because
    the API's text matching requires NBSP between words.
    """
    query = query.replace(" ", "\u00A0")
    r = _curl_post("/sdn/zsearch/", {"a": query})
    html = r.get("v", "")
    results = []
    pat = r'<div class="result"[^>]*lat="([^"]+)" lng="([^"]+)"[^>]*>(.*?)</div>'
    for m in re.finditer(pat, html, re.S):
        lat = float(m.group(1))
        lng = float(m.group(2))
        name = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(3))).strip()
        results.append({"name": name, "l1": lat, "l2": lng})
    return results


def fetch_times(city: dict):
    """Fetch the six prayer times + hijri/jalali/gregorian dates for a city (JSON API).

    Returns (times: dict key->'HH:MM', hijri: str, jalali: str, gregorian: str).
    """
    r = _curl_post("/mdn/time/azanv1/",
                   {"v": {"l1": city["l1"], "l2": city["l2"], "day": 0, "Flag": 0}})
    o = r["out"]
    times = {
        "sobh": o["Fajr"],
        "toloo": o["Sunrise"],
        "zohr": o["Dhuhr"],
        "gharob": o["Sunset"],
        "maghrib": o["Maghrib"],
        "nimeshab": o["Midnight"],
    }
    hijri = f'{o["dg"]} {o["mg"]}'
    jmonth = JALALI_MONTHS[o["ms"] - 1] if 1 <= o["ms"] <= 12 else str(o["ms"])
    jalali = f'{o["week"]} {o["ds"]} {jmonth}'
    gmonth = GREGORIAN_MONTHS[o["mm"] - 1] if 1 <= o["mm"] <= 12 else str(o["mm"])
    gregorian = f'{o["dm"]} {gmonth}'
    return times, hijri, jalali, gregorian


def parse_time(hhmm: str) -> tuple:
    h, m = hhmm.split(":")
    return int(h), int(m)


def next_event(times: dict, now: datetime):
    """Return (key, event_datetime) of the next upcoming event, else tomorrow's sobh."""
    candidates = []
    for k in ORDER:
        h, m = parse_time(times[k])
        dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if dt > now:
            candidates.append((dt, k))
    if candidates:
        dt, k = min(candidates)
        return k, dt
    h, m = parse_time(times["sobh"])
    dt = (now + timedelta(days=1)).replace(hour=h, minute=m, second=0, microsecond=0)
    return "sobh", dt


# ----------------------------------------------------------------------------
# Auto-update (git tags on origin)
# ----------------------------------------------------------------------------
def _version_key(tag: str):
    """Turn a tag like 'v1.5.0' into a sortable (1, 5, 0) tuple."""
    nums = [int(n) for n in re.findall(r"\d+", tag or "")[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _local_version() -> str:
    out = subprocess.check_output(
        ["git", "-C", APP_DIR, "describe", "--tags", "--abbrev=0",
         "--match", "v[0-9]*"],
        text=True, timeout=15, stderr=subprocess.DEVNULL, env=GIT_ENV,
    )
    return out.strip()


def _remote_tags():
    out = subprocess.check_output(
        ["git", "-C", APP_DIR, "ls-remote", "--tags", "--refs", "origin"],
        text=True, timeout=30, stderr=subprocess.DEVNULL, env=GIT_ENV,
    )
    tags = []
    for line in out.splitlines():
        ref = line.split("\t")[-1].strip()
        if ref.startswith("refs/tags/"):
            tag = ref[len("refs/tags/"):]
            if re.match(r"^v\d", tag):
                tags.append(tag)
    return tags


def check_for_update():
    """Return (current_tag, latest_tag) when origin has a newer release."""
    try:
        current = _local_version()
    except Exception:
        current = ""
    latest = max(_remote_tags(), key=_version_key, default="")
    if latest and _version_key(latest) > _version_key(current):
        return current or "?", latest
    return None


# ----------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------
CSS = b"""
.card, .card * { font-family: 'Vazirmatn'; }
window { background: transparent; }
.card {
    background: rgba(20, 24, 28, 0.92);
    border-radius: 16px;
    padding: 14px 18px;
}
.title { font-size: 15px; font-weight: bold; color: #8fe0cc; }
.toggle-btn {
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 0 4px;
    min-width: 20px;
    min-height: 20px;
}
.toggle-btn image { color: #8fe0cc; }
.toggle-btn:hover image { color: #ffffff; }
.subtitle { font-size: 11px; color: #b7c4bc; margin-top: 2px; }
.row { margin-top: 8px; }
.name { font-size: 14px; color: #f2f7f3; }
.time { font-size: 15px; color: #d8f0e6; }
.row.next .name { color: #ffd27f; font-weight: bold; }
.row.next .time { color: #ffd27f; font-weight: bold; }
.countdown { font-size: 12px; color: #ffd27f; margin-top: 10px; }
.timer-pill {
    font-size: 11px;
    color: #ffd27f;
    background: rgba(255, 210, 127, 0.12);
    border-radius: 9px;
    padding: 2px 7px;
}
.footer { font-size: 10px; color: #8a988f; margin-top: 8px; }
.city-search {
    margin-top: 10px; font-size: 14px;
    background: #2b3532; color: #ffffff;
    border: 1px solid #4a6b60; border-radius: 8px;
    padding: 5px 9px;
}
.city-search text { color: #ffffff; }
.city-search image { color: #ffffff; }
.city-search placeholder { color: #88a094; }
.search-entry-inner {
    background: transparent;
    border: none;
    padding: 0;
    margin: 0;
}
.search-placeholder {
    color: #88a094;
    font-size: 14px;
    margin-left: 8px;
}
.search-box {
    background: #2b3532;
    border: 1px solid #4a6b60;
    border-radius: 8px;
    padding: 4px 9px;
}
.search-loader {
    font-size: 14px; color: #8fe0cc;
    margin-left: 4px;
    min-width: 24px;
}
.result-item { padding: 5px 10px; font-family: 'Vazirmatn'; }
.result-item label { color: #f2f7f3; font-family: 'Vazirmatn'; }
.result-item:hover { background: #3a4f49; }
.net-status { font-size: 12px; color: #ffb86b; margin-top: 8px; }
.update-btn {
    margin-top: 10px;
    background: #2f6b5c;
    background-image: none;
    border: none;
    border-radius: 9px;
    padding: 6px 10px;
    font-size: 12px;
    font-weight: bold;
    color: #eafff8;
}
.update-btn:hover { background: #3a7f6d; }
.update-btn:disabled { background: #2b3532; color: #8a988f; }
.update-btn label { color: inherit; font-family: 'Vazirmatn'; }
popover { background: #1b211f; }
popover label { color: #f2f7f3; font-family: 'Vazirmatn'; }
"""


class AzanWidget(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.set_decorated(False)
        self.set_keep_above(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_app_paintable(True)
        try:
            self.stick()
        except Exception:
            pass

        self.connect("focus-out-event", self._on_window_focus_out)

        self.screen = Gdk.Screen.get_default()
        self.provider = Gtk.CssProvider()
        self.provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.screen, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.get_style_context().add_class("card")
        self.card.set_direction(Gtk.TextDirection.LTR)
        self.card.set_size_request(280, -1)  # fixed width, prevent expanding

        self.city = dict(DEFAULT_CITY)
        self._ready = False
        self._selecting = False
        self._search_timer = None
        self._loader_timer = None
        self._loader_dots = 0
        self._compact = False

        self.title = Gtk.Label()
        self.title.get_style_context().add_class("title")
        self.title.set_xalign(1)
        self.subtitle = Gtk.Label()
        self.subtitle.get_style_context().add_class("subtitle")
        self.subtitle.set_xalign(1)
        self.datelabel = Gtk.Label()
        self.datelabel.get_style_context().add_class("subtitle")
        self.datelabel.set_xalign(1)

        # Compact-mode toggle (first row, opposite the title text)
        self.toggle_img = Gtk.Image.new_from_icon_name(
            "pan-up-symbolic", Gtk.IconSize.MENU
        )
        self.toggle_btn = Gtk.Button()
        self.toggle_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.toggle_btn.set_can_focus(False)
        self.toggle_btn.get_style_context().add_class("toggle-btn")
        self.toggle_btn.add(self.toggle_img)
        self.toggle_btn.set_tooltip_text("حالت جمع‌وجور")
        self.toggle_btn.connect("clicked", self.on_toggle_compact)

        self.title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.title_row.pack_start(self.toggle_btn, False, False, 0)
        self.title_row.pack_start(self.title, True, True, 0)

        # Live city search - standard GTK entry behavior with loading indicator inside
        self.search = Gtk.Entry()
        self.search.get_style_context().add_class("city-search")
        self.search.set_direction(Gtk.TextDirection.RTL)
        self.search.connect("changed", self.on_search_changed)
        self.search.connect("focus-out-event", self._unfocus_search)
        self.search.connect("focus-in-event", self._on_search_focus_in)
        self.search.connect("button-press-event", self._on_search_click)
        # Remove border from entry - outer box will have it
        self.search.get_style_context().add_class("search-entry-inner")

        # Custom placeholder label (overlay on entry)
        self.search_placeholder = Gtk.Label(label="جستجوی شهر…")
        self.search_placeholder.get_style_context().add_class("search-placeholder")
        self.search_placeholder.set_xalign(1)  # Right align in RTL
        self.search_placeholder.set_visible(True)

        # Loading spinner (dots) shown at the end of search box during search
        self.search_loader = Gtk.Label()
        self.search_loader.get_style_context().add_class("search-loader")
        self.search_loader.set_visible(False)

        # Container for search entry + loader - looks like single entry
        self.search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.search_box.get_style_context().add_class("search-box")
        self.search_box.set_direction(Gtk.TextDirection.RTL)

        # Overlay for placeholder (on top of entry)
        self.search_overlay = Gtk.Overlay()
        self.search_overlay.set_direction(Gtk.TextDirection.RTL)
        self.search_overlay.add(self.search)
        self.search_overlay.add_overlay(self.search_placeholder)
        self.search_overlay.set_hexpand(True)

        self.search_box.pack_start(self.search_overlay, True, True, 0)
        self.search_box.pack_end(self.search_loader, False, False, 0)

        self.popover = Gtk.Popover.new(self.search_box)
        self.popover.set_modal(False)
        self.result_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.result_box.set_size_request(230, -1)
        self.result_box.set_direction(Gtk.TextDirection.RTL)
        self.popover.add(self.result_box)

        self.rows = {}
        grid = Gtk.Grid()
        for i, key in enumerate(ORDER):
            name = Gtk.Label(label=LABELS[key])
            name.get_style_context().add_class("name")
            name.set_xalign(1)
            tm = Gtk.Label()
            tm.get_style_context().add_class("time")
            tm.set_xalign(0)
            timer = Gtk.Label()
            timer.get_style_context().add_class("timer-pill")
            timer.set_xalign(0.5)
            timer.set_visible(False)
            rowbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            rowbox.set_hexpand(True)
            rowbox.pack_start(timer, False, False, 0)
            rowbox.pack_start(tm, False, False, 0)
            rowbox.pack_start(name, True, True, 0)
            rowbox.get_style_context().add_class("row")
            grid.attach(rowbox, 0, i, 1, 1)
            self.rows[key] = (rowbox, tm, timer)

        self.countdown = Gtk.Label()
        self.countdown.get_style_context().add_class("countdown")
        self.countdown.set_xalign(1)
        self.net_status = Gtk.Label()
        self.net_status.get_style_context().add_class("net-status")
        self.net_status.set_xalign(1)
        self.net_status.set_visible(False)
        self.update_btn = Gtk.Button()
        self.update_btn.get_style_context().add_class("update-btn")
        self.update_btn.set_direction(Gtk.TextDirection.RTL)
        self.update_btn.set_visible(False)
        self.update_btn.set_no_show_all(True)
        self.update_btn.connect("clicked", self.on_update_clicked)
        self.footer = Gtk.Label(label="راست‌کلیک برای خروج • برای جابجایی بکشید")
        self.footer.get_style_context().add_class("footer")
        self.footer.set_xalign(1)

        self.card.pack_start(self.title_row, False, True, 0)
        self.card.pack_start(self.subtitle, False, True, 0)
        self.card.pack_start(self.datelabel, False, True, 0)
        self.card.pack_start(self.search_box, False, True, 0)
        self.card.pack_start(grid, True, True, 0)
        self.card.pack_start(self.countdown, False, True, 0)
        self.card.pack_start(self.net_status, False, True, 0)
        self.card.pack_start(self.update_btn, False, True, 0)
        self.card.pack_start(self.footer, False, True, 0)
        self.add(self.card)

        self.grid = grid
        self.times = None
        self.fetch_date = None
        self._offline_retry_id = None
        self._latest_version = None
        self._updating = False
        self.drag_start = None

        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_button_press)
        self.connect("button-release-event", self.on_button_release)
        self.connect("motion-notify-event", self.on_motion)
        self.connect("map", self.on_map)
        self.connect("destroy", Gtk.main_quit)

        self.restore_position()
        self._selecting = True
        # Start with empty search (only placeholder visible)
        self.search.set_text("")
        pos = self.search.get_position()
        self.search.select_region(pos, pos)
        self._selecting = False
        self._ready = True
        self.show_all()
        # show_all() would also reveal widgets that must start hidden.
        self.net_status.set_visible(False)
        self.search_loader.set_visible(False)

        self.refresh_data()
        GLib.timeout_add_seconds(1, self.tick)
        GLib.timeout_add_seconds(10, self._start_update_loop)

    # ---- keep the widget behind normal windows (desktop layer) --------------
    def on_map(self, widget, *args):
        win = self.get_window()
        if win is not None:
            try:
                win.set_keep_below(True)
            except Exception:
                pass
            win.lower()
        return False

    # ---- window background (rounded via card only; window itself transparent) --
    def on_draw(self, widget, cr):
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        return False

    # ---- compact mode -------------------------------------------------------
    def on_toggle_compact(self, btn=None, *args):
        self.set_compact(not self._compact)
        return True

    def set_compact(self, compact):
        self._compact = compact
        ctx = self.card.get_style_context()
        if compact:
            ctx.add_class("compact")
        else:
            ctx.remove_class("compact")
        self.toggle_img.set_from_icon_name(
            "pan-down-symbolic" if compact else "pan-up-symbolic",
            Gtk.IconSize.MENU,
        )
        self.toggle_btn.set_tooltip_text(
            "بازگشت به حالت کامل" if compact else "حالت جمع‌وجور"
        )
        if compact:
            self.popover.hide()
        self.search_box.set_visible(not compact)
        self.subtitle.set_visible(not compact)
        self.datelabel.set_visible(bool(self.datelabel.get_text()))
        self.footer.set_visible(not compact)
        self.countdown.set_visible(not compact and bool(self.times))
        if self.times:
            self.update_highlight()
        else:
            self._update_row_visibility()
            self._update_row_timers()
        # GTK doesn't shrink the window on its own when rows are hidden,
        # so ask it to fit the content again (height is clamped to natural).
        self.resize(self.get_size()[0], 1)

    def _update_row_visibility(self, next_key=None):
        for key in ORDER:
            self.rows[key][0].set_visible(
                (not self._compact)
                or (next_key is not None and key == next_key)
            )

    def _update_row_timers(self, next_key=None):
        for key in ORDER:
            self.rows[key][2].set_visible(
                self._compact and next_key is not None and key == next_key
            )

    # ---- daily update check --------------------------------------------------
    def _start_update_loop(self):
        self.check_updates_async()
        GLib.timeout_add_seconds(UPDATE_CHECK_INTERVAL, self._daily_update_check)
        return False

    def _daily_update_check(self):
        self.check_updates_async()
        return True

    def check_updates_async(self):
        if self._updating:
            return
        threading.Thread(target=self._check_updates_worker, daemon=True).start()

    def _check_updates_worker(self):
        try:
            result = check_for_update()
        except Exception:
            return
        if result:
            _current, latest = result
            GLib.idle_add(self._show_update_button, latest)

    def _show_update_button(self, latest):
        if self._latest_version == latest and self.update_btn.get_visible():
            return False
        self._latest_version = latest
        self.update_btn.set_sensitive(True)
        self.update_btn.set_label("به‌روزرسانی جدید موجود است")
        self.update_btn.set_visible(True)
        # Re-fit the window so the new button isn't cut off.
        self.resize(self.get_size()[0], 1)
        return False

    def on_update_clicked(self, btn):
        if self._updating or not self._latest_version:
            return
        self._updating = True
        self.update_btn.set_sensitive(False)
        self.update_btn.set_label("در حال به‌روزرسانی…")
        threading.Thread(target=self._update_worker, daemon=True).start()

    def _update_worker(self):
        try:
            subprocess.run(
                ["git", "-C", APP_DIR, "pull", "--ff-only", "--tags", "--quiet"],
                check=True, timeout=120, capture_output=True, text=True,
                env=GIT_ENV,
            )
        except Exception:
            GLib.idle_add(self._update_failed)
            return
        GLib.idle_add(self._restart_after_update)

    def _update_failed(self):
        self._updating = False
        self.update_btn.set_sensitive(True)
        self.update_btn.set_label("⚠ به‌روزرسانی ناموفق — تلاش دوباره")
        return False

    def _restart_after_update(self):
        self.update_btn.set_label("در حال راه‌اندازی مجدد…")
        GLib.timeout_add(300, self._exec_self)
        return False

    def _exec_self(self):
        script = os.path.abspath(__file__)
        os.execv(sys.executable, [sys.executable, script] + sys.argv[1:])
        return False

    # ---- dragging + context menu --------------------------------------------
    def on_button_press(self, widget, ev):
        if ev.button == 1:
            # Don't start dragging when a button inside the card was clicked
            w = Gtk.get_event_widget(ev)
            while w is not None:
                if w is self.toggle_btn or w is self.update_btn:
                    return False
                w = w.get_parent()
            self.drag_start = (ev.x_root, ev.y_root, *self.get_position())
            # Give focus to search only when it is visible (not in compact mode)
            if self.search_box.get_visible():
                self.set_accept_focus(True)
                self.search.set_can_focus(True)
                self.search.grab_focus()
            return True
        if ev.button == 3:
            menu = Gtk.Menu()
            item = Gtk.MenuItem(label="خروج")
            item.connect("activate", Gtk.main_quit)
            menu.append(item)
            menu.show_all()
            menu.popup_at_pointer(ev)
            return True
        return False

    def on_button_release(self, widget, ev):
        if ev.button == 1 and self.drag_start:
            self.save_position()
            self.drag_start = None
            return True
        return False

    def on_motion(self, widget, ev):
        if self.drag_start:
            sx, sy, ox, oy = self.drag_start
            self.move(ox + int(ev.x_root - sx), oy + int(ev.y_root - sy))
            return True
        return False

    # ---- live city search ---------------------------------------------------
    def _unfocus_search(self, widget, ev):
        # If dropdown is open, do NOT grab focus (causes re-selection).
        # Just keep window raised so popover stays visible.
        if self.popover.get_visible():
            return False
        self.set_keep_above(False)
        win = self.get_window()
        if win is not None:
            try:
                win.set_keep_below(True)
            except Exception:
                pass
            win.lower()
        # Disable window focus acceptance when search loses focus
        self.set_accept_focus(False)
        self.set_accept_focus(False)
        self._update_placeholder_visibility()
        return False

    def _on_window_focus_out(self, widget, ev):
        """When window loses focus, remove focus from search so placeholder shows."""
        # Remove focus from search entry
        if self.search.is_focus():
            # Move focus away from search - this will trigger focus-out-event
            self.set_focus(None)
        self._update_placeholder_visibility()
        return False

    def _on_search_click(self, widget, ev):
        # Enable focus on first click so user can type
        if not self.search.get_can_focus():
            self.search.set_can_focus(True)
            self.search.grab_focus()
        return False

    def _update_placeholder_visibility(self):
        """Show placeholder only when entry is empty and not focused."""
        has_text = bool(self.search.get_text().strip())
        has_focus = self.search.is_focus()
        self.search_placeholder.set_visible(not has_text and not has_focus)

    def _on_search_click(self, widget, ev):
        # Enable focus on first click so user can type
        if not self.search.get_can_focus():
            self.search.set_can_focus(True)
            self.search.grab_focus()
        return False

    def _on_search_focus_in(self, widget, ev):
        # Prevent auto-selection when entry regains focus (e.g., after popover shows)
        # Only clear selection if we're not in _selecting mode
        if not self._selecting:
            pos = self.search.get_position()
            self.search.select_region(pos, pos)
        self._update_placeholder_visibility()
        return False

    def on_search_changed(self, entry):
        if self._selecting or not self._ready:
            return
        text = entry.get_text().strip()
        if self._search_timer:
            GLib.source_remove(self._search_timer)
        self._search_timer = None
        self._update_placeholder_visibility()
        if len(text) < 2:
            self.popover.hide()
            self._set_loader(False)
            return
        self._set_loader(True)
        self._search_timer = GLib.timeout_add(350, self._run_search, text)

    def _set_loader(self, loading):
        GLib.idle_add(self._apply_loader, loading)

    def _apply_loader(self, loading):
        if loading:
            self._loader_dots = 0
            self.search_loader.set_text("...")
            self.search_loader.set_visible(True)
            # Prevent any auto-selection when loader appears - clear selection at current cursor pos
            pos = self.search.get_position()
            self.search.select_region(pos, pos)
            if self._loader_timer is None:
                self._loader_timer = GLib.timeout_add(400, self._animate_loader)
        else:
            if self._loader_timer is not None:
                GLib.source_remove(self._loader_timer)
                self._loader_timer = None
            self.search_loader.set_text("")
            self.search_loader.set_visible(False)
        return False

    def _animate_loader(self):
        self._loader_dots = (self._loader_dots + 1) % 4
        dots = "." * self._loader_dots if self._loader_dots > 0 else ""
        self.search_loader.set_text(dots)
        return True  # continue timer

    def _run_search(self, text):
        self._search_timer = None
        threading.Thread(target=self._search_worker, args=(text,), daemon=True).start()
        return False

    def _search_worker(self, text):
        try:
            results = search_cities(text)
            GLib.idle_add(self._on_search_done, results)
        except Exception:
            GLib.idle_add(self._on_search_done, [])

    def _on_search_done(self, results):
        self._set_loader(False)
        self._fill_results(results)
        return False

    def _fill_results(self, results):
        for ch in self.result_box.get_children():
            ch.destroy()
        if not results:
            self.popover.hide()
            return False
        for c in results:
            btn = Gtk.Button(relief=Gtk.ReliefStyle.NONE)
            btn.set_can_focus(False)
            btn.get_style_context().add_class("result-item")
            lbl = Gtk.Label(label=c["name"])
            lbl.set_xalign(1)
            btn.add(lbl)
            btn.connect("clicked", self._on_result_clicked, c)
            self.result_box.pack_start(btn, False, False, 0)
        self.result_box.show_all()
        self.popover.show_all()
        # Explicitly clear any selection that might have been triggered by popover show
        pos = self.search.get_position()
        self.search.select_region(pos, pos)
        self._update_placeholder_visibility()
        # Do NOT grab focus here - entry already has it.
        return False

    def _on_result_clicked(self, btn, city):
        self._selecting = True
        self.search.set_text(city["name"])
        self._selecting = False
        self.popover.hide()
        self.city = city
        self.times = None
        self.save_position()
        self.refresh_data(force=True)

    # ---- position persistence -----------------------------------------------
    def restore_position(self):
        try:
            with open(POS_FILE, encoding="utf-8") as f:
                pos = json.load(f)
            self.move(pos["x"], pos["y"])
            c = pos.get("city")
            if isinstance(c, dict) and "l1" in c and "l2" in c:
                self.city = c
        except Exception:
            w = self.screen.get_width()
            self.move(w - 320, 60)

    def save_position(self):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            x, y = self.get_position()
            with open(POS_FILE, "w", encoding="utf-8") as f:
                json.dump({"x": x, "y": y, "city": self.city}, f)
        except Exception:
            pass

    # ---- data refresh (once per day, cached on disk) ------------------------
    def refresh_data(self, force=False):
        if not force:
            cached = self._load_cache()
            if cached:
                GLib.idle_add(self.apply_data, *cached)
                return
        self._set_network_state("loading")
        threading.Thread(target=self._fetch_worker, daemon=True).start()

    def _set_network_state(self, state):
        """state: 'ok', 'offline', 'loading'"""
        GLib.idle_add(self._apply_network_state, state)

    def _apply_network_state(self, state):
        if state == "ok":
            self.net_status.set_visible(False)
            self.grid.set_visible(True)
            self.countdown.set_visible(not self._compact)
        elif state == "offline":
            self.net_status.set_visible(True)
            self.net_status.set_text("⚠ اینترنت قطع است — در حال تلاش برای اتصال...")
            self.grid.set_visible(False)
            self.countdown.set_visible(False)
        elif state == "loading":
            self.net_status.set_visible(True)
            self.net_status.set_text("⏳ در حال دریافت اوقات...")
            self.grid.set_visible(False)
            self.countdown.set_visible(False)
        return False

    def _cache_valid(self, data):
        return (
            data.get("date") == str(datetime.now().date())
            and data.get("city") == self.city
        )

    def _load_cache(self):
        try:
            with open(CACHE_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if self._cache_valid(data):
                return data["times"], data.get("hijri", ""), data.get("jalali", ""), data.get("gregorian", "")
            else:
                # cache is stale (wrong date or city) - delete it
                os.remove(CACHE_FILE)
        except Exception:
            pass
        return None

    def _save_cache(self, times, hijri, jalali, gregorian):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump({
                    "date": str(datetime.now().date()),
                    "city": self.city,
                    "times": times,
                    "hijri": hijri,
                    "jalali": jalali,
                    "gregorian": gregorian,
                }, f, ensure_ascii=False)
        except Exception:
            pass

    def _fetch_worker(self):
        city = self.city
        try:
            times, hijri, jalali, gregorian = fetch_times(city)
            self._save_cache(times, hijri, jalali, gregorian)
            GLib.idle_add(self.apply_data, times, hijri, jalali, gregorian)
            self._set_network_state("ok")
            # schedule next retry check only if we were offline
            if self._offline_retry_id is not None:
                GLib.source_remove(self._offline_retry_id)
                self._offline_retry_id = None
        except Exception as e:
            GLib.idle_add(self._on_fetch_error, str(e))

    def _on_fetch_error(self, msg):
        # if we have cached data for today, show it SILENTLY (no offline message)
        cached = self._load_cache()
        if cached:
            self.apply_data(*cached)
            # don't show offline indicator since we have valid data
            self._set_network_state("ok")
        else:
            self._set_network_state("offline")
        # start periodic retry if not already running
        if self._offline_retry_id is None:
            self._offline_retry_id = GLib.timeout_add_seconds(30, self._retry_if_online)
        return False

    def _retry_if_online(self):
        """Called periodically when offline. Tries to fetch; if success, stops retry."""
        threading.Thread(target=self._fetch_worker, daemon=True).start()
        return True  # keep timer running until fetch succeeds

    def apply_data(self, times, hijri="", jalali="", gregorian=""):
        self.times = times
        self.fetch_date = datetime.now().date()
        short = self.city["name"].split(" , ")[0].strip()
        self.title.set_text(f"اوقات شرعی {short}")
        self.subtitle.set_text("")
        if jalali or hijri or gregorian:
            self.datelabel.set_text(to_fa(" • ".join(x for x in (jalali, hijri, gregorian) if x)))
        self.datelabel.set_visible(bool(jalali or hijri or gregorian))
        for key in ORDER:
            self.rows[key][1].set_text(to_fa(times[key]))
        self.update_highlight()
        return False

    def update_highlight(self):
        if not self.times:
            return
        now = datetime.now()
        for key in ORDER:
            ctx = self.rows[key][0].get_style_context()
            ctx.remove_class("next")
        k, dt = next_event(self.times, now)
        self.rows[k][0].get_style_context().add_class("next")
        diff = max(0, int((dt - now).total_seconds()))
        h, rem = divmod(diff, 3600)
        m, s = divmod(rem, 60)
        self.rows[k][2].set_text(
            f"تا {to_fa(f'{h:02d}:{m:02d}:{s:02d}')}"
        )
        self._update_row_visibility(k)
        self._update_row_timers(k)

    # ---- per-second tick -----------------------------------------------------
    def tick(self):
        now = datetime.now()
        if self.times and now.date() != self.fetch_date:
            self.refresh_data(force=True)
        if self.times:
            self.update_highlight()
            k, dt = next_event(self.times, now)
            diff = int((dt - now).total_seconds())
            h, rem = divmod(diff, 3600)
            m, s = divmod(rem, 60)
            self.countdown.set_text(
                f"تا {LABELS[k]}:  {to_fa(f'{h:02d}:{m:02d}:{s:02d}')}"
            )
        return True


if __name__ == "__main__":
    AzanWidget()
    Gtk.main()