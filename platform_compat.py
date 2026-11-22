"""Windows / Linux differences in one place.

On Windows everything behaves as before (hex for ASR, PowerShell helpers, user32 keys, a named mutex).
On Linux the same app runs with:
  ASR          faster-whisper on the CPU (hex is a Windows app)
  media keys   playerctl (MPRIS: browsers, mpv, Spotify ...), volume/mute via wpctl or pactl
  YouTube keys xdotool (X11): focus the YouTube window, send f / j / l / arrows
  open files   xdg-open
  PC helper    hermes_workspace/pc_helper_linux.py (same -Mode/-Name arguments as pc_helper.ps1)
  one instance an abstract Unix socket, which also takes commands: `hermes_voice.py --toggle` from a desktop
               keyboard shortcut works where a global hotkey cannot be grabbed (Wayland)
  no display   headless mode: no tray / bubbles, conversation lines go to the terminal, Enter = F8
  Hyprland     (Omarchy) windows are found / focused / closed and sent keys through hyprctl, F8 is a Hyprland
               binding that runs `--toggle`, the tray is a StatusNotifier item in Waybar (AppIndicator), and the
               Tk bubbles are scaled for XWayland's force_zero_scaling
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")
IS_HYPRLAND = IS_LINUX and bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))
IS_WAYLAND = IS_LINUX and (bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland")
IS_OMARCHY = IS_LINUX and (Path.home() / ".local" / "share" / "omarchy").is_dir()
APP_DIR = Path(__file__).resolve().parent

# subprocess flags: Windows only (POSIX Popen rejects non-zero creationflags)
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
DETACHED = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW) if IS_WIN else 0


# ── paths ────────────────────────────────────────────────────────────────────────────────────────
# The local 9B conductor's project (training data, LoRA adapters, coach notes, guide drafts) exists once, on the
# Windows partition; Linux reads and writes the same files there so progress on either system is shared.
WIN_HOME_ON_LINUX = Path(os.environ.get("WIN_HOME_ON_LINUX") or "/mnt/windows/Users/incho")


def shared_path(p: str | os.PathLike) -> Path:
    """A path written on either system, as this system sees it: 'C:\\Users\\incho\\x' -> /mnt/windows/Users/incho/x
    on Linux (files shared through the Windows partition), unchanged on Windows."""
    s = str(p)
    if not IS_WIN and len(s) > 2 and s[1] == ":" and s[0].upper() == "C":
        return Path("/mnt/windows") / s[3:].replace("\\", "/")
    return Path(s)


NEW_MODEL = (Path.home() if IS_WIN else WIN_HOME_ON_LINUX) / "Documents" / "claude code" / "new-model"
NEW_MODEL_PY = (NEW_MODEL / ".venv" / "Scripts" / "python.exe" if IS_WIN
                else Path.home() / ".local" / "share" / "new-model-venv" / "bin" / "python")


def hermes_home() -> Path:
    if os.environ.get("HERMES_HOME"):
        return Path(os.environ["HERMES_HOME"])
    if IS_WIN:
        return Path(os.environ["LOCALAPPDATA"]) / "hermes"
    return Path.home() / ".hermes"


def hex_root() -> Path:
    return Path(os.environ.get("APPDATA", str(Path.home() / ".config"))) / "hex"


def workspace() -> Path:
    """Hermes_Workspace: notes and the PC helper scripts Hermes calls."""
    if os.environ.get("HERMES_WORKSPACE"):
        return Path(os.environ["HERMES_WORKSPACE"])
    if not IS_WIN and (Path.home() / "Hermes_Workspace").is_dir():
        return Path.home() / "Hermes_Workspace"        # dual-boot: the folder shared with Windows (Hermes' skills use it)
    return Path.home() / "Documents" / "Hermes_Workspace"


def venv_python(gui: bool = False) -> Path:
    """This app's own venv interpreter (pythonw on Windows for no console)."""
    if IS_WIN:
        p = APP_DIR / ".venv" / "Scripts" / ("pythonw.exe" if gui else "python.exe")
    else:
        p = APP_DIR / ".venv" / "bin" / "python"
    return p if p.exists() else Path(sys.executable)


VENV_PY_GLOB = "venv/Scripts/python.exe" if IS_WIN else "venv/bin/python"


