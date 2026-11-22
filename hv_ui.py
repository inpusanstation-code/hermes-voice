"""Tray icon, the chat bubbles, Strata on/off, the escalation menu.
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
"""
from __future__ import annotations

from hv_config import *  # noqa: F401,F403
from hv_state import *  # noqa: F401,F403
from hv_audio import *  # noqa: F401,F403
from hv_asr import *  # noqa: F401,F403
from hv_tts import *  # noqa: F401,F403
from hv_understand import *  # noqa: F401,F403
from hv_actions import *  # noqa: F401,F403

# ── UI: tray icon + status bubble ────────────────────────────────────────────────────────────
def tray_image(color) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=color)
    d.rounded_rectangle((25, 14, 39, 40), radius=7, fill="white")      # mic
    d.arc((19, 24, 45, 48), 0, 180, fill="white", width=4)
    d.line((32, 48, 32, 54), fill="white", width=4)
    return img


class Bubble:
    """Two bubbles: '나' (the input channel: what it is doing with the user's voice + what it heard) above
    'Hermes' (the app's state + what it said). Drag either one to move both; tray › 말풍선 위치 for corners."""
    W, GAP = 390, 6
    BG = {"user": "#1d2a24", "app": "#1f2229"}

    def __init__(self, app: HermesVoice) -> None:
        self.app = app
        self.root = tk.Tk(className="HermesVoice")
        self.root.withdraw()
        self.FONT = pc.ui_font()                         # Malgun Gothic on Windows, a Hangul font on Linux
        self.scale = pc.apply_tk_scale(self.root, CONFIG)   # Omarchy/Hyprland HiDPI (XWayland zero scaling)
        if self.scale != 1.0:
            self.W, self.GAP = int(self.W * self.scale), int(self.GAP * self.scale)
        self.panes: dict[str, dict] = {}
        for key, title in (("user", "🙂 나 — 👂 듣고 있어요"), ("app", STATE_LABEL[IDLE])):
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True, "-alpha", 0.97)
            pc.no_focus(win)                             # on top, but never takes focus from the user's window
            win.configure(bg=self.BG[key])
            head = tk.Label(win, text=title, font=(self.FONT, 11, "bold"), fg="white", bg=self.BG[key],
                            anchor="w")
            head.pack(fill="x", padx=12, pady=(8, 2))
            # A scrolling text box, not a label: the label kept 3 lines of 300 chars and long answers were cut off.
            # The whole conversation stays (last 50 entries), newest at the bottom, mouse wheel scrolls back.
            frame = tk.Frame(win, bg=self.BG[key])
            frame.pack(fill="both", expand=True, padx=(12, 4), pady=(0, 8))
            body = tk.Text(frame, font=(self.FONT, 10), fg="#d6d9e0", bg=self.BG[key], wrap="word",
                           height=1, width=1, borderwidth=0, highlightthickness=0, padx=0, pady=0, cursor="arrow",
                           insertwidth=0, selectbackground="#3a4250", spacing1=1, spacing3=4)
            # a thin bar in the bubble's own colours (the native Windows scrollbar was a bright grey block)
            bar = ttk.Scrollbar(frame, orient="vertical", command=body.yview, style=self.bar_style(key))
            body.configure(yscrollcommand=lambda lo, hi, b=bar: self.on_scroll(b, lo, hi))
            body.pack(side="left", fill="both", expand=True)
            body.tag_configure("old", foreground="#9aa0aa")
            body.configure(state="disabled")
            for w in (win, head):
                w.bind("<ButtonPress-1>", self.drag_start)
                w.bind("<B1-Motion>", self.drag_move)
                w.bind("<ButtonRelease-1>", self.drag_end)
            self.panes[key] = {"win": win, "head": head, "body": body, "bar": bar, "entries": [],
                               "max_lines": 5 if key == "user" else 12}
        # top pane: Hermes requests in flight - what each is doing right now, so '진행 중이에요' can be checked
        jwin = tk.Toplevel(self.root)
        jwin.overrideredirect(True)
        jwin.attributes("-topmost", True, "-alpha", 0.97)
        pc.no_focus(jwin)
        jwin.configure(bg=self.JOB_BG)
        jhead = tk.Label(jwin, text="⏳ 진행 중인 작업", font=(self.FONT, 10, "bold"), fg="#e8e2ff",
                         bg=self.JOB_BG, anchor="w")
        jhead.pack(fill="x", padx=12, pady=(7, 1))
        jbody = tk.Label(jwin, text="", font=(self.FONT, 9), fg="#cfc9e6", bg=self.JOB_BG, justify="left",
                         anchor="w", wraplength=self.W - 28)
        jbody.pack(fill="x", padx=12, pady=(0, 7))
        for w in (jwin, jhead, jbody):
            w.bind("<ButtonPress-1>", self.drag_start)
            w.bind("<B1-Motion>", self.drag_move)
            w.bind("<ButtonRelease-1>", self.drag_end)
        jwin.withdraw()
        self.job = {"win": jwin, "head": jhead, "body": jbody, "visible": False}
        self.drag: tuple[int, int] | None = None
        self.drag_xy: tuple[int, int] | None = None
        self.hide_at = 0.0
        self.enabled = True
        self.shown = False
        self.icon = None
        self.cfg_mtime = config_mtime()
        self.ticks = 0
        self.place()
        self.show(False)
        self.root.after(100, self.poll)

    JOB_BG = "#25222f"

    def show(self, on: bool) -> None:
        self.shown = on
        for p in self.panes.values():
            (p["win"].deiconify if on else p["win"].withdraw)()
        if on and self.job["visible"]:
            self.job["win"].deiconify()
        elif not on:
            self.job["win"].withdraw()

    def update_jobs(self) -> None:
        """The top pane: each request in flight with elapsed time, what it is doing, tools used, how long since
        the last sign of life, and the tail of the answer being written ('아직 답을 쓰기 시작하지 않았어요' if none)."""
        now = time.time()
        if getattr(self.app, "state", None) == IDLE and getattr(self.app, "jobs", None):
            # the conversation is over: nothing may linger in the panel (20:22: it stayed after '나갈게요')
            jobs = []
        else:
            jobs = [j for j in list(self.app.jobs) if not j.announced and not j.cancelled][-3:]
        if not jobs:
            if self.job["visible"]:
                self.job["visible"] = False
                self.job["win"].withdraw()
                self.place()
            return
        lines = []
        for j in jobs:
            age, idle = int(now - j.t0), int(now - j.last)
            when = f"{age // 60}분 {age % 60}초" if age >= 60 else f"{age}초"
            label = short_request(j.label)
            label = label if len(label) <= 20 else label[:20].rstrip() + "…"
            lines.append(f"{'✅' if j.finished else '⏳'} {label} · {when}"
                         + (" · 백그라운드" if j.background and not j.finished else ""))
            if j.finished:
                lines.append("    답이 준비됐어요 — 말이 끝나면 바로 알려 드릴게요")
                continue
            lines.append(f"    {j.status} · 도구 {j.tool_calls}번 · 마지막 활동 {idle}초 전")
            preview = re.sub(r"\s+", " ", cut_tool_markup(j.text).split(TIDY_MARK)[0]).strip()
            preview = re.sub(rf"^{TIDY_MARK}.*?(?=\S)", "", preview)
            lines.append(f"    ✍️ …{preview[-30:]}" if preview else "    (아직 답을 쓰기 시작하지 않았어요)")
            if idle >= 45:
                lines.append(f"    ⚠️ {idle}초째 아무 진행이 없어요")
        self.job["head"].config(text=f"⏳ 진행 중인 작업 {len(jobs)}개" if len(jobs) > 1 else "⏳ 진행 중인 작업")
        self.job["body"].config(text="\n".join(lines))
        if not self.job["visible"]:
            self.job["visible"] = True
            if self.enabled:
                self.show(True)
                self.job["win"].deiconify()
        self.hide_at = 0                                  # keep the bubbles up while work is in flight
        if not self.drag:
            self.place()

    def origin(self, hu: int, ha: int, hj: int = 0) -> tuple[int, int]:
        ox, oy, sw, sh = pc.screen_area(self.root)       # Hyprland: the focused monitor below Waybar
        m = int(16 * getattr(self, "scale", 1.0))
        total = (hj + self.GAP if hj else 0) + hu + self.GAP + ha
        if self.drag_xy:
            x, y = self.drag_xy
        elif CONFIG.get("bubble_corner") == "custom" and CONFIG.get("bubble_xy"):
            x, y = CONFIG["bubble_xy"]
        else:
            corner = CONFIG.get("bubble_corner") or "right-center"
            x = ox + (m if "left" in corner else sw - self.W - m)
            # 64 px kept free at the bottom for the Windows taskbar; Hyprland's area already excludes the bar
            if corner.endswith("center"):
                y = oy + (sh - total) // 2
            else:
                y = oy + (m if "top" in corner else sh - total - (m if pc.IS_HYPRLAND else 64))
            return max(ox, min(int(x), ox + sw - self.W)), max(oy, min(int(y), oy + sh - total))
        sw_all, sh_all = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        return max(0, min(int(x), sw_all - self.W)), max(0, min(int(y), sh_all - total))   # never off-screen

    def place(self) -> None:
        u, a, j = self.panes["user"]["win"], self.panes["app"]["win"], self.job["win"]
        u.update_idletasks()
        a.update_idletasks()
        hu, ha = max(u.winfo_reqheight(), 40), max(a.winfo_reqheight(), 40)
        hj = 0
        if self.job["visible"]:
            j.update_idletasks()
            hj = max(j.winfo_reqheight(), 30)
        x, y = self.origin(hu, ha, hj)                   # top-left of the whole stack
        if hj:
            j.geometry(f"{self.W}x{hj}+{x}+{y}")
            y += hj + self.GAP
        u.geometry(f"{self.W}x{hu}+{x}+{y}")
        a.geometry(f"{self.W}x{ha}+{x}+{y + hu + self.GAP}")

    def drag_start(self, ev) -> None:
        top = self.job["win"] if self.job["visible"] else self.panes["user"]["win"]
        self.drag = (ev.x_root - top.winfo_x(), ev.y_root - top.winfo_y())

    def drag_move(self, ev) -> None:
        if self.drag:
            self.drag_xy = (ev.x_root - self.drag[0], ev.y_root - self.drag[1])
            self.place()

    def drag_end(self, _ev) -> None:
        if self.drag and self.drag_xy:
            save_settings(bubble_corner="custom", bubble_xy=list(self.drag_xy))
            self.cfg_mtime = config_mtime()
        self.drag = self.drag_xy = None

    def set_corner(self, corner: str) -> None:
        save_settings(bubble_corner=corner)
        self.cfg_mtime = config_mtime()
        self.root.after(0, self.place)

    THUMB = {"user": ("#3d5a4c", "#4f7563"), "app": ("#3b4150", "#4d5568")}   # (normal, hover)

    def bar_style(self, key: str) -> str:
        """A flat, arrow-less ttk scrollbar: trough = bubble background, thumb a shade lighter."""
        st = ttk.Style(self.root)
        if st.theme_use() != "clam":
            st.theme_use("clam")                          # the only built-in theme that honours these colours
        name = f"{key}.Bubble.Vertical.TScrollbar"
        st.layout(name, [("Vertical.Scrollbar.trough",
                          {"children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})],
                           "sticky": "ns"})])
        normal, hover = self.THUMB[key]
        st.configure(name, troughcolor=self.BG[key], background=normal, bordercolor=self.BG[key],
                     lightcolor=normal, darkcolor=normal, relief="flat", borderwidth=0, width=6, gripcount=0)
        st.map(name, background=[("active", hover), ("pressed", hover)],
               lightcolor=[("active", hover)], darkcolor=[("active", hover)])
        return name

    @staticmethod
    def on_scroll(bar, lo: str, hi: str) -> None:
        """Show the scrollbar only when there is more than fits."""
        bar.set(lo, hi)
        if float(lo) <= 0.0 and float(hi) >= 1.0:
            bar.pack_forget()
        elif not bar.winfo_ismapped():
            bar.pack(side="right", fill="y")

    def render(self, key: str) -> None:
        p = self.panes[key]
        body = p["body"]
        body.configure(state="normal")
        body.delete("1.0", "end")
        for i, entry in enumerate(p["entries"]):
            body.insert("end", ("\n" if i else "") + entry, () if i == len(p["entries"]) - 1 else ("old",))
        body.configure(state="disabled")
        body.update_idletasks()
        if body.winfo_width() < 50:                       # not laid out yet: every char would count as a line
            self.root.after(80, lambda k=key: self.render(k))
            return
        try:                                              # grow with the text up to max_lines, then scroll
            lines = body.count("1.0", "end", "displaylines")
            lines = (lines[0] if isinstance(lines, tuple) else lines) or 1
        except tk.TclError:
            lines = len(p["entries"]) or 1
        body.configure(height=max(1, min(lines, p["max_lines"])))
        if not self.drag:
            self.place()
        # scroll to the newest line AFTER the new height and window size are laid out (see('end') right after
        # changing the height left the view at the top)
        body.yview_moveto(1.0)
        self.root.after_idle(lambda b=body: b.yview_moveto(1.0))
        self.root.after(60, lambda b=body: b.yview_moveto(1.0))

    def add_line(self, key: str, text: str) -> None:
        p = self.panes[key]
        p["entries"] = (p["entries"] + [text])[-50:]
        self.render(key)

    def replace_last_line(self, key: str, text: str) -> None:
        p = self.panes[key]
        if not p["entries"]:
            return self.add_line(key, text)
        p["entries"][-1] = text
        self.render(key)

    def poll(self) -> None:
        try:
            while True:
                kind, a, b = self.app.ui_q.get_nowait()
                if kind == "state":
                    self.panes["app"]["head"].config(text="🤖 Hermes — " + (b or STATE_LABEL[a]),
                                                     fg="#%02x%02x%02x" % STATE_COLOR[a] if a != IDLE else "white")
                    if self.icon:
                        self.icon.icon = tray_image(STATE_COLOR[a])
                        try:
                            self.icon.title = f"Hermes Voice — {STATE_LABEL[a]}"
                        except UnicodeError:           # pystray's plain-X11 backend takes Latin-1 titles only
                            self.icon.title = "Hermes Voice"
                    if a == IDLE:
                        self.hide_at = time.time() + 6
                    else:
                        self.hide_at = 0
                        if self.enabled:
                            self.show(True)
                elif kind == "input":
                    self.panes["user"]["head"].config(text="🙂 나 — " + a)
                elif kind == "line":
                    self.add_line("user" if a == "나" else "app", b if a in ("나", "Hermes") else f"{a}: {b}")
                elif kind == "edit_line":                    # the tidied request replaces what was heard
                    self.replace_last_line("user" if a == "나" else "app", b)
                if not self.drag:
                    self.place()
        except queue.Empty:
            pass
        if self.ticks % 5 == 0:                          # the job pane: twice a second (elapsed, last activity)
            try:
                self.update_jobs()
            except Exception:
                log.exception("job pane update failed")
        if self.hide_at and time.time() > self.hide_at and not self.job["visible"]:
            self.show(False)
            self.hide_at = 0
        self.ticks += 1
        if self.ticks % 20 == 0 and config_mtime() != self.cfg_mtime:   # settings panel saved: apply live
            self.cfg_mtime = config_mtime()
            reload_config()
            if self.icon:
                self.icon.update_menu()
            self.place()
        self.root.after(100, self.poll)


