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
    """Live city search — same data the site's combo uses. Returns list of dicts."""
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
    """Fetch the six prayer times + hijri/jalali dates for a city (JSON API).

    Returns (times: dict key->'HH:MM', hijri: str, jalali: str).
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
    return times, hijri, jalali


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
.subtitle { font-size: 11px; color: #b7c4bc; margin-top: 2px; }
.row { margin-top: 8px; }
.name { font-size: 14px; color: #f2f7f3; }
.time { font-size: 15px; color: #d8f0e6; }
.row.next .name { color: #ffd27f; font-weight: bold; }
.row.next .time { color: #ffd27f; font-weight: bold; }
.countdown { font-size: 12px; color: #ffd27f; margin-top: 10px; }
.footer { font-size: 10px; color: #8a988f; margin-top: 8px; }
.city-search {
    margin-top: 10px; font-size: 14px;
    background: #2b3532; color: #ffffff;
    border: 1px solid #4a6b60; border-radius: 8px;
    padding: 5px 9px;
}
.city-search text { color: #ffffff; }
.city-search image { color: #ffffff; }
.result-item { padding: 5px 10px; }
.result-item label { color: #f2f7f3; }
.result-item:hover { background: #3a4f49; }
popover { background: #1b211f; }
popover label { color: #f2f7f3; }
"""


class AzanWidget(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.set_decorated(False)
        self.set_keep_above(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(True)
        self.set_app_paintable(True)
        try:
            self.stick()
        except Exception:
            pass

        self.screen = Gdk.Screen.get_default()
        self.provider = Gtk.CssProvider()
        self.provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.screen, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.get_style_context().add_class("card")
        self.card.set_direction(Gtk.TextDirection.LTR)

        self.city = dict(DEFAULT_CITY)
        self._ready = False
        self._selecting = False
        self._search_timer = None

        self.title = Gtk.Label()
        self.title.get_style_context().add_class("title")
        self.title.set_xalign(1)
        self.subtitle = Gtk.Label()
        self.subtitle.get_style_context().add_class("subtitle")
        self.subtitle.set_xalign(1)
        self.datelabel = Gtk.Label()
        self.datelabel.get_style_context().add_class("subtitle")
        self.datelabel.set_xalign(1)

        # Live city search (same as the site's combo).
        self.search = Gtk.Entry()
        self.search.get_style_context().add_class("city-search")
        self.search.set_placeholder_text("جستجوی شهر…")
        self.search.connect("changed", self.on_search_changed)
        self.search.connect("button-press-event", self._focus_search)
        self.search.connect("focus-out-event", self._unfocus_search)

        self.popover = Gtk.Popover.new(self.search)
        self.result_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.result_box.set_size_request(230, -1)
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
            rowbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=30)
            rowbox.set_hexpand(True)
            rowbox.pack_start(tm, False, False, 0)
            rowbox.pack_start(name, True, True, 0)
            rowbox.get_style_context().add_class("row")
            grid.attach(rowbox, 0, i, 1, 1)
            self.rows[key] = (rowbox, tm)

        self.countdown = Gtk.Label()
        self.countdown.get_style_context().add_class("countdown")
        self.countdown.set_xalign(1)
        self.footer = Gtk.Label(label="راست‌کلیک برای خروج • برای جابجایی بکشید")
        self.footer.get_style_context().add_class("footer")
        self.footer.set_xalign(1)

        self.card.pack_start(self.title, False, True, 0)
        self.card.pack_start(self.subtitle, False, True, 0)
        self.card.pack_start(self.datelabel, False, True, 0)
        self.card.pack_start(self.search, False, True, 0)
        self.card.pack_start(grid, True, True, 0)
        self.card.pack_start(self.countdown, False, True, 0)
        self.card.pack_start(self.footer, False, True, 0)
        self.add(self.card)

        self.times = None
        self.fetch_date = None
        self.drag_start = None

        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_button_press)
        self.connect("button-release-event", self.on_button_release)
        self.connect("motion-notify-event", self.on_motion)
        self.connect("map", self.on_map)
        self.connect("destroy", Gtk.main_quit)

        self.restore_position()
        self._selecting = True
        self.search.set_text(self.city["name"])
        self._selecting = False
        self._ready = True
        self.show_all()

        self.refresh_data()
        GLib.timeout_add_seconds(1, self.tick)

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

    # ---- dragging + context menu --------------------------------------------
    def on_button_press(self, widget, ev):
        if ev.button == 1:
            self.drag_start = (ev.x_root, ev.y_root, *self.get_position())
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
    def _focus_search(self, widget, ev):
        # Temporarily lift above other windows so the entry can take focus.
        self.set_keep_above(True)
        win = self.get_window()
        if win is not None:
            win.raise_()
        self.search.grab_focus()
        return False

    def _unfocus_search(self, widget, ev):
        # If the dropdown is open, keep focus in the entry instead of dropping
        # the window back to the desktop layer (which would hide the popover).
        if self.popover.get_visible():
            self.search.grab_focus()
            return False
        self.set_keep_above(False)
        win = self.get_window()
        if win is not None:
            try:
                win.set_keep_below(True)
            except Exception:
                pass
            win.lower()
        return False

    def on_search_changed(self, entry):
        if self._selecting or not self._ready:
            return
        text = entry.get_text().strip()
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = None
        if len(text) < 2:
            self.popover.hide()
            return
        self._search_timer = GLib.timeout_add(350, self._run_search, text)

    def _run_search(self, text):
        self._search_timer = None
        threading.Thread(target=self._search_worker, args=(text,), daemon=True).start()
        return False

    def _search_worker(self, text):
        try:
            results = search_cities(text)
            GLib.idle_add(self._fill_results, results)
        except Exception:
            GLib.idle_add(self._fill_results, [])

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
        # keep keyboard focus in the entry so it can still be edited/cleared
        self.search.grab_focus()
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
        threading.Thread(target=self._fetch_worker, daemon=True).start()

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
                return data["times"], data.get("hijri", ""), data.get("jalali", "")
        except Exception:
            pass
        return None

    def _save_cache(self, times, hijri, jalali):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump({
                    "date": str(datetime.now().date()),
                    "city": self.city,
                    "times": times,
                    "hijri": hijri,
                    "jalali": jalali,
                }, f, ensure_ascii=False)
        except Exception:
            pass

    def _fetch_worker(self):
        city = self.city
        try:
            times, hijri, jalali = fetch_times(city)
            self._save_cache(times, hijri, jalali)
            GLib.idle_add(self.apply_data, times, hijri, jalali)
        except Exception as e:
            GLib.idle_add(self.show_error, str(e))

    def apply_data(self, times, hijri="", jalali=""):
        self.times = times
        self.fetch_date = datetime.now().date()
        short = self.city["name"].split(" , ")[0].strip()
        self.title.set_text(f"اوقات شرعی {short}")
        self.subtitle.set_text("")
        if jalali or hijri:
            self.datelabel.set_text(to_fa(" • ".join(x for x in (jalali, hijri) if x)))
        self.datelabel.set_visible(bool(jalali or hijri))
        for key in ORDER:
            self.rows[key][1].set_text(to_fa(times[key]))
        self.update_highlight()
        return False

    def show_error(self, msg):
        self.subtitle.set_text(f"خطا در دریافت داده: {msg}")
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