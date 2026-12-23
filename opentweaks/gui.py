"""tkinter window: sidebar navigation with Tweaks, Benchmark, Timer, Booster and About pages."""
from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import psutil

from . import __version__, bench, booster, engine, instance, reg, secure, timer

REPO_URL = "https://github.com/roshansrikanth21/OpenTweaks"

# ------------------------------------------------------------------ palette
BG = "#0d1015"         # window
SIDEBAR = "#11151b"
SURFACE = "#161b22"    # cards
SURFACE2 = "#1d232c"   # hover, inputs
BORDER = "#242b36"
FG = "#e8ebf1"
DIM = "#8b93a1"
MUTED = "#5d6573"
ACCENT = "#5b8cff"
ACCENT_HOVER = "#4a7cf0"
ACCENT_TINT = "#1a2645"
GREEN, AMBER, RED = "#3ecf8e", "#f5b84a", "#ff6b6b"
TINT = {GREEN: "#11271e", AMBER: "#2b2313", RED: "#2c1619", ACCENT: ACCENT_TINT, MUTED: "#1d222a"}

RISK_COLOR = {"low": GREEN, "medium": AMBER, "high": RED}
EVIDENCE = {"proven": ("Proven", GREEN), "situational": ("Situational", ACCENT),
            "weak": ("Weak evidence", MUTED)}
RESTART_TEXT = {"reboot": "Restart needed", "logoff": "Sign-out needed", "none": ""}

# Segoe Fluent Icons (Windows 11) / Segoe MDL2 Assets (Windows 10) code points
G = {"tweaks": "", "bench": "", "timer": "", "boost": "",
     "about": "", "search": "", "undo": "", "shield": "",
     "check": "", "refresh": "", "play": "", "stop": "",
     "folder": "", "link": "", "warn": "", "save": "",
     "import": "", "admin": "", "flask": ""}


def _assets() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parent.parent
    return root / "opentweaks" / "assets"


def relaunch_as_admin() -> bool:
    """False if the user said no at the UAC prompt."""
    if getattr(sys, "frozen", False):
        exe, params = sys.executable, ""
    else:
        exe, params = sys.executable, "-m opentweaks gui"
    cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, cwd, 1)
    return r > 32


def _dark_titlebar(root: tk.Tk) -> None:
    """Ask Windows for a dark title bar that matches the window (Windows 10 20H1+ / 11)."""
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)
        r, g, b = (int(SIDEBAR[i:i + 2], 16) for i in (1, 3, 5))
        color = ctypes.c_int(r | g << 8 | b << 16)
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), 4)
    except (AttributeError, OSError):
        pass


def _recolor(widget: tk.Misc, bg: str) -> None:
    """Change the background of a widget and its children, skipping badges."""
    if getattr(widget, "keep_bg", False):
        return
    try:
        widget.configure(bg=bg)
    except tk.TclError:
        pass
    for c in widget.winfo_children():
        _recolor(c, bg)


def _inside(widget: tk.Misc, e) -> bool:
    w = widget.winfo_containing(e.x_root, e.y_root)
    return w is not None and str(w).startswith(str(widget))


# ------------------------------------------------------------------ widgets
class Fonts:
    def __init__(self):
        fams = set(tkfont.families())
        self.icon = "Segoe Fluent Icons" if "Segoe Fluent Icons" in fams else "Segoe MDL2 Assets"
        self.h1 = ("Segoe UI Semibold", 19)
        self.h2 = ("Segoe UI Semibold", 12)
        self.h3 = ("Segoe UI Semibold", 10)
        self.body = ("Segoe UI", 10)
        self.small = ("Segoe UI", 9)
        self.tiny = ("Segoe UI Semibold", 8)
        self.stat = ("Segoe UI Semibold", 18)
        self.mono = ("Cascadia Mono", 9) if "Cascadia Mono" in fams else ("Consolas", 9)
        self.brand = ("Segoe UI Semibold", 13)


class Btn(tk.Frame):
    KINDS = {  # base, hover, fg
        "primary": (ACCENT, ACCENT_HOVER, "#ffffff"),
        "secondary": (SURFACE2, "#262d38", FG),
        "danger": ("#2a1a1e", "#3a2026", RED),
        "ghost": (None, SURFACE2, DIM),
        "chip": (SURFACE, SURFACE2, DIM),
        "chip-on": (ACCENT_TINT, ACCENT_TINT, "#a9c1ff"),
    }

    def __init__(self, parent, text, command=None, kind="secondary", icon=None, fonts=None, pad=(14, 7)):
        self.fonts = fonts
        self.command = command
        self.enabled = True
        self.kind = kind
        self.parent_bg = parent.cget("bg")
        super().__init__(parent, cursor="hand2")
        self.icon_lbl = None
        if icon:
            self.icon_lbl = tk.Label(self, text=icon, font=(fonts.icon, 10))
            self.icon_lbl.pack(side="left", padx=(pad[0] - 2, 0), pady=pad[1])
        self.text_lbl = tk.Label(self, text=text, font=fonts.h3)
        self.text_lbl.pack(side="left", padx=(8 if icon else pad[0], pad[0]), pady=pad[1])
        for w in (self, self.text_lbl, self.icon_lbl):
            if w is not None:
                w.bind("<Button-1>", self._click)
                w.bind("<Enter>", lambda e: self._paint(True))
                w.bind("<Leave>", lambda e: None if _inside(self, e) else self._paint(False))
        self._paint(False)

    def _colors(self):
        base, hover, fg = self.KINDS[self.kind]
        return base or self.parent_bg, hover, fg

    def _paint(self, hover):
        base, hv, fg = self._colors()
        if not self.enabled:
            bg, fg = (base if self.kind != "primary" else "#2a3550"), MUTED
        else:
            bg = hv if hover else base
        for w in (self, self.text_lbl, self.icon_lbl):
            if w is not None:
                w.configure(bg=bg)
                if w is not self:
                    w.configure(fg=fg)

    def _click(self, _e):
        if self.enabled and self.command:
            self.command()

    def set(self, text=None, kind=None, enabled=None, icon=None):
        if text is not None:
            self.text_lbl.configure(text=text)
        if icon is not None and self.icon_lbl is not None:
            self.icon_lbl.configure(text=icon)
        if kind is not None:
            self.kind = kind
        if enabled is not None:
            self.enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
        self._paint(False)


def badge(parent, text, color, fonts, bg=None):
    lbl = tk.Label(parent, text=f" {text} ", fg=color, bg=bg or TINT.get(color, SURFACE2),
                   font=fonts.tiny, padx=4, pady=1)
    lbl.keep_bg = True
    return lbl