STRATA_CONTROL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Strata" / "Strata_Control.ps1"
_STRATA_WORD = r"(스트라타|스트래타|strata|로컬\s?서버)"


def strata_control(action: str, timeout: int = 180) -> str:
    """Strata_Control.ps1 -Action on|off|status|auto: Strata is turned on and off by hand (the game watcher no
    longer restarts it on its own while the mode is 'manual').
    Linux: config 'strata_control_cmd' (e.g. ["systemctl", "--user"] style wrapper script taking the action as
    its last argument, printing 'running=yes' for status); without it Strata control is not available."""
    if not pc.IS_WIN:
        cmd = CONFIG.get("strata_control_cmd")
        if not cmd:
            return "unsupported on this platform"
        try:
            r = subprocess.run([*cmd, action], capture_output=True, timeout=timeout)
            return r.stdout.decode("utf-8", "replace").strip()
        except Exception as exc:
            log.exception("strata control %s failed", action)
            return f"error {exc}"
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(STRATA_CONTROL),
                            "-Action", action], capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        return r.stdout.decode("utf-8", "replace").strip()
    except Exception as exc:
        log.exception("strata control %s failed", action)
        return f"error {exc}"


def strata_running() -> bool:
    return "running=yes" in strata_control("status", timeout=30)