def ffmpeg(hermes: Path) -> str:
    bundled = hermes / "tools" / "ffmpeg-9.0.1-win32-x64" / "bin" / "ffmpeg.exe"
    if IS_WIN and bundled.exists():
        return str(bundled)
    return shutil.which("ffmpeg") or str(bundled)


def hermes_tool_python(hermes: Path) -> str:
    """Python that runs Hermes' helper scripts (escalate.py): Hermes' bundled one on Windows."""
    if IS_WIN:
        return str(hermes / "tools" / "python-3.14.7+20260901-win32-x64" / "python.exe")
    return shutil.which("python3") or sys.executable


def pc_helper_command() -> list[str]:
    """argv prefix for the PC helper; append ['-Mode', mode, '-Name', name]."""
    if IS_WIN:
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                str(workspace() / "pc_helper.ps1")]
    script = workspace() / "pc_helper_linux.py"
    if not script.exists():
        script = APP_DIR / "hermes_workspace" / "pc_helper_linux.py"
    return [shutil.which("python3") or sys.executable, str(script)]


def pc_helper_shell() -> str:
    """The same command as one line for Hermes' terminal tool (quoted for its shell)."""
    if IS_WIN:
        return (f'powershell -NoProfile -ExecutionPolicy Bypass -File '
                f'"{(workspace() / "pc_helper.ps1").as_posix()}"')
    return " ".join(f'"{a}"' if " " in a else a for a in pc_helper_command())