class Scrollable(tk.Frame):
    def __init__(self, parent, bg):
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        style = ("Surface" if bg == SURFACE else "Bg") + ".Thin.Vertical.TScrollbar"
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview, style=style)
        self._bar_shown = True
        self.inner = tk.Frame(self.canvas, bg=bg)
        self.inner.bind("<Configure>", self._sync)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: (self.canvas.itemconfigure(self._win, width=e.width),
                                                   self._sync()))
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.bar.pack(side="right", fill="y")
        self.canvas.bind_all("<MouseWheel>", self._wheel, add="+")

    def _sync(self, _e=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        fits = self.inner.winfo_reqheight() <= self.canvas.winfo_height()
        if fits:
            self.canvas.yview_moveto(0)
        if fits and self._bar_shown:
            self.bar.pack_forget()
            self._bar_shown = False
        elif not fits and not self._bar_shown:
            self.bar.pack(side="right", fill="y", before=self.canvas)
            self._bar_shown = True

    def _wheel(self, e):
        w = self.winfo_containing(e.x_root, e.y_root)
        if w is not None and str(w).startswith(str(self.canvas)):
            if self.inner.winfo_reqheight() > self.canvas.winfo_height():
                self.canvas.yview_scroll(int(-e.delta / 120), "units")


# ------------------------------------------------------------------ app
class App:
    PAGES = (("tweaks", "Tweaks"), ("bench", "Benchmark"), ("timer", "Timer"),
             ("boost", "Booster"), ("about", "About"))

    def __init__(self, root: tk.Tk, lock: instance.Lock | None = None):
        self.root = root
        self.lock = lock
        self.f = Fonts()
        self.eng = engine.Engine()
        self.admin = engine.is_admin() or reg.sandboxed()
        self.can_save = True  # without admin, the undo file is read-only once an admin run locked it
        if not self.admin:
            try:
                self.eng.state.check_writable()
            except engine.StateError:
                self.can_save = False
        self.category = "All"
        self.query = tk.StringVar()
        self.selected: str | None = None
        self.rows: dict[str, dict] = {}
        self.booster: booster.Booster | None = None
        self.timer_hold: timer.Hold | None = None
        self._timer_measured = False
        self._load_images()

        root.title(f"OpenTweaks {__version__}" + ("  [sandbox]" if reg.sandboxed() else ""))
        root.geometry("1200x780")
        root.minsize(1020, 640)
        root.configure(bg=BG)
        self._style()
        _dark_titlebar(root)

        self._sidebar()
        self.content = tk.Frame(root, bg=BG)
        self.content.pack(side="left", fill="both", expand=True)
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        self.pages: dict[str, tk.Frame] = {}
        for key, _ in self.PAGES:
            page = tk.Frame(self.content, bg=BG, padx=28, pady=22)
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = page
        self._tweaks_page(self.pages["tweaks"])
        self._bench_page(self.pages["bench"])
        self._timer_page(self.pages["timer"])
        self._booster_page(self.pages["boost"])
        self._about_page(self.pages["about"])
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.show("tweaks")
        self.refresh()
        self._check_device_guard()
        if lock and lock.held and (n := booster.resume_leftovers(self._blog)):
            self.toast(f"Resumed {n} app process(es) the booster had left paused.", GREEN, G["boost"])
        if self.eng.notices():
            root.after(300, self._show_notices)

    def _show_notices(self):
        messagebox.showwarning("OpenTweaks", "\n\n".join(self.eng.notices()))
        for d in secure.recoverable:
            if messagebox.askyesno("Undo backups found", (
                    f"{d}\n\nThis folder has undo backups. Add them to the list, so you can undo those "
                    "tweaks?\n\nOnly say Yes if the folder is yours, for example because you moved it to "
                    "another drive or ran OpenTweaks from another account.")):
                self._import_undo(d)

    def import_undo(self):
        p = filedialog.askopenfilename(title="Undo file (state.json) from an older data folder",
                                       filetypes=[("Undo file", "*.json")])
        if p:
            self._import_undo(Path(p))

    def _import_undo(self, path):
        try:
            added = self.eng.import_undo(path)
        except (OSError, ValueError) as e:
            messagebox.showerror("Undo backups", str(e))
            return
        self._paint_states()
        self.toast(f"Added undo backups for {len(added)} tweak(s)." if added else
                   "Nothing new in that file.", GREEN if added else ACCENT)

    def _check_device_guard(self):
        """Asks Windows, off the UI thread, whether VBS / Memory Integrity are really
        off, then repaints the tweaks that depend on it."""
        if reg.sandboxed():
            return
        th = threading.Thread(target=engine.device_guard, daemon=True)
        th.start()

        def poll():
            if th.is_alive():
                self.root.after(250, poll)
            elif any(self.eng.pending(t, wait=False) for t in self.eng.catalog if t.verify):
                self._paint_states()
        self.root.after(250, poll)

    # ---------------------------------------------------------------- setup
    def _load_images(self):
        scale = self.root.winfo_fpixels("1i") / 96
        sfx = "@2x" if scale >= 1.4 else ""
        a = _assets()
        self.img = {}
        for st in ("on", "off", "partial", "na"):
            self.img[st] = tk.PhotoImage(file=str(a / f"switch_{st}{sfx}.png"))
        self.img["logo"] = tk.PhotoImage(file=str(a / f"logo{sfx}.png"))
        self.img["big"] = tk.PhotoImage(file=str(a / f"logo_lg{sfx}.png"))

    def _style(self):
        s = ttk.Style()
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, fieldbackground=SURFACE2, font=self.f.body,
                    bordercolor=BORDER, lightcolor=SURFACE2, darkcolor=SURFACE2, troughcolor=SURFACE,
                    selectbackground=ACCENT_TINT, selectforeground=FG, insertcolor=FG)
        s.layout("Thin.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        s.configure("Thin.Vertical.TScrollbar", background="#2a313c", troughcolor=BG, borderwidth=0,
                    arrowsize=8, width=8, relief="flat", gripcount=0)
        s.map("Thin.Vertical.TScrollbar", background=[("active", "#3a4250"), ("pressed", "#46505f")])
        s.configure("Bg.Thin.Vertical.TScrollbar", troughcolor=BG)
        s.configure("Surface.Thin.Vertical.TScrollbar", troughcolor=SURFACE)
        s.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=FG,
                    rowheight=30, borderwidth=0, font=self.f.body)
        s.map("Treeview", background=[("selected", ACCENT_TINT)], foreground=[("selected", FG)])
        s.configure("Treeview.Heading", background=SURFACE2, foreground=DIM, relief="flat",
                    font=self.f.tiny, padding=(8, 6), borderwidth=0)
        s.map("Treeview.Heading", background=[("active", SURFACE2)])
        s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        for w in ("TCombobox", "TSpinbox"):
            s.configure(w, fieldbackground=SURFACE2, background=SURFACE2, foreground=FG,
                        arrowcolor=DIM, bordercolor=BORDER, lightcolor=SURFACE2, darkcolor=SURFACE2,
                        padding=(8, 5), insertcolor=FG)
            s.map(w, fieldbackground=[("readonly", SURFACE2)], bordercolor=[("focus", ACCENT)],
                  lightcolor=[("focus", SURFACE2)], darkcolor=[("focus", SURFACE2)])
        self.root.option_add("*TCombobox*Listbox.background", SURFACE2)
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_TINT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", FG)
        self.root.option_add("*TCombobox*Listbox.font", self.f.body)
        self.root.option_add("*TCombobox*Listbox.borderWidth", 0)

    # ---------------------------------------------------------------- shared pieces
    def card(self, parent, **kw) -> tk.Frame:
        return tk.Frame(parent, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER,
                        highlightcolor=BORDER, **kw)

    def btn(self, parent, text, command=None, kind="secondary", icon=None, **kw) -> Btn:
        return Btn(parent, text, command, kind, icon, self.f, **kw)

    def header(self, page, title, subtitle) -> tk.Frame:
        """Page title on the left; returns the frame on the right for buttons."""
        h = tk.Frame(page, bg=BG)
        h.pack(fill="x", pady=(0, 18))
        right = tk.Frame(h, bg=BG)
        right.pack(side="right", anchor="n", pady=4)
        left = tk.Frame(h, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text=title, font=self.f.h1, fg=FG, bg=BG).pack(anchor="w")
        sub = tk.Label(left, text=subtitle, font=self.f.body, fg=DIM, bg=BG, justify="left",
                       anchor="w", wraplength=640)
        sub.pack(anchor="w", fill="x", pady=(2, 0))
        left.bind("<Configure>", lambda e: sub.configure(wraplength=min(680, max(200, e.width - 8))))
        return right

    def section(self, parent, text, bg=SURFACE):
        tk.Label(parent, text=text.upper(), font=self.f.tiny, fg=MUTED, bg=bg).pack(anchor="w")

    def stat(self, parent, label, col) -> tuple[tk.Label, tk.Label]:
        c = self.card(parent, padx=16, pady=12)
        c.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 6, 0 if col == 3 else 6))
        tk.Label(c, text=label.upper(), font=self.f.tiny, fg=MUTED, bg=SURFACE).pack(anchor="w")
        v = tk.Label(c, text="–", font=self.f.stat, fg=FG, bg=SURFACE)
        v.pack(anchor="w", pady=(2, 0))
        sub = tk.Label(c, text="", font=self.f.small, fg=DIM, bg=SURFACE)
        sub.pack(anchor="w")
        return v, sub

    def toast(self, text, color=GREEN, icon=G["check"]):
        t = tk.Frame(self.content, bg=SURFACE2, highlightthickness=1, highlightbackground=BORDER)
        tk.Label(t, text=icon, font=(self.f.icon, 11), fg=color, bg=SURFACE2).pack(side="left", padx=(14, 8), pady=11)
        tk.Label(t, text=text, font=self.f.body, fg=FG, bg=SURFACE2, justify="left",
                 wraplength=380).pack(side="left", padx=(0, 16), pady=11)
        t.place(relx=1.0, rely=1.0, x=-24, y=-24, anchor="se")
        t.lift()
        self.root.after(3800, t.destroy)

    def busy(self, on: bool):
        self.root.configure(cursor="watch" if on else "")
        self.root.update_idletasks()

    # ---------------------------------------------------------------- sidebar
    def _sidebar(self):
        sb = tk.Frame(self.root, bg=SIDEBAR, width=220)
        sb.pack(side="left", fill="y")
        sb.pack_propagate(False)
        tk.Frame(self.root, bg=BORDER, width=1).pack(side="left", fill="y")

        brand = tk.Frame(sb, bg=SIDEBAR)
        brand.pack(fill="x", padx=18, pady=(22, 26))
        tk.Label(brand, image=self.img["logo"], bg=SIDEBAR).pack(side="left")
        txt = tk.Frame(brand, bg=SIDEBAR)
        txt.pack(side="left", padx=10)
        tk.Label(txt, text="OpenTweaks", font=self.f.brand, fg=FG, bg=SIDEBAR).pack(anchor="w")
        tk.Label(txt, text=f"v{__version__} · open source", font=self.f.small, fg=MUTED,
                 bg=SIDEBAR).pack(anchor="w")

        self.nav: dict[str, dict] = {}
        for key, label in self.PAGES:
            row = tk.Frame(sb, bg=SIDEBAR, cursor="hand2")
            row.pack(fill="x", padx=10, pady=1)
            bar = tk.Frame(row, bg=SIDEBAR, width=3)
            bar.pack(side="left", fill="y")
            ic = tk.Label(row, text=G[key], font=(self.f.icon, 12), fg=DIM, bg=SIDEBAR)
            ic.pack(side="left", padx=(12, 12), pady=9)
            tx = tk.Label(row, text=label, font=self.f.h3, fg=DIM, bg=SIDEBAR)
            tx.pack(side="left")
            self.nav[key] = {"row": row, "bar": bar, "icon": ic, "text": tx}
            for w in (row, ic, tx):
                w.bind("<Button-1>", lambda e, k=key: self.show(k))
                w.bind("<Enter>", lambda e, k=key: self._nav_paint(k, hover=True))
                w.bind("<Leave>", lambda e, k=key, r=row: None if _inside(r, e) else self._nav_paint(k))

        # mode card at the bottom
        mode = tk.Frame(sb, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER, padx=14, pady=12)
        mode.pack(side="bottom", fill="x", padx=14, pady=16)
        if reg.sandboxed():
            title, color, icon, text = ("Sandbox mode", AMBER, G["flask"],
                                        "Changes go to a test registry key. Windows is not touched.")
        elif engine.is_admin():
            title, color, icon, text = ("Administrator", GREEN, G["shield"],
                                        "All tweaks are available.")
        else:
            title, color, icon, text = ("Limited mode", RED, G["warn"],
                                        "Machine-wide tweaks are locked until you restart as admin."
                                        if self.can_save else "Read-only until you restart as admin.")
        top = tk.Frame(mode, bg=SURFACE)
        top.pack(fill="x")
        tk.Label(top, text=icon, font=(self.f.icon, 11), fg=color, bg=SURFACE).pack(side="left")
        tk.Label(top, text=title, font=self.f.h3, fg=color, bg=SURFACE).pack(side="left", padx=8)
        tk.Label(mode, text=text, font=self.f.small, fg=DIM, bg=SURFACE, wraplength=168,
                 justify="left").pack(anchor="w", pady=(6, 0))
        if not self.admin:
            self.btn(mode, "Restart as admin", self.restart_as_admin, "primary", G["admin"]).pack(
                fill="x", pady=(10, 0))

    def _nav_paint(self, key, hover=False):
        n = self.nav[key]
        active = key == getattr(self, "current", None)
        bg = SURFACE2 if active else ("#161b22" if hover else SIDEBAR)
        for w in ("row", "icon", "text"):
            n[w].configure(bg=bg)
        n["bar"].configure(bg=ACCENT if active else bg)
        n["icon"].configure(fg=ACCENT if active else (FG if hover else DIM))
        n["text"].configure(fg=FG if active or hover else DIM)

    def show(self, key):
        self.current = key
        self.pages[key].tkraise()
        for k in self.nav:
            self._nav_paint(k)
        if key == "timer" and not self._timer_measured:
            self._timer_measured = True
            self.timer_measure()
        if key == "bench":
            self._bench_refresh()

    # ---------------------------------------------------------------- tweaks page
    def _tweaks_page(self, page):
        right = self.header(page, "Tweaks", "Every change is saved before it's made, and Undo puts it back exactly.")
        self.btn(right, "Apply safe set", lambda: self.apply_preset("safe"), "primary", G["check"]).pack(side="right")
        self.btn(right, "Balanced set", lambda: self.apply_preset("balanced")).pack(side="right", padx=8)
        self.btn(right, "Undo all", self.undo_all, "danger", G["undo"]).pack(side="right")
        self.btn(right, "Restore point", self.restore_point, "ghost", G["shield"]).pack(side="right", padx=8)

        stats = tk.Frame(page, bg=BG)
        stats.pack(fill="x", pady=(0, 16))
        for i in range(4):
            stats.grid_columnconfigure(i, weight=1, uniform="stat")
        self.s_on = self.stat(stats, "Active tweaks", 0)
        self.s_ours = self.stat(stats, "Applied by OpenTweaks", 1)
        self.s_safe = self.stat(stats, "Safe set remaining", 2)
        self.s_build = self.stat(stats, "Windows", 3)

        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", pady=(0, 12))
        sbox = tk.Frame(bar, bg=SURFACE2, highlightthickness=1, highlightbackground=BORDER,
                        highlightcolor=ACCENT)
        sbox.pack(side="left")
        tk.Label(sbox, text=G["search"], font=(self.f.icon, 10), fg=MUTED, bg=SURFACE2).pack(side="left", padx=(10, 6))
        self.search = tk.Entry(sbox, textvariable=self.query, bg=SURFACE2, fg=FG, insertbackground=FG,
                               relief="flat", font=self.f.body, width=26, bd=0)
        self.search.pack(side="left", ipady=6, padx=(0, 10))
        self._placeholder(self.search, "Search tweaks")
        self.query.trace_add("write", lambda *_: self._render_rows())
        chips = tk.Frame(bar, bg=BG)
        chips.pack(side="left", padx=(12, 0))
        self.chips: dict[str, Btn] = {}
        for c in ["All"] + list(dict.fromkeys(t.category for t in self.eng.catalog)):
            b = self.btn(chips, c, lambda c=c: self.set_category(c), "chip", pad=(11, 5))
            b.pack(side="left", padx=(0, 6))
            self.chips[c] = b
        self.set_category("All", render=False)

        body = tk.Frame(page, bg=BG)
        body.pack(fill="both", expand=True)
        self.detail_box = self.card(body, width=350)
        self.detail_box.pack(side="right", fill="y", padx=(14, 0))
        self.detail_box.pack_propagate(False)
        self.detail = Scrollable(self.detail_box, SURFACE)
        self.detail.pack(fill="both", expand=True, padx=(18, 12), pady=16)
        self.list = Scrollable(body, BG)
        self.list.pack(side="left", fill="both", expand=True)
        self.empty = tk.Label(self.list.inner, text="No tweaks match.", font=self.f.body, fg=MUTED, bg=BG)
        self._detail_empty()

    def _placeholder(self, entry: tk.Entry, text: str):
        self._ph_active = True
        self._ph_text = text

        def show():
            if not entry.get():
                self._ph_active = True
                entry.insert(0, text)
                entry.configure(fg=MUTED)

        def hide(_e=None):
            if self._ph_active:
                self._ph_active = False
                entry.delete(0, "end")
                entry.configure(fg=FG)

        entry.bind("<FocusIn>", hide)
        entry.bind("<FocusOut>", lambda e: show())
        entry.bind("<Escape>", lambda e: (entry.delete(0, "end"), self.root.focus()))
        self._ph_active = False
        show()

    def _search_text(self) -> str:
        text = self.query.get()
        if self._ph_active and text == self._ph_text:
            return ""
        return text.strip().lower()

    def set_category(self, cat, render=True):
        self.category = cat
        for c, b in self.chips.items():
            b.set(kind="chip-on" if c == cat else "chip")
        if render:
            self._render_rows()

    def _render_rows(self):
        if not hasattr(self, "list"):
            return
        for w in self.list.inner.winfo_children():
            if w is not self.empty:
                w.destroy()
        self.rows.clear()
        q = self._search_text()
        shown = 0
        for t in self.eng.catalog:
            if self.category != "All" and t.category != self.category:
                continue
            if q and q not in f"{t.name} {t.description} {t.id} {t.category}".lower():
                continue
            self._row(t)
            shown += 1
        if shown:
            self.empty.pack_forget()
        else:
            self.empty.pack(pady=40)
        self._paint_states()
        self.list.canvas.yview_moveto(0)

    def _row(self, t: engine.Tweak):
        sel = t.id == self.selected
        r = tk.Frame(self.list.inner, bg=SURFACE, highlightthickness=1, cursor="hand2",
                     highlightbackground=ACCENT if sel else BORDER, highlightcolor=ACCENT if sel else BORDER)
        r.pack(fill="x", padx=(0, 10), pady=(0, 8))
        sw = tk.Label(r, bg=SURFACE, cursor="hand2", image=self.img["off"])
        sw.pack(side="left", padx=(16, 14), pady=16)
        sw.bind("<Button-1>", lambda e, i=t.id: self.toggle(i))

        risk = badge(r, f"{t.risk.upper()} RISK", RISK_COLOR[t.risk], self.f)
        risk.pack(side="right", padx=16)

        body = tk.Frame(r, bg=SURFACE)
        body.pack(side="left", fill="x", expand=True, pady=11)
        tk.Label(body, text=t.name, font=self.f.h3, fg=FG, bg=SURFACE, anchor="w").pack(anchor="w")
        meta = tk.Frame(body, bg=SURFACE)
        meta.pack(anchor="w", pady=(3, 0))
        ev_text, ev_color = EVIDENCE[t.evidence]
        parts = [(t.category, DIM), (f"Impact {t.impact}", DIM), (ev_text, ev_color)]
        if t.restart != "none":
            parts.append((RESTART_TEXT[t.restart], AMBER))
        if t.default_off_reason:
            parts.append(("Not in sets", MUTED))
        for i, (txt, col) in enumerate(parts):
            if i:
                tk.Label(meta, text="·", font=self.f.small, fg=MUTED, bg=SURFACE).pack(side="left", padx=5)
            tk.Label(meta, text=txt, font=self.f.small, fg=col, bg=SURFACE).pack(side="left")

        def click(_e, tid=t.id):
            self.select(tid)

        def enter(_e):
            _recolor(r, SURFACE2)

        def leave(e):
            if not _inside(r, e):
                _recolor(r, SURFACE)

        for w in [r, body, meta] + list(body.winfo_children()) + list(meta.winfo_children()):
            w.bind("<Button-1>", click)
        for w in [r, sw, body, meta, risk] + list(body.winfo_children()) + list(meta.winfo_children()):
            w.bind("<Enter>", enter, add="+")
            w.bind("<Leave>", leave, add="+")
        self.rows[t.id] = {"frame": r, "switch": sw}

    def _locked(self, t, s) -> bool:
        return s == "n/a" or not self.can_save or (t.needs_admin and not self.admin)

    def _paint_states(self):
        states = {t.id: self.eng.status(t) for t in self.eng.catalog}
        self.states = states
        for tid, row in self.rows.items():
            t = self.eng.by_id[tid]
            s = states[tid]
            locked = self._locked(t, s)
            img = "na" if s == "n/a" or (locked and s == "off") else s
            if s == "on" and self.eng.pending(t, wait=False):
                img = "partial"  # set, but Windows still has the feature running
            row["switch"].configure(image=self.img[img], cursor="arrow" if locked else "hand2")
        total = len(self.eng.catalog)
        on = sum(s == "on" for s in states.values())
        ours = len(self.eng.state.ids())
        safe_left = sum(1 for t in self.eng.preset("safe") if states[t.id] not in ("on", "n/a"))
        self.s_on[0].configure(text=f"{on} / {total}")
        self.s_on[1].configure(text="switched on right now")
        unknown = self.eng.state.read_only
        self.s_ours[0].configure(text="?" if unknown else str(ours))
        self.s_ours[1].configure(text="undo file can't be used" if unknown else
                                 "all can be undone" if ours else "nothing changed yet")
        self.s_safe[0].configure(text=str(safe_left), fg=GREEN if safe_left == 0 else FG)
        self.s_safe[1].configure(text="low-risk tweaks not on yet" if safe_left else "safe set fully on")
        self.s_build[0].configure(text=f"Build {engine.windows_build()}")
        self.s_build[1].configure(text="sandbox: test key only" if reg.sandboxed() else
                                  ("running as administrator" if engine.is_admin() else "not administrator"))
        if self.selected:
            self.show_detail(self.eng.by_id[self.selected])

    def refresh(self):
        self._render_rows()

    def select(self, tid):
        old = self.rows.get(self.selected or "")
        if old:
            old["frame"].configure(highlightbackground=BORDER, highlightcolor=BORDER)
        self.selected = tid
        new = self.rows.get(tid)
        if new:
            new["frame"].configure(highlightbackground=ACCENT, highlightcolor=ACCENT)
        self.show_detail(self.eng.by_id[tid])

    def _detail_empty(self):
        d = self.detail.inner
        tk.Label(d, text=G["tweaks"], font=(self.f.icon, 26), fg=MUTED, bg=SURFACE).pack(anchor="w", pady=(10, 10))
        tk.Label(d, text="Pick a tweak", font=self.f.h2, fg=FG, bg=SURFACE).pack(anchor="w")
        tk.Label(d, text="Click any row to see what it does, how good the evidence is, "
                         "and every registry value, service or power setting it touches.",
                 font=self.f.body, fg=DIM, bg=SURFACE, wraplength=300, justify="left").pack(anchor="w", pady=(6, 18))
        self.section(d, "Evidence ratings")
        for key, why in (("proven", "documented, with a measurable effect"),
                         ("situational", "helps on some PCs or games"),
                         ("weak", "popular, rarely measurable")):
            row = tk.Frame(d, bg=SURFACE)
            row.pack(anchor="w", pady=(6, 0))
            txt, col = EVIDENCE[key]
            badge(row, txt.upper(), col, self.f).pack(side="left")
            tk.Label(row, text=why, font=self.f.small, fg=DIM, bg=SURFACE).pack(side="left", padx=8)

    def show_detail(self, t: engine.Tweak):
        d = self.detail.inner
        for w in d.winfo_children():
            w.destroy()
        s = self.states.get(t.id) if hasattr(self, "states") else self.eng.status(t)
        tk.Label(d, text=t.category.upper(), font=self.f.tiny, fg=ACCENT, bg=SURFACE).pack(anchor="w")
        tk.Label(d, text=t.name, font=self.f.h2, fg=FG, bg=SURFACE, wraplength=300,
                 justify="left").pack(anchor="w", pady=(2, 8))
        b = tk.Frame(d, bg=SURFACE)
        b.pack(anchor="w", pady=(0, 12))
        badge(b, f"{t.risk.upper()} RISK", RISK_COLOR[t.risk], self.f).pack(side="left", padx=(0, 6))
        ev_text, ev_col = EVIDENCE[t.evidence]
        badge(b, ev_text.upper(), ev_col, self.f).pack(side="left", padx=(0, 6))
        badge(b, f"IMPACT {t.impact.upper()}", DIM, self.f, bg=SURFACE2).pack(side="left")

        tk.Label(d, text=t.description, font=self.f.body, fg=FG, bg=SURFACE, wraplength=300,
                 justify="left").pack(anchor="w")

        def callout(text, color, icon):
            box = tk.Frame(d, bg=TINT.get(color, SURFACE2), padx=10, pady=8)
            box.pack(fill="x", pady=(12, 0))
            tk.Label(box, text=icon, font=(self.f.icon, 10), fg=color, bg=box.cget("bg")).pack(side="left", anchor="n")
            tk.Label(box, text=text, font=self.f.small, fg=FG, bg=box.cget("bg"), wraplength=262,
                     justify="left").pack(side="left", padx=(8, 0))

        if t.default_off_reason:
            callout("Left out of the sets: " + t.default_off_reason, RED if t.risk == "high" else AMBER, G["warn"])
        pending = self.eng.pending(t, wait=False)
        if pending:
            callout(pending, AMBER, G["warn"])
        if t.laptop_off_reason and engine.is_laptop():
            callout("Left out of the sets on laptops: " + t.laptop_off_reason
                    + " Turn it on here if you play plugged in.", AMBER, G["warn"])
        if t.notes:
            callout(t.notes, ACCENT, G["about"])
        if t.restart != "none":
            callout(RESTART_TEXT[t.restart] + " for this to take effect.", AMBER, G["refresh"])

        tk.Frame(d, bg=SURFACE, height=14).pack()
        self.section(d, "What it changes")
        ch = tk.Frame(d, bg=BG, padx=10, pady=8)
        ch.pack(fill="x", pady=(6, 14))
        for a in (a for a in t.actions if not a.retired):
            tk.Label(ch, text=a.describe(), font=self.f.mono, fg=DIM, bg=BG, wraplength=280,
                     justify="left").pack(anchor="w", pady=1)

        ours = t.id in self.eng.state.ids()
        if self._locked(t, s):
            text, kind, en, icon = ("Not available on this PC" if s == "n/a" else "Needs administrator",
                                    "secondary", False, G["warn"])
        elif s == "on" and ours:
            text, kind, en, icon = "Undo this tweak", "danger", True, G["undo"]
        elif s == "on":
            text, kind, en, icon = "Already set this way", "secondary", False, G["check"]
        else:
            text, kind, en, icon = ("Finish applying" if s == "partial" else "Apply tweak"), "primary", True, G["check"]
        row = tk.Frame(d, bg=SURFACE)
        row.pack(anchor="w")
        self.btn(row, text, lambda: self.toggle(t.id), kind, icon).pack(side="left")
        if ours and s != "on" and self.can_save and (self.admin or not t.needs_admin):
            # Stopped part-way by an error, changed back by Windows, or no longer offered
            # on this Windows version: OpenTweaks still holds the originals, so offer to
            # put them back.
            self.btn(row, "Undo", lambda: self.undo_one(t.id), "secondary", G["undo"]).pack(
                side="left", padx=(8, 0))
        state_txt = {"on": ("On", GREEN), "off": ("Off", DIM), "partial": ("Partly on", AMBER),
                     "n/a": ("Not available", MUTED)}[s]
        if s == "on" and pending:
            state_txt = ("Set, but not in effect", AMBER)
        tk.Label(d, text=f"Current state: {state_txt[0]}" + ("  ·  changed by OpenTweaks" if ours else ""),
                 font=self.f.small, fg=state_txt[1], bg=SURFACE, wraplength=290,
                 justify="left").pack(anchor="w", pady=(8, 0))
        self.detail.canvas.yview_moveto(0)

    def toggle(self, tid: str):
        t = self.eng.by_id[tid]
        s = self.eng.status(t)
        if self._locked(t, s):
            return
        self.busy(True)
        try:
            if s == "on" and tid in self.eng.state.ids():
                r = self.eng.revert(tid)
                done = f"Undone: {t.name}"
            elif s == "on":
                messagebox.showinfo("Already on", f"'{t.name}' was already set this way before OpenTweaks, "
                                                  "so there is nothing of ours to undo.")
                return
            else:
                if t.risk == "high" and not messagebox.askyesno(
                        "High-risk tweak", f"{t.name}\n\n{t.default_off_reason}\n\nApply it anyway?"):
                    return
                r = self.eng.apply(tid)
                done = f"Applied: {t.name}"
            if not r.ok:
                messagebox.showerror("OpenTweaks", f"{t.name}: {r.message}")
            else:
                self.toast(done + (f"\n{r.message}" if r.message else ""),
                           AMBER if r.message else GREEN)
        finally:
            self.busy(False)
            self._paint_states()

    def undo_one(self, tid: str):
        t = self.eng.by_id[tid]
        self.busy(True)
        try:
            r = self.eng.revert(tid)
            if not r.ok:
                messagebox.showerror("OpenTweaks", f"{t.name}: {r.message}")
            else:
                self.toast(f"Undone: {t.name}", GREEN)
        finally:
            self.busy(False)
            self._paint_states()

    def apply_preset(self, name: str):
        picked = [t for t in self.eng.preset(name)
                  if (s := self.eng.status(t)) != "on" and not self._locked(t, s)]
        skipped = [t for t in self.eng.laptop_skipped(name) if self.eng.status(t) not in ("on", "n/a")]
        laptop = ("\n\nLeft out because this is a laptop (they cost battery life): "
                  + ", ".join(t.name for t in skipped)
                  + ". You can still turn them on one by one.") if skipped else ""
        if not picked:
            self.toast("Everything in that set is already on (or needs admin)." + laptop, ACCENT, G["about"])
            return
        names = "\n".join("  • " + t.name for t in picked[:18])
        more = f"\n  …and {len(picked) - 18} more" if len(picked) > 18 else ""
        ans = messagebox.askyesnocancel(
            "Apply set", f"Apply {len(picked)} tweaks?\n\n{names}{more}{laptop}\n\n"
                         "Create a System Restore point first? (Yes = restore point + apply, "
                         "No = just apply)")
        if ans is None:
            return
        if ans:
            self.busy(True)
            ok, msg = engine.create_restore_point()
            self.busy(False)
            if not ok and not messagebox.askyesno("Restore point", f"{msg}\n\nApply anyway?"):
                return
        self.busy(True)
        try:
            fails = [f"{t.name}: {r.message}" for t in picked if not (r := self.eng.apply(t.id)).ok]
        finally:
            self.busy(False)
            self._paint_states()
        restart = {t.restart for t in picked} - {"none"}
        msg = f"Applied {len(picked) - len(fails)} of {len(picked)} tweaks."
        if restart:
            msg += " Some finish after you " + ("restart Windows." if "reboot" in restart else "sign out and back in.")
        if fails:
            messagebox.showwarning("OpenTweaks", msg + "\n\nProblems:\n" + "\n".join(fails[:10]))
        else:
            self.toast(msg, AMBER if restart else GREEN)

    def undo_all(self):
        if self.eng.state.read_only:
            messagebox.showwarning("OpenTweaks", self.eng.state.notice)
            return
        n = len(self.eng.state.ids())
        if not n:
            self.toast("OpenTweaks hasn't changed anything.", ACCENT, G["about"])
            return
        if not messagebox.askyesno("Undo all", f"Put back the original values for all {n} tweaks?"):
            return
        self.busy(True)
        try:
            res = self.eng.revert_all()
        finally:
            self.busy(False)
            self._paint_states()
        bad = [f"{r.tweak_id}: {r.message}" for r in res if not r.ok]
        if bad:
            messagebox.showwarning("OpenTweaks", "Some could not be undone:\n" + "\n".join(bad))
        else:
            self.toast("Everything is back as it was.", GREEN, G["undo"])

    def restore_point(self):
        self.busy(True)
        ok, msg = engine.create_restore_point()
        self.busy(False)
        if ok:
            self.toast(msg, GREEN, G["shield"])
        else:
            messagebox.showwarning("System Restore", msg)

    # ---------------------------------------------------------------- benchmark page
    def _bench_page(self, page):
        self.header(page, "Benchmark", "Record the same scene before and after a change. Record each label "
                                       "three or more times; differences smaller than the run-to-run noise aren't real.")
        rec = self.card(page, padx=18, pady=16)
        rec.pack(fill="x")
        self.section(rec, "Record a run")
        grid = tk.Frame(rec, bg=SURFACE)
        grid.pack(fill="x", pady=(10, 0))

        def field(col, label, widget_fn):
            tk.Label(grid, text=label, font=self.f.small, fg=DIM, bg=SURFACE).grid(row=0, column=col, sticky="w", padx=(0, 12))
            w = widget_fn(grid)
            w.grid(row=1, column=col, sticky="w", padx=(0, 12), pady=(4, 0))
            return w

        self.b_proc = field(0, "Game process", lambda p: ttk.Combobox(p, width=34, postcommand=self._fill_procs))
        self.b_secs = field(1, "Seconds", lambda p: ttk.Spinbox(p, from_=10, to=600, width=6))
        self.b_secs.set(60)
        self.b_label = field(2, "Label", lambda p: ttk.Combobox(p, width=12, values=["before", "after"]))
        self.b_label.set("before")
        btns = tk.Frame(grid, bg=SURFACE)
        btns.grid(row=1, column=3, sticky="w", pady=(4, 0))
        self.b_rec = self.btn(btns, "Record", self.bench_record, "primary", G["play"])
        self.b_rec.pack(side="left")
        self.btn(btns, "Import CSV", self.bench_import, icon=G["import"]).pack(side="left", padx=8)

        pm = tk.Frame(rec, bg=SURFACE)
        pm.pack(fill="x", pady=(14, 0))
        self.b_pm_dot = tk.Label(pm, text="●", font=self.f.small, bg=SURFACE)
        self.b_pm_dot.pack(side="left")
        self.b_pm = tk.Label(pm, text="", font=self.f.small, fg=DIM, bg=SURFACE, justify="left", wraplength=640)
        self.b_pm.pack(side="left", padx=6)
        self.btn(pm, "Choose PresentMon.exe", self.bench_choose_pm, "ghost", G["folder"], pad=(10, 4)).pack(side="right")

        tbl = self.card(page)
        cols = ("recorded", "label", "app", "avg", "p1", "p01", "stutters")
        self.b_tree = ttk.Treeview(tbl, columns=cols, show="headings", height=7)
        for c, w, txt in zip(cols, (150, 90, 260, 90, 90, 90, 80),
                             ("RECORDED", "LABEL", "GAME", "AVG FPS", "1% LOW", "0.1% LOW", "STUTTERS")):
            self.b_tree.heading(c, text=txt, anchor="w" if c in ("recorded", "label", "app") else "e")
            self.b_tree.column(c, width=w, anchor="w" if c in ("recorded", "label", "app") else "e")
        self.b_tree.pack(fill="both", expand=True, padx=1, pady=1)
        self.b_none = tk.Label(tbl, text="No runs yet. Record one, or import a PresentMon / CapFrameX CSV.",
                               font=self.f.body, fg=MUTED, bg=SURFACE)

        cmp = self.card(page, padx=18, pady=14)
        cmp.pack(side="bottom", fill="x")
        tbl.pack(fill="both", expand=True, pady=14)  # after cmp, so the table is what shrinks
        top = tk.Frame(cmp, bg=SURFACE)
        top.pack(fill="x")
        tk.Label(top, text="Compare", font=self.f.h3, fg=FG, bg=SURFACE).pack(side="left")
        self.b_a = ttk.Combobox(top, width=12)
        self.b_a.pack(side="left", padx=(14, 6))
        tk.Label(top, text="→", font=self.f.body, fg=DIM, bg=SURFACE).pack(side="left")
        self.b_b = ttk.Combobox(top, width=12)
        self.b_b.pack(side="left", padx=6)
        self.btn(top, "Compare", self.bench_compare, icon=G["bench"]).pack(side="left", padx=6)
        self.b_out = tk.Text(cmp, height=8, bg=BG, fg=FG, bd=0, font=self.f.mono, padx=12, pady=10,
                             highlightthickness=0, wrap="none")
        self.b_out.pack(fill="x", pady=(12, 0))
        for tag, col in (("good", GREEN), ("bad", RED), ("dim", DIM), ("same", MUTED)):
            self.b_out.tag_configure(tag, foreground=col)
        self.b_out.tag_configure("head", foreground=FG, font=(self.f.mono[0], 9, "bold"))
        self.b_out.insert("1.0", "Pick two labels and press Compare.", "dim")
        self.b_out.configure(state="disabled")

    def _fill_procs(self):
        games = {g.lower() for g in booster.DEFAULT_GAMES}
        seen = {p.info["name"] for p in psutil.process_iter(["name"])
                if (p.info["name"] or "").lower() in games}
        self.b_proc["values"] = sorted(seen) or booster.DEFAULT_GAMES

    def _bench_refresh(self):
        pm, why = bench.presentmon_status()
        self.b_pm_dot.configure(fg=GREEN if pm else AMBER)
        self.b_pm.configure(text=why if pm else
                            f"{why} Get PresentMon free from github.com/GameTechDev/PresentMon "
                            "(Intel, MIT licence) and choose it, or import a CSV from CapFrameX / PresentMon.")
        self.b_tree.delete(*self.b_tree.get_children())
        labels = []
        runs = bench.sessions()
        for s in runs:
            st = s["stats"]
            labels.append(s["label"])
            self.b_tree.insert("", "end", values=(
                s["recorded"], s["label"], s["app"], f"{st['avg_fps']:.1f}",
                f"{st['p1_low_fps']:.1f}", f"{st['p01_low_fps']:.1f}", st["stutters"]))
        if runs:
            self.b_none.place_forget()
        else:
            self.b_none.place(relx=0.5, rely=0.58, anchor="center")
        labels = list(dict.fromkeys(labels))
        for cb in (self.b_a, self.b_b):
            cb["values"] = labels
        if len(labels) >= 2 and not self.b_a.get():
            self.b_a.set(labels[0])
            self.b_b.set(labels[1])

    def bench_choose_pm(self):
        p = filedialog.askopenfilename(title="PresentMon.exe", filetypes=[("PresentMon", "*.exe")])
        if p:
            try:
                bench.set_presentmon(p)
            except (OSError, ValueError) as e:
                messagebox.showerror("PresentMon", f"Can't use that file: {e}")
            self._bench_refresh()

    def bench_import(self):
        p = filedialog.askopenfilename(title="Frame-time CSV", filetypes=[("CSV", "*.csv")])
        if not p:
            return
        try:
            bench.analyze(p, self.b_label.get() or "imported")
            self.toast("Imported " + os.path.basename(p))
        except (OSError, ValueError) as e:
            messagebox.showerror("Import", str(e))
        self._bench_refresh()

    def bench_record(self):
        proc, label = self.b_proc.get().strip(), self.b_label.get().strip() or "run"
        if not proc:
            messagebox.showinfo("Benchmark", "Pick the game's process (start the game first).")
            return
        secs = int(self.b_secs.get())
        self.b_rec.set(text=f"Recording {secs}s…", enabled=False)

        def work():
            try:
                bench.record(proc, secs, label)
                err = None
            except Exception as e:  # noqa: BLE001
                err = str(e)
            self.root.after(0, lambda: self._bench_done(err, label))

        threading.Thread(target=work, daemon=True).start()

    def _bench_done(self, err, label):
        self.b_rec.set(text="Record", enabled=True)
        if err:
            messagebox.showerror("Benchmark", err)
        else:
            self.toast(f"Saved a '{label}' run.")
        self._bench_refresh()

    def bench_compare(self):
        try:
            c = bench.compare(self.b_a.get(), self.b_b.get())
        except ValueError as e:
            messagebox.showerror("Compare", str(e))
            return
        names = {"avg_fps": "Average FPS", "p1_low_fps": "1% low FPS", "p01_low_fps": "0.1% low FPS",
                 "frametime_stdev_ms": "Frame-time spread (ms)", "stutters": "Stutters"}
        o = self.b_out
        o.configure(state="normal")
        o.delete("1.0", "end")
        o.insert("end", f"{c['a']} ({c['runs_a']} runs)  →  {c['b']} ({c['runs_b']} runs)\n\n", "head")
        for r in c["rows"]:
            mark, tag = (("better", "good") if r["better"] else
                         ("worse", "bad") if abs(r["delta_pct"]) > 0.05 else ("same", "same"))
            o.insert("end", f"{names[r['metric']]:<24}{r['a']:>10.2f}  →{r['b']:>10.2f}   ")
            o.insert("end", f"{r['delta_pct']:+6.1f}%  {mark}\n", tag)
        noise = max(r["noise_pct"] for r in c["rows"][:3])
        if c["runs_a"] < 3 or c["runs_b"] < 3:
            o.insert("end", "\nRecord 3+ runs of each label before trusting this.", "dim")
        else:
            o.insert("end", f"\nRun-to-run spread in '{c['a']}': {noise:.1f}%. Smaller changes are noise.", "dim")
        o.configure(state="disabled")

    # ---------------------------------------------------------------- timer page
    def _timer_page(self, page):
        self.header(page, "Timer resolution",
                    "Paid tools sell this as an \"input delay reducer\". It makes Sleep(1) wait close to 1 ms "
                    "instead of up to 15.6 ms, which helps frame limiters and games that pace themselves with Sleep.")
        stats = tk.Frame(page, bg=BG)
        stats.pack(fill="x")
        for i in range(4):
            stats.grid_columnconfigure(i, weight=1, uniform="tstat")
        self.t_cur = self.stat(stats, "Timer resolution now", 0)
        self.t_mean = self.stat(stats, "Sleep(1) average", 1)
        self.t_p99 = self.stat(stats, "Sleep(1) worst 1%", 2)
        self.t_held = self.stat(stats, "OpenTweaks request", 3)

        row = tk.Frame(page, bg=BG)
        row.pack(fill="x", pady=16)
        self.t_hold_btn = self.btn(row, "Hold 0.5 ms", self.timer_toggle, "primary", G["play"])
        self.t_hold_btn.pack(side="left")
        self.t_measure_btn = self.btn(row, "Measure again", self.timer_measure, icon=G["refresh"])
        self.t_measure_btn.pack(side="left", padx=8)

        info = self.card(page, padx=18, pady=16)
        info.pack(fill="x")
        self.section(info, "Good to know")
        for line in ("Since Windows 10 2004, a timer request only affects the program that makes it, unless the "
                     "'Global timer resolution requests' tweak is on.",
                     "The hold lasts while OpenTweaks stays open, and ends when you close it or press Release.",
                     "A finer timer wakes the CPU more often, so it costs some battery life on laptops.",
                     "Use the Benchmark page to check whether it changes anything in your game."):
            r = tk.Frame(info, bg=SURFACE)
            r.pack(fill="x", pady=(8, 0))
            tk.Label(r, text="•", font=self.f.body, fg=ACCENT, bg=SURFACE).pack(side="left", anchor="n")
            tk.Label(r, text=line, font=self.f.body, fg=DIM, bg=SURFACE, wraplength=760,
                     justify="left").pack(side="left", padx=8)

    def timer_measure(self):
        self.t_measure_btn.set(text="Measuring…", enabled=False)

        def work():
            q = timer.query()
            m = timer.measure_sleep(100)
            self.root.after(0, lambda: self._timer_show(q, m))

        threading.Thread(target=work, daemon=True).start()

    def _timer_show(self, q, m):
        self.t_measure_btn.set(text="Measure again", enabled=True)
        self.t_cur[0].configure(text=f"{q['current_ms']:.3f} ms")
        self.t_cur[1].configure(text=f"finest {q['finest_ms']:.3f} · default {q['coarsest_ms']:.3f}")
        good = m["mean_ms"] < 2.0
        self.t_mean[0].configure(text=f"{m['mean_ms']:.2f} ms", fg=GREEN if good else AMBER)
        self.t_mean[1].configure(text="close to the 1 ms asked for" if good else "much longer than 1 ms")
        self.t_p99[0].configure(text=f"{m['p99_ms']:.2f} ms")
        self.t_p99[1].configure(text=f"max {m['max_ms']:.2f} ms over 100 sleeps")
        if self.timer_hold:
            self.t_held[0].configure(text=f"{self.timer_hold.granted:.3f} ms", fg=GREEN)
            self.t_held[1].configure(text="held while OpenTweaks is open")
        else:
            self.t_held[0].configure(text="None", fg=FG)
            self.t_held[1].configure(text="press Hold to request 0.5 ms")

    def timer_toggle(self):
        if self.timer_hold:
            self.timer_hold.stop()
            self.timer_hold = None
            self.t_hold_btn.set(text="Hold 0.5 ms", kind="primary", icon=G["play"])
        else:
            self.timer_hold = timer.Hold(0.5)
            self.timer_hold.start()
            self.t_hold_btn.set(text="Release", kind="danger", icon=G["stop"])
        self.timer_measure()

    # ---------------------------------------------------------------- booster page
    def _booster_page(self, page):
        cfg = booster.load_config()
        h = self.header(page, "Game booster",
                        "When a game below starts, the apps on the right are paused or asked to close, and come "
                        "back when the game exits. Launchers, anti-cheat and Windows itself are never touched.")
        self.bo_status = badge(h, "IDLE", MUTED, self.f)
        self.bo_status.pack(side="right", pady=4)

        opts = self.card(page, padx=18, pady=14)
        opts.pack(fill="x")
        self.bo_mode = tk.StringVar(value=cfg["mode"])
        seg = tk.Frame(opts, bg=SURFACE)
        seg.pack(side="left")
        tk.Label(seg, text="When a game starts", font=self.f.small, fg=DIM, bg=SURFACE).pack(anchor="w")
        pills = tk.Frame(seg, bg=SURFACE)
        pills.pack(anchor="w", pady=(6, 0))
        self.bo_seg = {
            "suspend": self.btn(pills, "Pause apps", lambda: self._bo_set_mode("suspend"), "chip", pad=(12, 5)),
            "close": self.btn(pills, "Close apps", lambda: self._bo_set_mode("close"), "chip", pad=(12, 5)),
        }
        for b in self.bo_seg.values():
            b.pack(side="left", padx=(0, 6))
        self.bo_mode_hint = tk.Label(seg, text="", font=self.f.small, fg=MUTED, bg=SURFACE)
        self.bo_mode_hint.pack(anchor="w", pady=(6, 0))
        self._bo_set_mode(cfg["mode"])

        pr = tk.Frame(opts, bg=SURFACE)
        pr.pack(side="left", padx=40, anchor="n")
        tk.Label(pr, text="Game priority", font=self.f.small, fg=DIM, bg=SURFACE).pack(anchor="w")
        line = tk.Frame(pr, bg=SURFACE)
        line.pack(anchor="w", pady=(6, 0))
        self.bo_prio = tk.BooleanVar(value=cfg.get("raise_game_priority", True))
        self.bo_prio_sw = tk.Label(line, bg=SURFACE, cursor="hand2")
        self.bo_prio_sw.pack(side="left")
        tk.Label(line, text="Raise the game to High priority", font=self.f.body, fg=FG, bg=SURFACE).pack(side="left", padx=10)
        self.bo_prio_sw.bind("<Button-1>", lambda e: (self.bo_prio.set(not self.bo_prio.get()), self._bo_prio_paint()))
        self._bo_prio_paint()

        lists = tk.Frame(page, bg=BG)
        lists.pack(fill="both", expand=True, pady=14)
        lists.grid_columnconfigure(0, weight=1, uniform="l")
        lists.grid_columnconfigure(1, weight=1, uniform="l")
        lists.grid_rowconfigure(0, weight=1)
        self.bo_games = self._editor(lists, 0, "Games", "one .exe per line", cfg["games"])
        self.bo_targets = self._editor(lists, 1, "Apps to pause or close", "one .exe per line", cfg["targets"])

        bottom = tk.Frame(page, bg=BG)
        bottom.pack(fill="x")
        self.bo_btn = self.btn(bottom, "Start booster", self.booster_toggle, "primary", G["play"])
        self.bo_btn.pack(side="left")
        self.btn(bottom, "Save lists", self.booster_save, icon=G["save"]).pack(side="left", padx=8)
        logc = self.card(page, padx=14, pady=10)
        logc.pack(fill="x", pady=(14, 0))
        self.section(logc, "Activity")
        self.bo_log = tk.Text(logc, height=5, bg=SURFACE, fg=DIM, bd=0, font=self.f.mono,
                              highlightthickness=0, pady=4)
        self.bo_log.pack(fill="x", pady=(4, 0))
        self.bo_messages: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._show_blog()

    def _bo_set_mode(self, mode):
        self.bo_mode.set(mode)
        for k, b in self.bo_seg.items():
            b.set(kind="chip-on" if k == mode else "chip")
        self.bo_mode_hint.configure(text="Frees CPU only, nothing is lost." if mode == "suspend"
                                    else "Frees memory too; each app gets to save first.")

    def _bo_prio_paint(self):
        self.bo_prio_sw.configure(image=self.img["on" if self.bo_prio.get() else "off"])

    def _editor(self, parent, col, title, hint, items):
        c = self.card(parent, padx=14, pady=12)
        c.grid(row=0, column=col, sticky="nsew", padx=(0, 7) if col == 0 else (7, 0))
        top = tk.Frame(c, bg=SURFACE)
        top.pack(fill="x")
        tk.Label(top, text=title, font=self.f.h3, fg=FG, bg=SURFACE).pack(side="left")
        tk.Label(top, text=hint, font=self.f.small, fg=MUTED, bg=SURFACE).pack(side="right")
        t = tk.Text(c, height=8, bg=BG, fg=FG, bd=0, insertbackground=FG, font=self.f.mono,
                    padx=10, pady=8, highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
                    selectbackground=ACCENT_TINT, undo=True)
        t.pack(fill="both", expand=True, pady=(8, 0))
        t.insert("1.0", "\n".join(items))
        return t

    def _booster_cfg(self):
        def lines(t):
            return [x.strip() for x in t.get("1.0", "end").splitlines() if x.strip()]
        return {"mode": self.bo_mode.get(), "raise_game_priority": self.bo_prio.get(),
                "games": lines(self.bo_games), "targets": lines(self.bo_targets)}

    def booster_save(self):
        try:
            booster.save_config(self._booster_cfg())
        except OSError as e:
            messagebox.showerror("Booster", f"Can't save the lists: {e.strerror or e}. "
                                            "Restart OpenTweaks as administrator.")
            return
        self._blog("settings saved")
        self.toast("Booster settings saved.", GREEN, G["save"])

    def _blog(self, msg):
        # Called from the booster's thread. It must not touch Tk: a Tk call from there waits
        # for this thread, which may itself be waiting for the booster to stop.
        self.bo_messages.put(msg)

    def _show_blog(self):
        while not self.bo_messages.empty():
            self.bo_log.insert("end", self.bo_messages.get() + "\n")
            self.bo_log.see("end")
        self.root.after(200, self._show_blog)

    def booster_toggle(self):
        if self.booster:
            self.booster.stop()
            self.booster = None
            self.bo_btn.set(text="Start booster", kind="primary", icon=G["play"])
            self.bo_status.configure(text=" IDLE ", fg=MUTED, bg=TINT[MUTED])
        else:
            self.booster = booster.Booster(self._booster_cfg(), log=self._blog)
            self.booster.start()
            self.bo_btn.set(text="Stop booster", kind="danger", icon=G["stop"])
            self.bo_status.configure(text=" WATCHING FOR GAMES ", fg=GREEN, bg=TINT[GREEN])

    # ---------------------------------------------------------------- about page
    def _about_page(self, page):
        top = tk.Frame(page, bg=BG)
        top.pack(fill="x", pady=(10, 22))
        tk.Label(top, image=self.img["big"], bg=BG).pack(side="left")
        txt = tk.Frame(top, bg=BG)
        txt.pack(side="left", padx=18)
        tk.Label(txt, text="OpenTweaks", font=("Segoe UI Semibold", 24), fg=FG, bg=BG).pack(anchor="w")
        tk.Label(txt, text=f"Version {__version__}  ·  MIT licence  ·  free forever", font=self.f.body,
                 fg=DIM, bg=BG).pack(anchor="w")
        links = tk.Frame(txt, bg=BG)
        links.pack(anchor="w", pady=(10, 0))
        self.btn(links, "Source on GitHub", lambda: secure.open_in_explorer(REPO_URL), "primary", G["link"]).pack(side="left")
        self.btn(links, "Open data folder", lambda: secure.open_in_explorer(str(engine.data_dir())),
                 icon=G["folder"]).pack(side="left", padx=8)
        self.btn(links, "Import undo file", self.import_undo, icon=G["import"]).pack(side="left")

        grid = tk.Frame(page, bg=BG)
        grid.pack(fill="x")
        grid.grid_columnconfigure(0, weight=1, uniform="a")
        grid.grid_columnconfigure(1, weight=1, uniform="a")
        items = [
            (G["undo"], "Everything can be undone",
             "The original value is saved before each change, in a file that survives restarts. "
             "Undo all puts every value back and removes keys OpenTweaks created."),
            (G["about"], "Honest ratings",
             "Each tweak says how risky it is and how good the evidence is. Weak ones are labelled weak "
             "instead of being sold as FPS boosts."),
            (G["bench"], "Measure, don't guess",
             "The Benchmark page records frame times with PresentMon and tells you when a difference is "
             "just run-to-run noise."),
            (G["shield"], "Nothing hidden",
             "No game files are changed and nothing is injected into games. Every change is a documented "
             "Windows setting you can read in the catalog."),
        ]
        for i, (icon, title, text) in enumerate(items):
            c = self.card(grid, padx=18, pady=16)
            c.grid(row=i // 2, column=i % 2, sticky="nsew", padx=(0, 7) if i % 2 == 0 else (7, 0), pady=(0, 14))
            tk.Label(c, text=icon, font=(self.f.icon, 16), fg=ACCENT, bg=SURFACE).pack(anchor="w")
            tk.Label(c, text=title, font=self.f.h2, fg=FG, bg=SURFACE).pack(anchor="w", pady=(8, 4))
            tk.Label(c, text=text, font=self.f.body, fg=DIM, bg=SURFACE, wraplength=380,
                     justify="left").pack(anchor="w")

    # ---------------------------------------------------------------- shutdown
    def restart_as_admin(self):
        if self.booster:
            self.booster_toggle()  # resume paused apps before handing over
        if self.lock:
            self.lock.release()  # the new copy needs it
        if relaunch_as_admin():
            self.on_close()
            return
        if self.lock:
            try:
                self.lock = instance.acquire("window")
                self.eng.state = engine.State()  # a command may have changed it meanwhile
            except (OSError, RuntimeError) as e:
                messagebox.showerror("OpenTweaks", f"{e}.")
                self.on_close()
                return
            self._paint_states()

    def on_close(self):
        if self.booster:
            self.booster.stop()
        if self.timer_hold:
            self.timer_hold.stop()
        self.root.destroy()


def new_root() -> tk.Tk:
    """tk.Tk(), but Tcl only loads its own files. By default it also looks for modules in
    a lib folder next to the exe's parent folder and wherever TCL* variables say, and runs
    what it finds, here as administrator."""
    for k in list(os.environ):
        if k.upper().startswith(("TCL", "TK")) and k.upper() not in ("TCL_LIBRARY", "TK_LIBRARY"):
            del os.environ[k]
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return tk.Tk()
    root = tk.Tk(useTk=False)
    root.tk.eval("::tcl::tm::path remove {*}[::tcl::tm::path list]")
    mods = Path(base) / "tcl8"
    for d in sorted(mods.iterdir()) if mods.is_dir() else []:
        root.tk.call("::tcl::tm::path", "add", d.as_posix())
    root.tk.eval("set auto_path [list $tcl_library]")
    root.loadtk()
    return root


def main() -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    try:  # own taskbar icon instead of python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OpenTweaks.OpenTweaks")
    except (AttributeError, OSError):
        pass
    try:
        lock = instance.acquire_or_show()
        if lock is None:
            return 0
    except instance.AlreadyRunning as e:
        _box(f"{e}.")
        return 1
    except OSError as e:  # e.g. the data folder can't be made safe to use
        _box(str(e), error=True)
        return 1
    try:
        return _run(lock)
    finally:
        lock.release()


def _box(text: str, error: bool = False) -> None:
    """A message box that needs no Tk window. 0x40000 = on top."""
    ctypes.windll.user32.MessageBoxW(None, text, "OpenTweaks", 0x40000 | (0x10 if error else 0x40))


def _run(lock: instance.Lock) -> int:
    root = new_root()
    try:
        root.iconbitmap(default=str(_assets() / "icon.ico"))
    except tk.TclError:
        pass
    try:
        App(root, lock)
    except (OSError, ValueError) as e:
        root.destroy()
        _box(f"OpenTweaks can't start: {e}", error=True)
        return 1
    root.mainloop()
    return 0