def strata_command(text: str) -> str | None:
    """'스트라타 켜 줘' -> on, '스트라타 꺼' -> off, '스트라타 켜져 있어?' -> status, '스트라타 자동으로' -> auto."""
    t = (text or "").replace(" ", "").lower()
    if not re.search(_STRATA_WORD.replace(r"\s?", ""), t):
        return None
    if re.search(r"(자동|알아서)", t):
        return "auto"
    if re.search(r"(켜져|꺼져|상태|돌아가|살아있|떠있|어때|있어\?|있나|있냐)", t) and not re.search(r"(켜줘|꺼줘|켜라|꺼라)", t):
        return "status"
    if re.search(r"(꺼|끄|멈춰|중지|내려|종료|닫아)", t):
        return "off"
    if re.search(r"(켜|시작|실행|띄워|올려|돌려)", t):
        return "on"
    return None


def escalation_menu() -> pystray.Menu:
    """Tray submenu for the error hand-over preset (shared with Hermes via escalations\\defaults.json)."""
    presets = [("claude", "fable"), ("claude", "opus"), ("claude", "sonnet"), ("claude", "haiku"),
               ("opencode", "opus"), ("opencode", "argon"), ("opencode", "flash")]

    def is_preset(b, m):
        return lambda _i: (escalation_defaults() or {}).get("backend") == b and \
                          (escalation_defaults() or {}).get("model") == m

    def is_perm(p):
        return lambda _i: (escalation_defaults() or {}).get("permission") == p

    items = [pystray.MenuItem("매번 묻기", lambda i, _: set_escalation_defaults(clear=True),
                              checked=lambda _i: escalation_defaults() is None, radio=True)]
    items += [pystray.MenuItem(f"{BACKEND_KO[b]} · {MODEL_KO[m]}",
                               (lambda b, m: lambda i, _: set_escalation_defaults(b, m))(b, m),
                               checked=is_preset(b, m), radio=True) for b, m in presets]
    items.append(pystray.Menu.SEPARATOR)
    items += [pystray.MenuItem(f"권한: {PERMISSION_KO[p]}",
                               (lambda p: lambda i, _: set_escalation_defaults(permission=p))(p),
                               checked=is_perm(p), radio=True, enabled=lambda _i: escalation_defaults() is not None)
              for p in ("plan", "ask", "auto")]
    return pystray.Menu(*items)