def open_path(target) -> None:
    """os.startfile on Windows, xdg-open elsewhere (files, folders, URLs, steam:// links)."""
    if IS_WIN:
        os.startfile(target)                                  # noqa: windows only
        return
    opener = shutil.which("xdg-open") or shutil.which("gio")
    if not opener:
        raise OSError("xdg-open not found")
    args = [opener, "open", str(target)] if opener.endswith("gio") else [opener, str(target)]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def spawn_detached(args: list[str], cwd: str | None = None, env: dict | None = None) -> subprocess.Popen:
    if IS_WIN:
        last = None
        for flags in (0x00000008 | 0x00000200 | 0x01000000, 0x00000008 | 0x00000200):   # detached (+breakaway)
            try:
                return subprocess.Popen(args, cwd=cwd, env=env, creationflags=flags, close_fds=True)
            except OSError as exc:
                last = exc
        raise last
    return subprocess.Popen(args, cwd=cwd, env=env, close_fds=True, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def spawn_low_priority(args: list[str], cwd: str | None = None) -> subprocess.Popen:
    """Background job (nightly self-improvement) that must not slow the voice app."""
    if IS_WIN:
        return subprocess.Popen(args, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=0x08000000 | 0x00004000)   # no window, below-normal priority
    return subprocess.Popen(args, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            preexec_fn=lambda: os.nice(10))


def has_display() -> bool:
    if IS_WIN:
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# ── one instance + control socket (Linux) ────────────────────────────────────────────────────────
_SOCK_NAME = "\0hermes-voice-bridge"
_instance_sock: socket.socket | None = None


def single_instance(restart: bool) -> bool:
    """Own the app's single-instance lock. A restart waits up to 15 s for the old instance to exit."""
    global _instance_sock
    wait_until = time.time() + (15 if restart else 0)
    if IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        while True:
            handle = k32.CreateMutexW(None, False, "Global\\HermesVoiceBridge")
            if k32.GetLastError() != 183:                      # ERROR_ALREADY_EXISTS
                return True
            k32.CloseHandle(handle)
            if time.time() >= wait_until:
                return False
            time.sleep(0.3)
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.bind(_SOCK_NAME + f"-{os.getuid()}")
            s.listen(4)
            _instance_sock = s
            return True
        except OSError:
            s.close()
            if time.time() >= wait_until:
                return False
            time.sleep(0.3)


def serve_commands(handlers: dict) -> None:
    """Commands from `hermes_voice.py --toggle` etc. (Linux): one word per connection."""
    if _instance_sock is None:
        return

    def loop() -> None:
        while True:
            try:
                conn, _ = _instance_sock.accept()
                with conn:
                    word = conn.recv(64).decode("utf-8", "replace").strip()
                    fn = handlers.get(word)
                    conn.sendall(b"ok\n" if fn else b"unknown\n")
                if fn:
                    fn()
            except Exception:
                time.sleep(0.2)
    threading.Thread(target=loop, daemon=True, name="control-socket").start()


def send_command(word: str) -> bool:
    """Send a command to the running instance; False if none is running."""
    if IS_WIN:
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(_SOCK_NAME + f"-{os.getuid()}")
        s.sendall(word.encode())
        return s.recv(16).startswith(b"ok")
    except OSError:
        return False
    finally:
        s.close()


# ── speech-to-text on Linux: faster-whisper ──────────────────────────────────────────────────────
_WHISPER: dict[str, object] = {}
_WHISPER_LOCK = threading.Lock()
# hex model names the config/self-improvement use -> whisper sizes
_HEX_TO_WHISPER = {"whisper_large_v3_turbo": "large-v3-turbo", "whisper_large_v3": "large-v3",
                   "whisper_medium": "medium", "whisper_small": "small", "whisper_base": "base"}
# Whisper's well-known 'subtitles' it invents for silence / noise in Korean
_HALLUCINATIONS = re.compile(r"(시청해\s?주셔서\s?감사|구독과\s?좋아요|구독\s?좋아요|다음\s?영상에서\s?만나|"
                             r"자막\s?(제작|제공)|MBC\s?뉴스|끝까지\s?시청|감사합니다\.?$)")


def _preload_cuda12() -> None:
    """ctranslate2 (faster-whisper) is built for CUDA 12 and dlopens libcublas.so.12 / libcudnn*.so.9; Arch ships
    CUDA 13. The pip wheels nvidia-cublas-cu12 / nvidia-cudnn-cu12 in the venv carry them: load them globally first
    so ctranslate2's dlopen finds them (no LD_LIBRARY_PATH needed)."""
    import ctypes
    import glob
    import site
    for sp in site.getsitepackages():
        for pat in ("nvidia/cublas/lib/libcublasLt.so.12", "nvidia/cublas/lib/libcublas.so.12",
                    "nvidia/cudnn/lib/libcudnn*.so.9"):
            for lib in sorted(glob.glob(os.path.join(sp, pat))):
                try:
                    ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    pass


def _whisper_model(size: str, cfg: dict):
    with _WHISPER_LOCK:
        m = _WHISPER.get(size)
        if m is None:
            from faster_whisper import WhisperModel
            # 'auto' (default): the GPU when there is one - 5 s -> 0.3 s for the big second pass, 1.3 -> 0.15 s
            # for the first (RTX 3060 next to the 9B; both whisper models take ~1 GB)
            dev = cfg.get("linux_asr_device") or "auto"
            m = None
            if dev in ("auto", "cuda"):
                try:
                    import ctranslate2
                    if ctranslate2.get_cuda_device_count() > 0:
                        _preload_cuda12()
                        m = WhisperModel(size, device="cuda",
                                         compute_type=cfg.get("linux_asr_compute_type_gpu", "int8_float16"))
                        import numpy as np
                        list(m.transcribe(np.zeros(16000, np.float32), language="ko")[0])   # fail here, not mid-phrase
                except Exception as e:  # noqa: BLE001
                    import logging
                    logging.getLogger("hermes-voice").warning("whisper %s on GPU failed (%s); using CPU", size, e)
                    m = None
            if m is None:
                m = WhisperModel(size, device="cpu", compute_type=cfg.get("linux_asr_compute_type", "int8"),
                                 cpu_threads=int(cfg.get("linux_asr_threads", 0) or 0))
            _WHISPER[size] = m
        return m


def whisper_size(model: str, cfg: dict) -> str:
    """Map a configured (hex) model name to a whisper size: the first pass uses linux_asr_model,
    the 'big model' second pass linux_asr_model_second."""
    if model == cfg.get("asr_model_second") or model in _HEX_TO_WHISPER:
        return cfg.get("linux_asr_model_second") or _HEX_TO_WHISPER.get(model, "large-v3-turbo")
    # on the GPU the big model takes ~0.25 s, and the small one heard '미국 증시 브리핑 좀 해줘봐' as '응급증 시 브리핑 좀
    # 해줘봐 낭렬치' (20:20, answered as some other briefing for 216 s): first pass = the big model there
    return cfg.get("linux_asr_model") or ("large-v3-turbo" if asr_on_gpu(cfg) else "small")


_GPU_OK: list[bool] = []


def asr_on_gpu(cfg: dict) -> bool:
    if IS_WIN or (cfg.get("linux_asr_device") or "auto") == "cpu":
        return False
    if not _GPU_OK:
        try:
            import ctranslate2
            _GPU_OK.append(ctranslate2.get_cuda_device_count() > 0)
        except Exception:  # noqa: BLE001
            _GPU_OK.append(False)
    return _GPU_OK[0]


def asr_second_pass_differs(first: str, second: str, cfg: dict) -> bool:
    """Linux: the second pass is only worth it when it is a different (bigger) model than the first."""
    return IS_WIN or whisper_size(first, cfg) != whisper_size(second, cfg)


def _load_16k(path: str):
    """Our own WAVs as a 16 kHz float32 mono array. faster-whisper's file path goes through PyAV, and
    faster-whisper 1.2.1 passes av.open(metadata_errors=...) which PyAV 19 removed (TypeError on every phrase)."""
    import numpy as np
    import soundfile as sf
    audio, rate = sf.read(path, dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if rate != 16000:
        n = int(round(len(audio) * 16000 / rate))
        audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
    return audio


_LEARNED_FIXES = Path(__file__).resolve().parent / "learned" / "asr_fixes.json"
_learned_words: tuple[float, list[str]] = (-1.0, [])


def asr_hotwords(cfg: dict, limit: int = 60) -> str:
    """The hint list for Whisper: linux_asr_hotwords plus the right words of the fix rules the nightly run learned
    (learned/asr_fixes.json, shared with Windows; mostly from the user's own '…가 아니라 …' corrections). The rules
    fix the text afterwards, the hint helps it hear right in the first place. Empty config = no hints at all."""
    global _learned_words
    base = (cfg.get("linux_asr_hotwords") or "").split()
    if not base:
        return ""
    try:
        mt = _LEARNED_FIXES.stat().st_mtime
        if mt != _learned_words[0]:
            rules = json.loads(_LEARNED_FIXES.read_text(encoding="utf-8"))
            _learned_words = (mt, [w for r in rules for w in str(r.get("right", "")).split() if 2 <= len(w) <= 20])
    except (OSError, ValueError):
        _learned_words = (-1.0, [])
    words = list(dict.fromkeys(base + _learned_words[1]))
    return " ".join(words[:limit])


def linux_transcribe(path: str, model: str, cfg: dict) -> str:
    """Same contract as the hex CLI: text, or RuntimeError('no speech') when nothing was said."""
    size = whisper_size(model, cfg)
    wm = _whisper_model(size, cfg)
    segments, _info = wm.transcribe(_load_16k(path), language=cfg.get("language", "ko"), beam_size=int(cfg.get("linux_asr_beam", 1)),
                                    vad_filter=False, condition_on_previous_text=False,
                                    initial_prompt=cfg.get("linux_asr_prompt") or None,
                                    hotwords=asr_hotwords(cfg) or None)   # words the user says often
    parts = []
    for seg in segments:
        if seg.no_speech_prob > 0.75 and seg.avg_logprob < -0.8:
            continue
        parts.append(seg.text.strip())
    text = " ".join(p for p in parts if p).strip()
    if not text or (_HALLUCINATIONS.search(text) and len(text) < 30):
        raise RuntimeError("no speech was heard")
    return text


def warm_asr(cfg: dict) -> None:
    if IS_WIN:
        return
    try:
        _whisper_model(whisper_size(cfg.get("asr_model", ""), cfg), cfg)
    except Exception:
        pass


# ── media / volume / YouTube keys ────────────────────────────────────────────────────────────────
def _run(args: list[str], timeout: float = 5) -> bool:
    try:
        return subprocess.run(args, capture_output=True, timeout=timeout).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


def media_key(action: str, times: int = 1) -> bool:
    """playpause | next | prev | mute | volup | voldown (each volume step = 2%, like the Windows key)."""
    if IS_WIN:
        import ctypes
        vk = {"playpause": 0xB3, "next": 0xB0, "prev": 0xB1, "mute": 0xAD, "volup": 0xAF, "voldown": 0xAE}[action]
        user32 = ctypes.windll.user32
        for _ in range(max(1, times)):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, 2, 0)
            time.sleep(0.03)
        return True
    if action in ("playpause", "next", "prev"):
        cmd = {"playpause": "play-pause", "next": "next", "prev": "previous"}[action]
        if _have("playerctl") and _run(["playerctl", cmd]):
            return True
        key = {"playpause": "XF86AudioPlay", "next": "XF86AudioNext", "prev": "XF86AudioPrev"}[action]
        return _have("xdotool") and _run(["xdotool", "key", key])
    if action == "mute":
        if _have("wpctl") and _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]):
            return True
        return _have("pactl") and _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
    pct = 2 * max(1, times)
    sign = "+" if action == "volup" else "-"
    if _have("wpctl") and _run(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{pct}%{sign}"]):
        return True
    return _have("pactl") and _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{pct}%"])


def seek(seconds: int) -> bool:
    """Seek the playing media through MPRIS (works for YouTube in Chrome / Firefox)."""
    if not _have("playerctl"):
        return False
    return _run(["playerctl", "position", f"{abs(seconds)}{'+' if seconds > 0 else '-'}"])


_key_target: str | None = None          # Hyprland: the window send_keys() talks to


def focus_youtube_window() -> bool:
    """Put the browser window showing YouTube in front (Hyprland: hyprctl, X11: xdotool)."""
    global _key_target
    if IS_HYPRLAND:
        win = next((c for c in hypr_clients() if "youtube" in c.get("title", "").lower()), None)
        if not win:
            return False
        _key_target = win["address"]
        hypr_dispatch("focuswindow", f"address:{_key_target}")
        time.sleep(0.15)
        return True
    if not _have("xdotool"):
        return False
    try:
        r = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "YouTube"], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    wins = r.stdout.split()
    if not wins:
        return False
    return _run(["xdotool", "windowactivate", "--sync", wins[0]])


