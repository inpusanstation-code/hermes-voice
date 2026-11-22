"""Linux counterpart of pc_helper.ps1: the same -Mode / -Name arguments, so Hermes' skills and the voice app call it
the same way.

  python3 pc_helper_linux.py -Mode open -Name "유튜브에서 고양이 영상"
  python3 pc_helper_linux.py -Mode close -Name "메모장"
  python3 pc_helper_linux.py -Mode latest -Name "위폴"        # newest regular video of a YouTube channel
  python3 pc_helper_linux.py -Mode shorts | channel | size | games | apps | find | sysinfo | topmem | tabs | screenshot

Websites, YouTube channels and Steam games reuse list_installed.py (the Windows helper); apps come from the
desktop's .desktop entries; windows are found, focused and closed with hyprctl on Hyprland (Omarchy) and with
wmctrl / xdotool on X11. On Omarchy apps start through uwsm-app, like Omarchy's own launchers.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import list_installed as li  # noqa: E402  (platform-neutral parts: websites, YouTube, Steam manifests, matching)


# ── platform pieces list_installed.py needs ────────────────────────────────────────────────────────
def _xdg_open(target) -> None:
    opener = shutil.which("xdg-open") or shutil.which("gio")
    if not opener:
        raise OSError("xdg-open not found")
    args = [opener, "open", str(target)] if opener.endswith("gio") else [opener, str(target)]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _run(args: list[str], timeout: float = 10) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, errors="replace").stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _adopt_desktop_session() -> None:
    """Hermes' gateway runs as a systemd user service, which has no HYPRLAND_INSTANCE_SIGNATURE / WAYLAND_DISPLAY /
    DISPLAY and no Omarchy bin on PATH. Find the running desktop session ourselves so hyprctl, grim and app
    launches still reach the screen (a no-op when started from the desktop)."""
    run = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        socks = sorted((run / "hypr").glob("*/.socket.sock"), key=lambda p: p.stat().st_mtime, reverse=True)
        if socks:
            os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = socks[0].parent.name
    if not os.environ.get("WAYLAND_DISPLAY"):
        way = sorted(p.name for p in run.glob("wayland-*") if not p.name.endswith(".lock"))
        if way:
            os.environ["WAYLAND_DISPLAY"] = way[0]
    if not os.environ.get("DISPLAY") and Path("/tmp/.X11-unix/X0").exists():
        os.environ["DISPLAY"] = ":0"                       # XWayland / X11
    os.environ.setdefault("XDG_RUNTIME_DIR", str(run))
    path = os.environ.get("PATH", "").split(os.pathsep)
    for extra in ("/usr/share/omarchy/bin", str(Path.home() / ".local/share/omarchy/bin")):
        if Path(extra).is_dir() and extra not in path:
            path.append(extra)
    os.environ["PATH"] = os.pathsep.join(path)


_adopt_desktop_session()
HYPRLAND = bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")) and shutil.which("hyprctl") is not None


def hypr(*args: str) -> str:
    return _run(["hyprctl", *args], timeout=5)


def windows() -> list[dict]:
    """Top-level windows: [{id, pid, cls, title, at, size}], most recently focused first on Hyprland (hyprctl),
    via wmctrl on X11. Empty when neither is available."""
    out = []
    if HYPRLAND:
        try:
            clients = json.loads(hypr("-j", "clients") or "[]")
        except ValueError:
            clients = []
        for c in sorted(clients, key=lambda c: c.get("focusHistoryID", 99)):
            if c.get("mapped", True):
                out.append({"id": c["address"], "pid": c.get("pid", 0), "cls": (c.get("class") or "").lower(),
                            "title": c.get("title") or "", "at": c.get("at"), "size": c.get("size")})
        return out
    if shutil.which("wmctrl"):
        for line in _run(["wmctrl", "-lpx"]).splitlines():
            parts = line.split(None, 5)
            if len(parts) >= 5:
                out.append({"id": parts[0], "pid": int(parts[2]) if parts[2].isdigit() else 0,
                            "cls": parts[3].lower(), "title": parts[5] if len(parts) > 5 else ""})
    return out


def activate(win_id: str) -> bool:
    if HYPRLAND:
        return "ok" in hypr("dispatch", "focuswindow", f"address:{win_id}").lower()
    if shutil.which("wmctrl"):
        return subprocess.run(["wmctrl", "-ia", win_id], capture_output=True).returncode == 0
    if shutil.which("xdotool"):
        return subprocess.run(["xdotool", "windowactivate", "--sync", str(int(win_id, 16))],
                              capture_output=True).returncode == 0
    return False


BROWSER_CLASSES = re.compile(r"(chrom|firefox|brave|vivaldi|opera|edge|whale|librewolf|zen)", re.I)


def _open_web(url: str) -> None:
    """Default browser, then raise the browser window (an existing browser only adds a tab behind other windows)."""
    _xdg_open(url)
    for _ in range(10):
        time.sleep(0.3)
        wins = [w for w in windows() if BROWSER_CLASSES.search(w["cls"])]
        if wins:
            activate(wins[0 if HYPRLAND else -1]["id"])        # hyprctl: most recent first; wmctrl: stacking
            return


def processes_in(folder: str) -> list[str]:
    if not folder:
        return []
    found = set()
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if exe.startswith(folder) or folder in cmd:
            found.add(Path(exe).name)
    return sorted(found)


def _steam_roots() -> list[Path]:
    home = Path.home()
    return [p for p in (home / ".local/share/Steam", home / ".steam/steam", home / ".steam/root",
                        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam") if p.exists()]


li.STEAM_ROOTS = _steam_roots()
li.EPIC_MANIFESTS = Path("/nonexistent")
li.xbox_games = lambda: []
li.uninstall_entries = lambda: []
li._open_web = _open_web
li.processes_in = processes_in
if not hasattr(os, "startfile"):
    os.startfile = _xdg_open                      # list_installed.launch() starts steam://rungameid/<id> with it


# ── apps from .desktop entries ─────────────────────────────────────────────────────────────────────
# Korean names for the usual desktop apps: (spoken names, desktop ids / commands to try in order)
BUILTIN = [
    (["메모장", "노트패드", "notepad", "메모", "텍스트편집기", "texteditor"],
     ["org.gnome.TextEditor", "gnome-text-editor", "org.gnome.gedit", "gedit", "org.kde.kate", "kate", "kwrite",
      "mousepad", "xed", "pluma", "omarchy-launch-editor"]),
    (["계산기", "calculator", "calc"], ["org.gnome.Calculator", "gnome-calculator", "org.kde.kcalc", "kcalc",
                                       "galculator", "mate-calc"]),
    (["그림판", "paint", "페인트"], ["com.github.PintaProject.Pinta", "pinta", "org.kde.kolourpaint", "kolourpaint",
                                  "com.github.maoschanz.drawing", "drawing"]),
    (["파일탐색기", "탐색기", "파일관리자", "파일", "explorer", "내pc", "내컴퓨터", "files"],
     ["org.gnome.Nautilus", "nautilus", "org.kde.dolphin", "dolphin", "thunar", "nemo", "pcmanfm", "caja"]),
    (["설정", "시스템설정", "settings"], ["org.gnome.Settings", "gnome-control-center", "systemsettings",
                                       "xfce4-settings-manager", "cinnamon-settings", "omarchy-menu"]),
    (["작업관리자", "시스템모니터", "taskmanager"], ["org.gnome.SystemMonitor", "gnome-system-monitor",
                                              "org.kde.plasma-systemmonitor", "plasma-systemmonitor",
                                              "xfce4-taskmanager", "mate-system-monitor",
                                              "omarchy-launch-or-focus-tui btop"]),
    (["터미널", "terminal", "콘솔"], ["xdg-terminal-exec", "org.gnome.Console", "kgx", "org.gnome.Terminal", "gnome-terminal",
                                   "org.kde.konsole", "konsole", "xfce4-terminal", "x-terminal-emulator"]),
    (["캡처도구", "캡쳐도구", "스크린샷", "snippingtool"], ["org.gnome.Screenshot", "gnome-screenshot",
                                                   "org.kde.spectacle", "spectacle", "flameshot",
                                                   "omarchy-capture-screenshot"]),
]


def _desktop_dirs() -> list[Path]:
    data = [os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))]
    data += os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
    data += ["/var/lib/flatpak/exports/share", str(Path.home() / ".local/share/flatpak/exports/share"),
             "/var/lib/snapd/desktop"]
    return [Path(d) / "applications" for d in dict.fromkeys(data) if (Path(d) / "applications").is_dir()]


def desktop_apps() -> list[dict]:
    """[{id, name, names, exec}] for visible applications."""
    apps, seen = [], set()
    for d in _desktop_dirs():
        for f in sorted(d.rglob("*.desktop")):
            did = f.relative_to(d).as_posix().replace("/", "-")[:-8]
            if did in seen:
                continue
            seen.add(did)
            fields, section = {}, None
            try:
                for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith("["):
                        section = line
                        continue
                    if section == "[Desktop Entry]" and "=" in line:
                        k, v = line.split("=", 1)
                        fields.setdefault(k.strip(), v.strip())
            except OSError:
                continue
            if fields.get("Type") != "Application" or fields.get("NoDisplay") == "true" or \
                    fields.get("Hidden") == "true" or not fields.get("Exec"):
                continue
            name = fields.get("Name[ko]") or fields.get("Name") or did
            names = {fields.get("Name", ""), fields.get("Name[ko]", ""), fields.get("GenericName[ko]", ""), did,
                     did.split(".")[-1]}
            apps.append({"id": did, "name": name, "names": [n for n in names if n], "exec": fields["Exec"],
                         "desktop": True})
    return sorted(apps, key=lambda a: a["name"].lower())


def _exec_args(exec_line: str) -> list[str]:
    args = shlex.split(exec_line)
    return [a for a in args if not re.fullmatch(r"%[fFuUdDnNickvm]", a)]


def start_app(app: dict) -> None:
    if shutil.which("uwsm-app"):                       # Omarchy: apps run in their own systemd scope
        target = f"{app['id']}.desktop" if app.get("desktop") else None
        args = ["uwsm-app", "--", target] if target else ["uwsm-app", "--", *_exec_args(app["exec"])]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return
    if app.get("desktop") is False:
        subprocess.Popen(_exec_args(app["exec"]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return
    if shutil.which("gtk-launch"):
        r = subprocess.run(["gtk-launch", app["id"]], capture_output=True, timeout=15)
        if r.returncode == 0:
            return
    subprocess.Popen(_exec_args(app["exec"]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def _candidates() -> list[tuple]:
    """(display, kind, target, key)"""
    apps = desktop_apps()
    by_id = {a["id"].lower(): a for a in apps}
    cands = []
    for names, ids in BUILTIN:
        hit = next((by_id[i.lower()] for i in ids if i.lower() in by_id), None)
        if hit is None:                                     # no .desktop entry: a bare command on PATH
            cmd = next((i for i in ids if shutil.which(i.split()[0])), None)
            hit = {"id": cmd.split()[0], "name": cmd.split()[0], "exec": cmd, "desktop": False} if cmd else None
        if hit:
            cands += [(f"{names[0]} ({hit['name']})", "app", hit, li._okey(n)) for n in names]
    for a in apps:
        cands += [(a["name"], "app", a, li._okey(n)) for n in a["names"]]
    for g in li.all_entries():
        label = f"{g['name']} ({g['store']} 게임)"
        cands.append((label, "game", g["name"], li._okey(g["name"])))
        gk = li._okey(g["name"])
        for ko, en in li.KO_ALIASES.items():
            if len(en) >= 5 and en in gk:
                cands.append((label, "game", g["name"], ko))
    return cands


def _match(query: str, cands: list[tuple]) -> tuple[list[tuple], str | None]:
    q = li._okey(query)
    exact = [c for c in cands if c[3] == q]
    if exact:
        return exact, None
    partial = [c for c in cands if len(q) >= 3 and c[3] and
               (q in c[3] or (c[3] in q and len(c[3]) >= max(4, 0.75 * len(q))))]
    if partial:
        return partial, None
    jq = li._jamo(q)
    hangul = bool(re.search(r"[가-힣]", q))
    scored = sorted(((SequenceMatcher(None, jq, li._jamo(c[3])).ratio(), c) for c in cands if c[3]),
                    key=lambda x: -x[0])
    hits = [c for s, c in scored if s >= (0.7 if hangul else 0.85)][:1]
    if hits:
        return hits, None
    name, _sim = li._sound_match(query, [c[0] for c in cands])
    if name:
        return [c for c in cands if c[0] == name][:1], f"('{query}'은(는) '{name}'와 소리가 가장 비슷해서 그걸 열어요)"
    near = list(dict.fromkeys(c[0] for _s, c in scored))[:3]
    return [], f"'{query}'와 맞는 앱을 이 PC에서 찾지 못했어요. 비슷한 설치된 앱: {', '.join(near)}"


def open_app(query: str, dry_run: bool = False) -> int:
    site = li.open_website(query, dry_run)
    if site is not None:
        return site
    if not li._okey(query):
        print("무엇을 열지 이름을 알려 주세요.")
        return 1
    hits, note = _match(query, _candidates())
    if not hits:
        web = li.open_web_fallback(query, dry_run)       # 'Gemini' etc.: no app here, the web page is the service
        if web is not None:
            return web
    if note:
        print(note)
    if not hits:
        return 1
    unique = list(dict.fromkeys(c[0] for c in hits))
    if len({c[2]["id"] if c[1] == "app" else c[2] for c in hits}) > 1:      # the same app under two names is one
        print("어느 걸 열까요? " + ", ".join(unique[:5]))
        return 2
    display, kind, target, _k = hits[0]
    if kind == "game":
        return li.launch(target, dry_run)
    if dry_run:
        print(f"[dry-run] {display} -> {target['id']} ({target['exec']})")
        return 0
    before = {w["id"] for w in windows()}
    start_app(target)
    for _ in range(20):
        time.sleep(0.3)
        fresh = [w for w in windows() if w["id"] not in before]
        if fresh:
            activate(fresh[-1]["id"])
            break
    print(f"{display.split(' (')[0]} 열었어요.")
    return 0


# ── close ──────────────────────────────────────────────────────────────────────────────────────────
def close_app(query: str, dry_run: bool = False) -> int:
    raw = query.strip()
    low = re.sub(r"\s+", "", raw.lower())
    wins = windows()
    for site, titles in li.SITE_TITLES.items():             # a website: close just its tab (Ctrl+W)
        if low.startswith(site) or any(low.startswith(t.lower()) for t in titles):
            tabs = [w for w in wins if BROWSER_CLASSES.search(w["cls"]) and any(t.lower() in w["title"].lower()
                                                                             for t in titles)]
            if not tabs:
                print(f"{site} 탭이 열린 브라우저 창을 찾지 못했어요.")
                return 1
            if dry_run:
                print(f"[dry-run] {tabs[0]['title']} 탭 닫기 (Ctrl+W)")
                return 0
            activate(tabs[0]["id"])
            time.sleep(0.3)
            if HYPRLAND:
                hypr("dispatch", "sendshortcut", f"CTRL, W, address:{tabs[0]['id']}")
            elif shutil.which("xdotool"):
                subprocess.run(["xdotool", "key", "--clearmodifiers", "ctrl+w"], capture_output=True)
            else:
                print("탭을 닫으려면 xdotool이 필요해요.")
                return 1
            print(f"{site} 탭을 닫았어요.")
            return 0
    key = li._okey(raw)
    game = li.find_game(raw)
    if game and len(game) == 1 and game[0].get("dir"):     # a game: its processes get SIGTERM
        procs = [int(p) for p in os.listdir("/proc") if p.isdigit() and _in_dir(int(p), game[0]["dir"])]
        if procs:
            if dry_run:
                print(f"[dry-run] {game[0]['name']} 종료 (pid {procs})")
                return 0
            for pid in procs:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            print(f"{li.ko_name(game[0]['name'])}을(를) 종료했어요.")
            return 0
    hits, _note = _match(raw, [c for c in _candidates() if c[1] == "app"])
    classes = set()
    for c in hits:
        app = c[2]
        classes |= {app["id"].lower().split(".")[-1], Path(_exec_args(app["exec"])[0]).name.lower()
                    if _exec_args(app["exec"]) else ""}
    classes.discard("")
    targets = [w for w in wins if (key and (key in li._okey(w["title"]) or key in w["cls"].replace(".", "")))
               or any(cl and cl in w["cls"] for cl in classes)]
    if targets:
        if dry_run:
            print("[dry-run] 닫을 창: " + ", ".join(w["title"] for w in targets))
            return 0
        for w in targets:                                    # polite close, apps may ask to save
            if HYPRLAND:
                hypr("dispatch", "closewindow", f"address:{w['id']}")
            else:
                subprocess.run(["wmctrl", "-ic", w["id"]], capture_output=True)
        print(f"{raw} 창을 닫았어요.")
        return 0
    names = sorted(classes)
    if names and not wins and shutil.which("pkill"):         # no window list (Wayland): ask the process to quit
        if dry_run:
            print(f"[dry-run] pkill -TERM -x {names}")
            return 0
        done = [n for n in names if subprocess.run(["pkill", "-TERM", "-x", n], capture_output=True).returncode == 0]
        if done:
            print(f"{raw} 종료했어요.")
            return 0
    print(f"'{raw}' 창을 찾지 못했어요. 열려 있지 않은 것 같아요.")
    return 1


def _in_dir(pid: int, folder: str) -> bool:
    try:
        return os.readlink(f"/proc/{pid}/exe").startswith(folder) or \
            folder in Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return False


# ── info modes ─────────────────────────────────────────────────────────────────────────────────────
def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f}GB"


def sysinfo() -> int:
    osname = ""
    try:
        osname = re.search(r'^PRETTY_NAME="?([^"\n]+)', Path("/etc/os-release").read_text(), re.M).group(1)
    except (OSError, AttributeError):
        pass
    cpu = ""
    try:
        cpu = re.search(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(), re.M).group(1)
    except (OSError, AttributeError):
        pass
    mem = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":", 1)
        mem[k] = int(v.split()[0]) * 1024
    load = os.getloadavg()
    up = float(Path("/proc/uptime").read_text().split()[0])
    print(f"OS: {osname or sys.platform} (커널 {os.uname().release})")
    print(f"CPU: {cpu} ({os.cpu_count()}스레드), 부하 {load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}")
    total, avail = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
    print(f"메모리: {_gb(total - avail)} 사용 / {_gb(total)} (남은 {_gb(avail)})")
    for mount in dict.fromkeys(["/", str(Path.home())]):
        try:
            du = shutil.disk_usage(mount)
            print(f"디스크 {mount}: {_gb(du.used)} 사용 / {_gb(du.total)} (남은 {_gb(du.free)})")
        except OSError:
            pass
    if shutil.which("nvidia-smi"):
        g = _run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
                  "--format=csv,noheader,nounits"]).strip()
        for line in g.splitlines():
            n, used, tot, util, temp = [x.strip() for x in line.split(",")]
            print(f"GPU: {n}, VRAM {used}/{tot}MB, 사용률 {util}%, {temp}°C")
        # who holds the VRAM, so the answer doesn't guess ('게임 중인가 봐요' when it is our own local model)
        apps = _run(["nvidia-smi", "--query-compute-apps=process_name,used_memory", "--format=csv,noheader,nounits"])
        users = []
        for line in apps.splitlines():
            name, _, mem = line.rpartition(",")
            base = os.path.basename(name.strip().split()[0]) if name.strip() else ""
            label = {"llama-server": "로컬 AI 모델(지휘자 9B)", "ollama": "Ollama AI 모델"}.get(base, base)
            if mem.strip().isdigit() and int(mem) >= 200:
                users.append((int(mem), label))
        if users:
            print("VRAM 쓰는 프로그램: " + ", ".join(f"{label} {mem}MB" for mem, label in sorted(users, reverse=True)))
    for bat in Path("/sys/class/power_supply").glob("BAT*"):
        try:
            print(f"배터리: {(bat / 'capacity').read_text().strip()}% ({(bat / 'status').read_text().strip()})")
        except OSError:
            pass
    print(f"켜진 지: {int(up // 3600)}시간 {int(up % 3600 // 60)}분")
    return 0


def topmem() -> int:
    out = _run(["ps", "-eo", "rss,comm", "--sort=-rss"]).splitlines()[1:11]
    print("메모리를 많이 쓰는 프로세스:")
    for line in out:
        rss, comm = line.split(None, 1)
        print(f"- {comm}: {int(rss) / 1024:.0f}MB")
    return 0


def tabs() -> int:
    wins = [w for w in windows() if BROWSER_CLASSES.search(w["cls"])]
    if not wins:
        print("열린 브라우저 창이 없어요 (또는 wmctrl이 없어요).")
        return 0
    print("브라우저 창 (각 창의 현재 탭):")
    for w in wins:
        print(f"- {w['title']}")
    return 0


def screenshot(process: str = "") -> int:
    folder = os.path.join(str(HERE), "screenshots")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("shot-%Y%m%d-%H%M%S.png"))
    tools = [["grim", path], ["gnome-screenshot", "-f", path], ["spectacle", "-b", "-n", "-o", path],
             ["scrot", path], ["import", "-window", "root", path]]
    if process and HYPRLAND and shutil.which("grim"):        # one window: grim with its geometry
        w = next((x for x in windows() if process.lower() in x["cls"] or process.lower() in x["title"].lower()), None)
        if w and w.get("at") and w.get("size"):
            (x0, y0), (ww, hh) = w["at"], w["size"]
            tools.insert(0, ["grim", "-g", f"{x0},{y0} {ww}x{hh}", path])
    elif process and shutil.which("xdotool"):
        w = next((x for x in windows() if process.lower() in x["cls"] or process.lower() in x["title"].lower()), None)
        if w and shutil.which("import"):
            tools.insert(0, ["import", "-window", str(int(w["id"], 16)), path])
    for t in tools:
        if shutil.which(t[0]) and subprocess.run(t, capture_output=True, timeout=20).returncode == 0 \
                and os.path.exists(path):
            print(f"스크린샷 저장: {path}")
            return 0
    print("스크린샷 도구(grim, gnome-screenshot, scrot, import)를 찾지 못했어요.")
    return 1


# Steam installs these tools like games; they are not something the user plays (2026-11-22: "Steam Linux Runtime 4.0"
# was read out as a game)
_STEAM_TOOLS = re.compile(r"^(steam linux runtime|proton\b|steamworks common|steam runtime)", re.I)


def games() -> int:
    steam = [g for g in li.steam_games() if not _STEAM_TOOLS.search(str(g.get("name") if isinstance(g, dict) else g))]
    print(f"설치된 게임 {len(steam)}개")
    if steam:
        print("[Steam] " + ", ".join(li.ko_name(i) for i in steam))
    return 0


def apps(filt: str = "") -> int:
    found = [a for a in desktop_apps() if filt.lower() in (a["name"] + " " + a["id"]).lower()]
    print(f"설치된 프로그램 {len(found)}개" + (f" ('{filt}' 포함)" if filt else ""))
    for a in found:
        print(f"- {a['name']} ({a['id']})")
    return 0


def game_size(query: str) -> int:
    hits = li.find_game(query)
    if len(hits) != 1:
        return li.game_size(query)                          # none / several: the shared wording
    g = hits[0]
    size = li._measure(g)
    if not size:
        print(f"{g['name']}의 설치 폴더를 찾지 못해서 용량을 잴 수 없어요.")
        return 1
    ko = li.ko_name(g["name"])
    said = re.search(r"\(([^()]+)\)$", ko).group(1) if ko != g["name"] else g["name"]
    try:
        free = shutil.disk_usage(g["dir"]).free
        print(f"{said}, {li._gb(size)} 설치돼 있어요. 그 디스크 남은 공간은 {li._gb(free)}예요.")
    except OSError:
        print(f"{said}, {li._gb(size)} 설치돼 있어요.")
    return 0


# ── command line (same switches as pc_helper.ps1) ──────────────────────────────────────────────────
def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(add_help=False)
    for opt in ("Mode", "Process", "WindowTitle", "Name", "App", "Query", "Filter"):
        ap.add_argument(f"-{opt}", f"--{opt.lower()}", dest=opt.lower(), default="")
    ap.add_argument("--dry-run", "-DryRun", dest="dry_run", action="store_true")
    a, rest = ap.parse_known_args()
    mode = (a.mode or "all").lower()
    target = next((x for x in (a.name, a.app, a.query, a.process, a.windowtitle, a.filter, " ".join(rest)) if x), "")
    if mode in ("open", "launch", "run", "start", "app", "game", "exec"):
        return open_app(target, a.dry_run)
    if mode in ("shorts", "latest-shorts"):
        return li.youtube_latest(target, a.dry_run, "shorts")
    if mode in ("size", "disk", "gamesize"):
        return game_size(target)
    if mode in ("channel", "youtube-channel"):
        return li.youtube_channel(target, a.dry_run)
    if mode in ("latest", "newest", "youtube-latest"):
        return li.youtube_latest(target, a.dry_run)
    if mode in ("close", "quit", "exit", "kill", "stop", "shut", "end"):
        return close_app(target, a.dry_run)
    if mode in ("find", "search", "apps", "programs", "installed", "list") and target:
        rc = open_app(target, dry_run=True)
        if rc == 0:
            print(f'열려면: -Mode open -Name "{target}"')
        return rc
    if mode in ("apps", "programs", "installed"):
        return apps(a.filter)
    if mode == "games":
        return games()
    if mode == "sysinfo":
        return sysinfo()
    if mode == "topmem":
        return topmem()
    if mode == "tabs":
        return tabs()
    if mode == "screenshot":
        return screenshot(a.process)
    if mode == "all":
        sysinfo()
        tabs()
        return 0
    print(f"알 수 없는 모드 '{mode}'. 사용법: -Mode sysinfo | topmem | tabs | screenshot [-Process firefox] | "
          "open -Name <앱/게임/사이트 이름> | close -Name <이름> | find -Name <이름> | games | apps")
    return 2


if __name__ == "__main__":
    sys.exit(main())
