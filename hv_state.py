"""Assistant states, UI labels/colors and background jobs (Job, JobEvent).
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
"""
from __future__ import annotations

from hv_config import *  # noqa: F401,F403

# ── states & UI messages ─────────────────────────────────────────────────────────────────────
IDLE, LISTENING, THINKING, SPEAKING = "idle", "listening", "thinking", "speaking"
STATE_LABEL = {IDLE: "💤 대기 중 — \"Hey Hermes\" 또는 F8", LISTENING: "🎤 듣는 중…",
               THINKING: "💭 생각 중…", SPEAKING: "🔊 말하는 중… (F8: 끊기)"}
STATE_COLOR = {IDLE: (110, 110, 120), LISTENING: (40, 170, 90), THINKING: (230, 160, 30),
               SPEAKING: (60, 120, 230)}


class Cancelled(Exception):
    pass


class Detached(Exception):
    """The foreground turn handed its Hermes request to the background (it keeps streaming)."""


TOOL_STATUS = [(r"web_search|web_extract|search", "🔍 웹 검색 중"), (r"^browser", "🌐 웹 페이지 보는 중"),
               (r"korea_map|maps?\b", "🗺 지도 찾는 중"), (r"terminal|pc_helper|powershell", "💻 명령 실행 중"),
               (r"escalate", "🧑‍💻 상위 모델에게 맡기는 중"), (r"read_file|search_files", "📄 파일 보는 중"),
               (r"write_file|patch", "✏️ 파일 고치는 중")]


class Job:
    """One Hermes request, streamed by its own thread. In the foreground run_turn speaks it as it comes; in the
    background it keeps collecting while the user talks about something else, and is announced when done.
    Its fields drive the top '작업' panel, so the user can see whether anything is really happening."""

    def __init__(self, request: str, session_id: str) -> None:
        self.id = uuid.uuid4().hex[:6]
        self.request, self.session_id = request, session_id
        self.label = request                             # what the user asked (a re-ask keeps the original)
        self.t0 = self.last = time.time()
        self.q: queue.Queue = queue.Queue()               # events for the foreground consumer
        self.text = ""                                   # everything Hermes wrote so far
        self.tool_calls = 0
        self.status = "🤔 생각 중"
        self.background = False
        self.cancelled = False
        self.finished = False
        self.announced = False
        self.error: BaseException | None = None
        self.resp = None
        self.nudged = False                              # re-asked once after a promise-only answer

    def touch(self, status: str | None = None) -> None:
        self.last = time.time()
        if status:
            self.status = status

    def tool_status(self, event: dict) -> str:
        probe = f"{event.get('tool', '')} {event.get('label', '')}"
        return next((s for p, s in TOOL_STATUS if re.search(p, probe, re.I)), f"🔧 도구 사용 중 ({event.get('tool', '')})")


def short_request(text: str) -> str:
    """A request as it is repeated back: '최근 미국 에너지 섹터 주식 뉴스…' (first ~28 chars, no trailing period)."""
    t = re.sub(r"\s+", " ", (text or "").strip()).rstrip(".?!")
    return t if len(t) <= 28 else t[:28].rstrip() + "…"


class JobEvent:
    def __init__(self, kind: str, job: Job, payload: dict | None = None) -> None:
        self.kind, self.job, self.payload = kind, job, payload or {}