def send_keys(*keys: str, times: int = 1) -> bool:
    """xdotool-style key names ('f', 'ctrl+w', 'Right'). Hyprland: sendshortcut to the focused YouTube window."""
    if IS_HYPRLAND:
        ok = True
        for _ in range(max(1, times)):
            for k in keys:
                *mods, key = k.split("+")
                ok &= hypr_dispatch("sendshortcut", f"{' '.join(m.upper() for m in mods)}, {key}, "
                                                    f"{'address:' + _key_target if _key_target else 'activewindow'}")
            time.sleep(0.03)
        return ok
    if not _have("xdotool"):
        return False
    ok = True
    for _ in range(max(1, times)):
        ok &= _run(["xdotool", "key", "--clearmodifiers", *keys])
        time.sleep(0.03)
    return ok


def running_game() -> str | None:
    """Linux: a process running from a Steam library (steamapps/common/<Game>/...), Proton included."""
    skip = re.compile(r"(?i)(steamworks shared|proton|steam linux runtime|steamlinuxruntime|wallpaper_engine)")
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            continue
        cmd = raw.replace(b"\0", b" ").decode("utf-8", "replace")
        m = re.search(r"/steamapps/common/([^/]+)/", cmd)
        if m and not skip.search(m.group(1)):
            return m.group(1)
    return None


