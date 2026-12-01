"""Local model servers (Bonsai 27B, conductor 9B) only while they are needed.

The voice app starts the server when a request goes to it and the server is off, and stops it after
`local_idle_min` minutes without use. Bonsai held 11.3 of 12 GB VRAM and ~9 GB RAM while idle (2026-12-02).
"Use" is any request to it: the server's own log changes on every request, so opencode and Hermes/Discord use
count too, not only the voice app's. Same safety checks as opencode's bonsai-autostart plugin: never while a
game or Factory IO runs (the game watchers stop the servers again), never without enough free VRAM.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from hv_config import *  # noqa: F401,F403

NO_WINDOW = 0x08000000

# provider -> how to tell it is up, start it, stop it, and see that it is being used
LOCAL_SERVERS = {
    "bonsai": {
        "spoken": "로컬 본사이",
        "health": "http://127.0.0.1:8090/health",
        "start": ["wscript.exe", "//B", "//Nologo",
                  r"C:\Users\incho\Documents\Local LLM Project\bonsai-2.5\Bonsai_Server_Hidden.vbs"],
        # only the llama-server in Bonsai's own bin\ ('Bonsai_Server.bat stop' kills EVERY llama-server, the 9B too)
        "stop": ["powershell.exe", "-NoProfile", "-Command",
                 "Get-Process llama-server -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq "
                 "'C:\\Users\\incho\\Documents\\Local LLM Project\\bonsai-2.5\\bin\\llama-server.exe' } | "
                 "Stop-Process -Force"],
        "log": r"C:\Users\incho\Documents\Local LLM Project\bonsai-2.5\server.log",
        "need_vram_mib": 9500,
    },
    "conductor-9b": {
        "spoken": "로컬 지휘자 9B",
        "health": "http://127.0.0.1:8082/health",
        "start": ["wscript.exe", "//B", "//Nologo",
                  r"C:\Users\incho\Documents\claude code\new-model\conductor_train\start_conductor.vbs"],
        "stop": [r"C:\Users\incho\Documents\claude code\new-model\.venv\Scripts\python.exe",
                 r"C:\Users\incho\Documents\claude code\new-model\conductor_train\serve_conductor.py", "--stop"],
        "log": r"C:\Users\incho\Documents\claude code\new-model\models\lora\conductor_server.log",
        "need_vram_mib": 8000,
    },
}

_lock = threading.Lock()
_last_use: dict[str, float] = {}          # provider -> when the voice app last sent it a request
_busy: set[str] = set()                   # a voice turn is running on it right now


def managed(provider: str) -> bool:
    return CONFIG.get("local_autostart", True) and provider in LOCAL_SERVERS


def healthy(provider: str) -> bool:
    try:
        with urllib.request.urlopen(LOCAL_SERVERS[provider]["health"], timeout=2) as r:
            return json.loads(r.read() or b"{}").get("status") == "ok"
    except Exception:
        return False


def _free_vram_mib() -> int | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout
        return int(out.strip().splitlines()[0])
    except Exception:
        return None


def _factory_io() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Factory IO.exe", "/NH"], capture_output=True,
                             text=True, timeout=10, creationflags=NO_WINDOW, errors="replace").stdout
        return "factory io" in out.lower()
    except Exception:
        return False


def _last_activity(provider: str) -> float:
    s = LOCAL_SERVERS[provider]
    t = _last_use.get(provider, 0.0)
    try:
        t = max(t, Path(s["log"]).stat().st_mtime)
    except OSError:
        pass
    return t


def mark_use(provider: str, busy: bool | None = None) -> None:
    with _lock:
        _last_use[provider] = time.time()
        if busy is True:
            _busy.add(provider)
        elif busy is False:
            _busy.discard(provider)


def stop(provider: str, why: str) -> bool:
    s = LOCAL_SERVERS[provider]
    try:
        subprocess.run(s["stop"], capture_output=True, timeout=60, creationflags=NO_WINDOW)
    except Exception as e:
        log.warning("local model %s: stop failed (%s)", provider, e)
        return False
    for _ in range(20):
        if not healthy(provider):
            log.info("local model %s stopped (%s)", provider, why)
            return True
        time.sleep(1)
    log.warning("local model %s still answering after stop (%s)", provider, why)
    return False


def blocker(provider: str, game: str | None) -> str | None:
    """Why the server can't start now (Korean, spoken), or None."""
    if game:
        return f"지금 {game} 게임이 실행 중이라 GPU를 비워 둬야 해요"
    if _factory_io():
        return "지금 팩토리 아이오가 실행 중이라 GPU를 비워 둬야 해요"
    need = LOCAL_SERVERS[provider]["need_vram_mib"]
    free = _free_vram_mib()
    if free is not None and free < need:
        # the other local model may be holding the GPU: free it if nobody has used it for a while
        for other in LOCAL_SERVERS:
            if other != provider and other not in _busy and healthy(other) and \
                    time.time() - _last_activity(other) > 120:
                stop(other, f"making room for {provider}")
                free = _free_vram_mib()
                break
        if free is not None and free < need:
            return f"GPU 메모리가 {free // 1024}기가 정도만 남아 있어서 켤 수 없어요"
    return None


def ensure_up(provider: str, game: str | None = None, timeout: float = 120) -> str | None:
    """Start the server if it is off. Returns None when it is up, else the reason (Korean) it is not."""
    if healthy(provider):
        return None
    why = blocker(provider, game)
    if why:
        log.warning("local model %s not started: %s", provider, why)
        return why
    s = LOCAL_SERVERS[provider]
    log.info("local model %s is off - starting it", provider)
    try:
        subprocess.Popen(s["start"], creationflags=NO_WINDOW, close_fds=True)
    except OSError as e:
        log.warning("local model %s: start failed (%s)", provider, e)
        return "서버를 켜지 못했어요"
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(1)
        if healthy(provider):
            log.info("local model %s ready after %.0fs", provider, time.time() - t0)
            mark_use(provider)
            return None
    log.warning("local model %s not ready after %.0fs", provider, timeout)
    return "서버가 제시간에 켜지지 않았어요"


def idle_watch(stop_event: threading.Event) -> None:
    """Every minute: a managed server nobody has used for local_idle_min minutes is stopped."""
    while not stop_event.wait(60):
        idle = float(CONFIG.get("local_idle_min", 20)) * 60
        if not CONFIG.get("local_autostart", True) or idle <= 0:
            continue
        for provider in LOCAL_SERVERS:
            with _lock:
                busy = provider in _busy
            if busy or not healthy(provider):
                continue
            quiet = time.time() - _last_activity(provider)
            if quiet > idle:
                stop(provider, f"unused for {quiet / 60:.0f} min")