# ── Hyprland (Omarchy) ───────────────────────────────────────────────────────────────────────────
def hypr_json(*args: str):
    try:
        r = subprocess.run(["hyprctl", "-j", *args], capture_output=True, text=True, timeout=5)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def hypr_dispatch(*args: str) -> bool:
    try:
        r = subprocess.run(["hyprctl", "dispatch", *args], capture_output=True, text=True, timeout=5)
        return r.returncode == 0 and "ok" in r.stdout.lower()
    except (OSError, subprocess.TimeoutExpired):
        return False


def hypr_clients() -> list[dict]:
    """Mapped windows, most recently focused first."""
    cl = [c for c in (hypr_json("clients") or []) if c.get("mapped", True)]
    return sorted(cl, key=lambda c: c.get("focusHistoryID", 99))


def hypr_monitor() -> dict | None:
    mons = hypr_json("monitors") or []
    return next((m for m in mons if m.get("focused")), mons[0] if mons else None)


_scale_cache: list = []


def ui_scale(cfg: dict | None = None) -> float:
    """Tk scale factor. Omarchy sets xwayland force_zero_scaling, so on a 2x screen an XWayland window drawn at 1x
    is half size: scale it ourselves by the focused monitor's factor. Config 'ui_scale' overrides."""
    if cfg and cfg.get("ui_scale"):
        return float(cfg["ui_scale"])
    if not IS_HYPRLAND:
        return 1.0
    if not _scale_cache:
        opt = hypr_json("getoption", "xwayland:force_zero_scaling") or {}
        mon = hypr_monitor() or {}
        _scale_cache.append(float(mon.get("scale", 1.0)) if opt.get("int") else 1.0)
    return _scale_cache[0]


def screen_area(root) -> tuple[int, int, int, int]:
    """(x, y, w, h) where the bubbles may go, in the toolkit's coordinates. Hyprland: the focused monitor minus
    Waybar's reserved strip (XWayland coordinates: pixels with force_zero_scaling, else logical)."""
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    if not IS_HYPRLAND:
        return 0, 0, sw, sh
    mon = hypr_monitor()
    if not mon:
        return 0, 0, sw, sh
    k = ui_scale() if ui_scale() != 1.0 else 1.0                 # zero scaling: XWayland works in pixels
    lw, lh = mon["width"] / mon.get("scale", 1), mon["height"] / mon.get("scale", 1)
    x, y, w, h = mon.get("x", 0) * k, mon.get("y", 0) * k, lw * k, lh * k
    res = mon.get("reserved") or [0, 0, 0, 0]                    # left, top, right, bottom (Waybar on top)
    x, y = x + res[0] * k, y + res[1] * k
    w, h = w - (res[0] + res[2]) * k, h - (res[1] + res[3]) * k
    if x + w > sw + 1 or y + h > sh + 1:                         # coordinates did not line up: whole screen
        return 0, 0, sw, sh
    return int(x), int(y), int(w), int(h)


_FONT: list[str] = []


def ui_font() -> str:
    """A font with Hangul: Malgun Gothic on Windows, Noto Sans CJK KR (Omarchy ships it) / Nanum on Linux."""
    if IS_WIN:
        return "Malgun Gothic"
    if not _FONT:
        fams = set()
        if _have("fc-list"):
            try:
                out = subprocess.run(["fc-list", ":lang=ko", "family"], capture_output=True, text=True, timeout=10).stdout
                fams = {f.strip() for line in out.splitlines() for f in line.split(",")}
            except (OSError, subprocess.TimeoutExpired):
                pass
        pick = next((f for f in ("Noto Sans CJK KR", "Noto Sans KR", "NanumGothic", "NanumBarunGothic",
                                 "Source Han Sans KR", "UnDotum", "Baekmuk Gulim") if f in fams),
                    sorted(fams)[0] if fams else "TkDefaultFont")
        _FONT.append(pick)
    return _FONT[0]


def no_focus(win) -> None:
    """Bubbles must stay on top without taking the keyboard from the window the user is in. Hyprland gives focus to
    an XWayland override-redirect window when it is shown, unless its _NET_WM_WINDOW_TYPE is one that never wants
    focus: mark it a notification (measured: shown 3x over a terminal, focus moved 3/3 before, 0/3 after)."""
    if IS_WIN:
        return
    try:
        win.attributes("-type", "notification")
    except Exception:  # noqa: BLE001 - non-X11 Tk
        pass


def apply_tk_scale(root, cfg: dict | None = None) -> float:
    s = ui_scale(cfg)
    if s != 1.0:
        try:
            root.tk.call("tk", "scaling", float(root.tk.call("tk", "scaling")) * s)
        except Exception:
            pass
    return s


def pick_tray_backend() -> None:
    """Waybar (Omarchy) and most Wayland bars only show StatusNotifier items: make pystray use AppIndicator when the
    distro's PyGObject + libayatana-appindicator are there. Call before importing pystray."""
    if IS_WIN or os.environ.get("PYSTRAY_BACKEND") or not IS_WAYLAND:
        return
    try:
        import gi
        try:
            gi.require_version("AyatanaAppIndicator3", "0.1")
        except ValueError:
            gi.require_version("AppIndicator3", "0.1")
        os.environ["PYSTRAY_BACKEND"] = "appindicator"
    except Exception:
        pass


def hotkey_needs_compositor() -> bool:
    """Wayland: a global hotkey can only come from the compositor (pynput under XWayland sees keys only while one of
    our own windows has focus). The user binds `hermes_voice.py --toggle` (install_omarchy.sh does it for F8)."""
    return IS_WAYLAND
