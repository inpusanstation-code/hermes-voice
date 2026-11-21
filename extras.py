"""Everyday voice commands the app handles itself - instant, no Hermes / model round trip:

1. media     '영상 멈춰', '다음 영상', '10초 앞으로', '전체화면', '영상 소리 키워', '음소거'
2. reminders '10분 뒤에 알려줘', '7시에 깨워줘', '30분 있다가 라면 물 끄라고 해줘', '알람 뭐 있어', '알람 취소'
3. notes     '메모해 둬 내일 은행 가기', '메모 읽어줘', '두 번째 메모 지워', '메모 다 지워'

Reminders live in reminders.json (they survive a restart) and a watcher thread announces them even when no
conversation is going. Notes go to Hermes_Workspace/voice_notes.md (the user can open it; Hermes can read it);
deleted notes move to voice_notes_archive.md, so nothing is lost by a misheard '지워'.
"""
from __future__ import annotations

import ctypes
import json
import re
import threading
import time
import uuid
from pathlib import Path

import platform_compat as pc

if pc.IS_WIN:
    from ctypes import wintypes

APP_DIR = Path(__file__).resolve().parent
REMINDERS = APP_DIR / "reminders.json"
NOTES = pc.workspace() / "voice_notes.md"
NOTES_ARCHIVE = NOTES.with_name("voice_notes_archive.md")


def _norm(s: str) -> str:
    return re.sub(r"[^\w가-힣]", "", s or "").lower()


# ── Korean numbers: '10', '십', '삼십', '열다섯', '한', '스무' ────────────────────────────────────────────────
_NATIVE = {"한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "석": 3, "네": 4, "넷": 4, "다섯": 5, "여섯": 6,
           "일곱": 7, "여덟": 8, "아홉": 9, "열": 10, "스물": 20, "스무": 20, "서른": 30, "마흔": 40, "쉰": 50}
_SINO = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
NUM = r"(?:\d+(?:\.\d+)?|[한두세석네다섯여섯일곱여덟아홉열스물스무서른마흔쉰하나둘셋넷일이삼사오육칠팔구십]+)"


def ko_num(s: str) -> float | None:
    s = (s or "").replace(" ", "")
    if not s:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    total, rest = 0, s
    for word in sorted(_NATIVE, key=len, reverse=True):          # native tens first: '열다섯', '스물한'
        if rest.startswith(word) and _NATIVE[word] >= 10:
            total, rest = _NATIVE[word], rest[len(word):]
            break
    if rest in _NATIVE and _NATIVE[rest] < 10:
        return float(total + _NATIVE[rest])
    if rest == "":
        return float(total) if total else None
    m = re.fullmatch(r"([일이삼사오육칠팔구])?십([일이삼사오육칠팔구])?", rest)  # sino: 십, 이십, 삼십오
    if m and total == 0:
        return float((_SINO[m.group(1)] if m.group(1) else 1) * 10 + (_SINO[m.group(2)] if m.group(2) else 0))
    if rest in _SINO and total == 0:
        return float(_SINO[rest])
    return None


# ── 1. media ──────────────────────────────────────────────────────────────────────────────────────────
VK = {"playpause": 0xB3, "next": 0xB0, "prev": 0xB1, "mute": 0xAD, "volup": 0xAF, "voldown": 0xAE}
_MEDIA_NOUN = r"(?:영상|동영상|유튜브|노래|음악|곡|비디오)"
_M_NEXT = re.compile(rf"(다음\s?(?:{_MEDIA_NOUN}|거|꺼|편)|{_MEDIA_NOUN}\s?넘겨|스킵|다음으로\s?넘겨)")
_M_PREV = re.compile(rf"((?:이전|앞|전)\s?(?:{_MEDIA_NOUN}|거|꺼|편)\s?(?:틀어|재생|으로|로|가)|이전\s?{_MEDIA_NOUN})")
# resume needs 다시/계속/이어서: '유튜브 켜줘' / '위폴 최신 동영상 틀어줘' open things (quick commands / Hermes)
_M_PAUSE = re.compile(rf"({_MEDIA_NOUN}\s?(?:좀\s?)?(?:멈춰|정지|일시\s?정지|세워|스톱)|일시\s?정지|"
                      rf"^(?:{_MEDIA_NOUN}\s?)?(?:다시|계속|이어서)\s?(?:틀어|재생|봐|켜)\S*$)")
_M_SEEK = re.compile(rf"(?P<n>{NUM})\s?(?P<u>초|분)\s?(?:만|정도|쯤)?\s?(?P<d>앞으로|뒤로|건너뛰|넘겨|되돌려|전으로|뒤로\s?가)")
_M_FULL = re.compile(r"(전체\s?화면|풀\s?스크린|크게\s?봐|크게\s?틀어)")
_M_MUTE = re.compile(rf"({_MEDIA_NOUN}|컴퓨터|피씨|pc|시스템)\s?(?:소리\s?)?(?:음소거|소리\s?꺼|조용히)|^음소거|음소거\s?(?:해|풀어|해제)",
                     re.I)
_M_VOL = re.compile(rf"(?:{_MEDIA_NOUN}|컴퓨터|피씨|pc|시스템|스피커)\s?(?:의\s?)?(?:소리|볼륨|음량)\s?(?:을|를|좀)?\s?"
                    r"(?P<much>많이|조금|좀|확)?\s?(?P<dir>키워|올려|높여|크게|줄여|낮춰|내려|작게)", re.I)


def media_command(text: str) -> tuple[str, int] | None:
    """(action, amount) for a media remark, or None. Only short remarks: a long sentence is a real request."""
    t = (text or "").strip()
    if len(_norm(t)) > 30 or "메모" in t:
        return None
    m = _M_SEEK.search(t)
    if m:
        n = ko_num(m.group("n"))
        if n:
            secs = int(n * (60 if m.group("u") == "분" else 1))
            back = m.group("d") in ("뒤로", "되돌려", "전으로") or m.group("d").startswith("뒤로")
            return "seek", -secs if back else secs
    m = _M_VOL.search(t)
    if m:
        steps = 10 if m.group("much") in ("많이", "확") else 3 if m.group("much") == "조금" else 5   # 2% per key
        return ("volup" if m.group("dir") in ("키워", "올려", "높여", "크게") else "voldown"), steps
    if _M_MUTE.search(t):
        return "mute", 1
    if _M_FULL.search(t):
        return "fullscreen", 1
    if _M_NEXT.search(t):
        return "next", 1
    if _M_PREV.search(t):
        return "prev", 1
    if _M_PAUSE.search(t):
        return "playpause", 1
    return None


def _key(vk: int, times: int = 1) -> None:
    user32 = ctypes.windll.user32
    for _ in range(max(1, times)):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)
        time.sleep(0.03)


def _youtube_window() -> int | None:
    """The browser window whose title shows YouTube (seek / full screen are YouTube keyboard shortcuts)."""
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            if "youtube" in buf.value.lower():
                found.append(hwnd)
        return True
    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def _focus(hwnd: int) -> bool:
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    for attempt in range(3):
        user32.keybd_event(0x12, 0, 0, 0)                 # Alt tap: lets us take the foreground
        user32.keybd_event(0x12, 0, 2, 0)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
        if attempt:
            fg = user32.GetForegroundWindow()
            a, b = user32.GetWindowThreadProcessId(fg, None), kernel32.GetCurrentThreadId()
            user32.AttachThreadInput(b, a, True)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.AttachThreadInput(b, a, False)
        else:
            user32.SetForegroundWindow(hwnd)
        time.sleep(0.25)
        if user32.GetForegroundWindow() == hwnd:
            return True
    return False


def _run_media_linux(action: str, amount: int) -> str:
    """Linux: playerctl (MPRIS) for play/pause/next/prev/seek, wpctl/pactl for volume, xdotool for YouTube keys."""
    if action in ("playpause", "next", "prev", "mute"):
        if not pc.media_key(action):
            return "미디어를 조작하지 못했어요. playerctl이나 pactl이 설치돼 있는지 확인해 주세요."
        return {"playpause": "재생/일시정지 버튼을 눌렀어요.", "next": "다음 영상으로 넘겼어요.",
                "prev": "이전 영상으로 갔어요.", "mute": "음소거 버튼을 눌렀어요."}[action]
    if action in ("volup", "voldown"):
        if not pc.media_key(action, amount):
            return "컴퓨터 소리를 바꾸지 못했어요. wpctl이나 pactl이 있어야 해요."
        return f"컴퓨터 소리를 {'키웠' if action == 'volup' else '줄였'}어요."
    secs = abs(amount)
    when = f"{secs // 60}분" if secs >= 60 and secs % 60 == 0 else f"{secs}초"
    if action == "seek" and pc.seek(amount):
        return f"{when} {'앞으로' if amount > 0 else '뒤로'} 갔어요."
    if not pc.focus_youtube_window():
        return "유튜브 창을 찾지 못했어요. 유튜브가 열려 있는 창이 있어야 해요."
    if action == "fullscreen":
        pc.send_keys("f")
        return "전체화면을 켜거나 껐어요."
    tens, fives = divmod(secs, 10)
    if tens:
        pc.send_keys("l" if amount > 0 else "j", times=tens)
    if fives >= 5:
        pc.send_keys("Right" if amount > 0 else "Left")
    return f"{when} {'앞으로' if amount > 0 else '뒤로'} 갔어요."


def run_media(action: str, amount: int) -> str:
    """Do it; returns the short sentence to say."""
    if not pc.IS_WIN:
        return _run_media_linux(action, amount)
    if action in ("playpause", "next", "prev", "mute"):
        _key(VK[action])
        return {"playpause": "재생/일시정지 버튼을 눌렀어요.", "next": "다음 영상으로 넘겼어요.",
                "prev": "이전 영상으로 갔어요.", "mute": "음소거 버튼을 눌렀어요."}[action]
    if action in ("volup", "voldown"):
        _key(VK[action], amount)
        return f"컴퓨터 소리를 {'키웠' if action == 'volup' else '줄였'}어요."
    hwnd = _youtube_window()                              # seek / full screen: YouTube's own keys
    if not hwnd:
        return "유튜브 창을 찾지 못했어요. 유튜브가 열려 있는 창이 있어야 해요."
    if not _focus(hwnd):
        return "유튜브 창을 앞으로 가져오지 못했어요."
    if action == "fullscreen":
        _key(0x46)                                        # 'f'
        return "전체화면을 켜거나 껐어요."
    secs = abs(amount)
    tens, fives = divmod(secs, 10)
    _key(0x4C if amount > 0 else 0x4A, tens)              # 'l' / 'j' = 10 s
    if fives >= 5:
        _key(0x27 if amount > 0 else 0x25)                # arrow = 5 s
    when = f"{secs // 60}분" if secs >= 60 and secs % 60 == 0 else f"{secs}초"
    return f"{when} {'앞으로' if amount > 0 else '뒤로'} 갔어요."


# ── 2. reminders ──────────────────────────────────────────────────────────────────────────────────────
_REL = re.compile(rf"(?:(?P<h>{NUM})\s?시간)?\s?(?:(?P<m>{NUM})\s?분)?\s?(?:(?P<s>{NUM})\s?초)?\s?(?P<half>반)?\s?"
                  r"(?:만)?\s?(?:뒤에|후에|뒤|후|있다가|있다|지나면|지나서|타이머)")
_ABS = re.compile(rf"(?P<ampm>오전|오후|아침|저녁|밤|새벽|낮)?\s?(?P<h>{NUM})\s?시\s?(?:(?P<m>{NUM})\s?분|(?P<half>반))?\s?"
                  r"(?:에|쯤|정각)")
_ASK = re.compile(r"(알려|말해|깨워|불러|알람|알림|리마인드|타이머|일러|얘기해|챙겨)")
_LIST = re.compile(r"(알람|알림|타이머|리마인더|예약)\S*\s?(?:뭐|몇|목록|있어|있나|남았|얼마|알려)")
_CANCEL = re.compile(r"(알람|알림|타이머|리마인더|예약)\S*\s?(?:다\s?|전부\s?|모두\s?)?(?:취소|꺼|지워|없애|삭제|그만)")


def _clean_reminder_text(t: str) -> str:
    """What to say at the time: '라면 물 끄라고 해줘' -> '라면 물 끄세요'."""
    t = re.sub(r"\s?(?:좀\s?)?(?:알려|말해|깨워|불러|얘기해|일러|챙겨)\s?(?:줘|주세요|줄래|줘요|달라고)?[.?!\s]*$", "", t).strip()
    t = re.sub(r"\s?(?:해\s?줘|해\s?주세요|해\s?줄래)[.?!\s]*$", "", t).strip()
    t = re.sub(r"(?<=[가-힣])하라고$", "하세요", t)        # '물 끄라고' -> '물 끄세요', '약 먹으라고' -> '약 먹으세요'
    t = re.sub(r"(?<=[가-힣])으라고$", "으세요", t)
    t = re.sub(r"(?<=[가-힣])라고$", "세요", t)
    t = re.sub(r"(?<=[가-힣])다고$", "대요", t)            # '회의 있다고' -> '회의 있대요'
    t = re.sub(r"^(?:그리고|그러면|그럼|아|어|저기)\s+", "", t)
    return t.strip(" ,.")


def reminder_command(text: str, now: float | None = None) -> tuple | None:
    """('add', due_epoch, message, kind) | ('list',) | ('cancel', all?) | None."""
    t = (text or "").strip()
    now = now or time.time()
    if _CANCEL.search(t):
        return "cancel", bool(re.search(r"(다|전부|모두)", t))
    if _LIST.search(t):
        return ("list",)
    if not _ASK.search(t) and not re.search(r"있다가|지나면", t):
        return None
    m = _REL.search(t)
    if m and (m.group("h") or m.group("m") or m.group("s")):
        h, mi, s = (ko_num(m.group(k)) if m.group(k) else 0 for k in ("h", "m", "s"))
        if None in (h, mi, s):
            return None
        secs = h * 3600 + mi * 60 + s + (1800 if m.group("half") and h and not mi else 30 if m.group("half") else 0)
        if secs < 5 or secs > 7 * 86400:
            return None
        msg = _clean_reminder_text((t[:m.start()] + " " + t[m.end():]).strip())
        return "add", now + secs, msg, "timer"
    m = _ABS.search(t)
    if m:
        h, mi = ko_num(m.group("h")), (ko_num(m.group("m")) if m.group("m") else (30 if m.group("half") else 0))
        if h is None or mi is None or not (0 <= h <= 24) or not (0 <= mi < 60):
            return None
        h, mi = int(h), int(mi)
        ampm = m.group("ampm") or ""
        lt = time.localtime(now)
        cands = []
        if ampm in ("오후", "저녁", "밤") and h < 12:
            cands = [h + 12]
        elif ampm in ("오전", "아침", "새벽"):
            cands = [h % 12]
        elif ampm == "낮":
            cands = [h if h >= 11 else h + 12]
        elif re.search(r"깨워", t) and h <= 12:
            cands = [h % 12]                                               # '7시에 깨워줘' = 7 in the morning
        else:
            cands = [h % 24] if h > 12 else [h % 12, h % 12 + 12]          # '7시' = the next 7 o'clock
        best = None
        for hh in cands:
            due = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mi, 0, 0, 0, -1))
            if due <= now + 20:
                due += 86400
            best = due if best is None else min(best, due)
        msg = _clean_reminder_text((t[:m.start()] + " " + t[m.end():]).strip())
        kind = "alarm" if re.search(r"깨워|알람", t) else "reminder"
        return "add", best, msg, kind
    return None


def _when(due: float, now: float | None = None) -> str:
    now = now or time.time()
    lt, ln = time.localtime(due), time.localtime(now)
    day = "" if lt.tm_yday == ln.tm_yday else "내일 "
    h = lt.tm_hour
    ampm = "오전" if h < 12 else "오후"
    h12 = h % 12 or 12
    return f"{day}{ampm} {h12}시" + (f" {lt.tm_min}분" if lt.tm_min else "")


def _left(due: float, now: float | None = None) -> str:
    secs = max(0, int(due - (now or time.time())))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}시간" + (f" {m}분" if m else "")
    if m:
        return f"{m}분" + (f" {s}초" if s and m < 5 else "")
    return f"{s}초"


# ── 3. notes ──────────────────────────────────────────────────────────────────────────────────────────
_N_ADD_TAIL = re.compile(r"^(?P<body>.+?)\s*(?:이라고|라고)?\s*(?:메모\s?해\s?(?:둬|줘|놔|놓아\s?줘|주세요|둬요)?|"
                         r"메모\s?(?:좀\s?)?(?:남겨|적어)\s?(?:둬|줘)?|적어\s?(?:둬|줘|놔)|기록해\s?(?:둬|줘)|"
                         r"할\s?일(?:에|로)?\s?(?:추가|넣어)\s?(?:해\s?)?(?:둬|줘)?)[.?!\s]*$")
# '메모: 택배 반품' / '할 일 추가 보고서' - a colon or an explicit verb is required: '할 일 목록 정리해 줘' and
# '메모 정리해 줘' are requests for Hermes, not new notes
_N_ADD_HEAD = re.compile(r"^(?:메모|할\s?일)\s?(?:(?:해\s?(?:둬|줘)|추가(?:해\s?줘)?|남겨\s?줘)\s*[:：,]?|\s*[:：])\s*(?P<body>.+)$")
_N_ADD_VERB_FIRST = re.compile(r"^(?:메모\s?해\s?(?:둬|줘)|적어\s?(?:둬|줘)|할\s?일\s?추가해?\s?줘?)\s*[:：,]?\s*(?P<body>.{2,})$")
_N_READ = re.compile(r"(메모|할\s?일)\S*\s?(?:한\s?거|해\s?둔\s?거|목록|리스트|뭐|뭘|몇)?\s*(?:뭐\s?있|읽어|알려|말해|보여|확인)")
_N_DEL = re.compile(r"(?P<which>첫|두|세|네|다섯|여섯|일곱|여덟|아홉|열|[1-9])\s?(?:번째|번)?\s?(?:메모|할\s?일)\S*\s?"
                    r"(?P<what>지워|삭제|없애|완료|다\s?했|했어|끝났)")
_N_DEL_ALL = re.compile(r"(메모|할\s?일)\S*\s?(?:다|전부|모두)\s?(?:지워|삭제|없애)")
_ORD = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}


def note_command(text: str) -> tuple | None:
    """('add', body) | ('read',) | ('delete', n, done?) | ('delete_all',) | None. Never '메모장' (Notepad)."""
    t = (text or "").strip().rstrip(".!?")
    if "메모장" in t or "노트패드" in t:
        return None
    if _N_DEL_ALL.search(t):
        return ("delete_all",)
    m = _N_DEL.search(t)
    if m:
        w = m.group("which")
        n = int(w) if w.isdigit() else _ORD.get(w)
        return ("delete", n, bool(re.search(r"완료|했|끝났", m.group("what")))) if n else None
    if _N_READ.search(t) and not re.search(r"(메모\s?해|적어|추가)", t):
        return ("read",)
    for rx in (_N_ADD_VERB_FIRST, _N_ADD_TAIL, _N_ADD_HEAD):
        m = rx.match(t)
        if m:
            body = re.sub(r"^(?:어|아|음|그|저기|그러니까)\s+", "", m.group("body")).strip(" ,.:")
            if len(_norm(body)) >= 2 and not re.fullmatch(r"(좀|이거|그거|이것|그것)", body):
                return "add", body
    return None


def _note_lines() -> list[str]:
    try:
        return [l for l in NOTES.read_text(encoding="utf-8").splitlines() if l.startswith("- ")]
    except OSError:
        return []


def _note_text(line: str) -> str:
    return re.sub(r"^- (?:\[.\] )?(?:\d{4}-\d\d-\d\d \d\d:\d\d )?", "", line).strip()


def _write_notes(lines: list[str]) -> None:
    NOTES.parent.mkdir(parents=True, exist_ok=True)
    NOTES.write_text("# 음성 메모 (Hermes Voice)\n\n" + "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _archive(lines: list[str], why: str) -> None:
    with NOTES_ARCHIVE.open("a", encoding="utf-8") as f:
        for l in lines:
            f.write(f"{l}  ({why} {time.strftime('%Y-%m-%d %H:%M')})\n")


# ── 4. instant facts: time, date, weather (no Hermes: a model round trip was 6-14 s for these) ──────────
_DAYS = "월화수목금토일"
_T_TIME = re.compile(r"^(?:지금\s?)?(?:몇\s?시(?:\s?몇\s?분)?|시간)\s?(?:이야|야|니|냐|예요|에요|인지|이지|지|인가)?\s?"
                     r"(?:좀\s?)?(?:알려\s?줘|알려\s?줄래|말해\s?줘)?[?.!\s]*$")
_T_DATE = re.compile(r"^(?:오늘\s?)?(?:은\s?)?(?:며칠|몇\s?월\s?며칠|날짜|무슨\s?요일|몇\s?일|무슨\s?날)\s?(?:이야|야|니|냐|예요|에요|인지|이지|지)?\s?"
                     r"(?:좀\s?)?(?:알려\s?줘|말해\s?줘)?[?.!\s]*$")
_W_ASK = re.compile(r"(날씨|기온|몇\s?도|비\s?(?:와|오|올|온|내리)|눈\s?(?:와|오|올|온)|우산|추워|더워|쌀쌀)")
_W_NOT = re.compile(r"(이번\s?주|주말|다음\s?주|일주일|주간|월요일|화요일|수요일|목요일|금요일|토요일|일요일|"
                    r"켜|열어|꺼|닫아|앱|사이트|검색|뉴스|어제)")
CITIES = {   # name -> (lat, lon); districts the user asks about most come first in the regex below
    "수영구": (35.1455, 129.1131), "수영": (35.1455, 129.1131), "광안리": (35.1532, 129.1186), "해운대": (35.1631, 129.1636),
    "서면": (35.1578, 129.0600), "부산진": (35.1628, 129.0532), "동래": (35.2049, 129.0838), "남구": (35.1366, 129.0843),
    "기장": (35.2446, 129.2222), "사하": (35.1046, 128.9748), "금정": (35.2430, 129.0922), "연제": (35.1762, 129.0799),
    "사상": (35.1527, 128.9910), "영도": (35.0911, 129.0679), "부산": (35.1796, 129.0756),
    "서울": (37.5665, 126.9780), "강남": (37.4979, 127.0276), "인천": (37.4563, 126.7052), "대구": (35.8714, 128.6014),
    "광주": (35.1595, 126.8526), "대전": (36.3504, 127.3845), "울산": (35.5384, 129.3114), "세종": (36.4800, 127.2890),
    "제주": (33.4996, 126.5312), "서귀포": (33.2541, 126.5600), "수원": (37.2636, 127.0286), "창원": (35.2280, 128.6811),
    "김해": (35.2285, 128.8894), "양산": (35.3350, 129.0372), "포항": (36.0190, 129.3435), "경주": (35.8562, 129.2247),
    "전주": (35.8242, 127.1480), "청주": (36.6424, 127.4890), "천안": (36.8151, 127.1139), "춘천": (37.8813, 127.7298),
    "강릉": (37.7519, 128.8761), "여수": (34.7604, 127.6622), "순천": (34.9506, 127.4872), "목포": (34.8118, 126.3922),
    "원주": (37.3422, 127.9202), "통영": (34.8544, 128.4331), "거제": (34.8806, 128.6211), "진주": (35.1800, 128.1076),
    "안동": (36.5684, 128.7294), "속초": (38.2070, 128.5918),
}
_CITY_RX = re.compile("(" + "|".join(sorted(CITIES, key=len, reverse=True)) + ")")
_WMO = {0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림", 45: "안개", 48: "안개", 51: "약한 이슬비", 53: "이슬비",
        55: "강한 이슬비", 56: "어는 이슬비", 57: "어는 이슬비", 61: "약한 비", 63: "비", 65: "강한 비", 66: "어는 비", 67: "어는 비",
        71: "약한 눈", 73: "눈", 75: "많은 눈", 77: "싸락눈", 80: "약한 소나기", 81: "소나기", 82: "강한 소나기",
        85: "눈 소나기", 86: "강한 눈 소나기", 95: "뇌우", 96: "우박을 동반한 뇌우", 99: "우박을 동반한 뇌우"}


def info_command(text: str) -> tuple | None:
    """('time',) | ('date',) | ('weather', place, day 0/1/2) | None."""
    t = (text or "").strip()
    if len(_norm(t)) > 30:
        return None
    if _T_TIME.match(t):
        return ("time",)
    if _T_DATE.match(t):
        return ("date",)
    if _W_ASK.search(t) and not _W_NOT.search(t):
        m = _CITY_RX.search(t)
        day = 2 if re.search(r"모레", t) else 1 if re.search(r"내일", t) else 0
        return "weather", (m.group(1) if m else None), day
    return None


def _weather(place: str, day: int, timeout: float = 4.0) -> str | None:
    import urllib.request
    lat, lon = CITIES[place]
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
           "&current=temperature_2m,apparent_temperature,weather_code"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
           "&timezone=Asia%2FSeoul&forecast_days=3")
    d = None
    for _ in range(2):                                    # one retry: the service once timed out on the handshake
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hermes-voice"})
            d = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
            break
        except Exception:
            continue
    if not d:
        return None
    dl = d["daily"]
    hi, lo = round(dl["temperature_2m_max"][day]), round(dl["temperature_2m_min"][day])
    pop = dl.get("precipitation_probability_max", [None] * 3)[day]
    desc = _WMO.get(dl["weather_code"][day], "")
    rain = f" 비 올 확률은 {pop}퍼센트예요." if pop is not None else ""
    tip = " 우산 챙기세요." if pop is not None and pop >= 60 else ""
    if day == 0:
        cur = d["current"]
        now = _WMO.get(cur["weather_code"], "")
        josa = "은" if (ord(place[-1]) - 0xAC00) % 28 else "는"          # 부산은 / 수영구는
        return (f"{place}{josa} 지금 {now}, {round(cur['temperature_2m'])}도예요. 오늘은 최고 {hi}도, 최저 {lo}도이고"
                f"{rain}{tip}").replace("이고 비", "이고, 비")
    return f"{place} {'내일' if day == 1 else '모레'}은 {desc}, 최고 {hi}도, 최저 {lo}도예요.{rain}{tip}"


# ── the part that talks ───────────────────────────────────────────────────────────────────────────────
class Extras:
    """Hooks into the app: handle(text) -> True when it was one of these commands (already answered)."""

    def __init__(self, app, log) -> None:
        self.app, self.log = app, log
        self.lock = threading.Lock()
        self.items: list[dict] = self._load()
        threading.Thread(target=self._watch, daemon=True, name="reminders").start()

    # reminders storage
    def _load(self) -> list[dict]:
        try:
            items = json.loads(REMINDERS.read_text(encoding="utf-8"))
            return [i for i in items if isinstance(i, dict) and "due" in i]
        except (OSError, ValueError):
            return []

    def _save(self) -> None:
        try:
            REMINDERS.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            self.log.exception("reminders save failed")

    # nightly self-improvement (self_improve.py) ─────────────────────────────────────────────────────
    def _learning_due(self) -> bool:
        import self_improve
        app = self.app
        quiet = app.state == "idle" and time.time() - max(app.last_play_end, getattr(app, "last_heard_at", 0)) > 900
        return quiet and self_improve.due()

    def start_learning(self, manual: bool = False) -> bool:
        """Run self_improve.py --run in the background (low priority); reload what it changed when it ends."""
        if getattr(self, "learning", None) and self.learning.poll() is None:
            return False
        self.learning = pc.spawn_low_priority([str(pc.venv_python()), str(APP_DIR / "self_improve.py"), "--run"],
                                              cwd=str(APP_DIR))
        self.log.info("self-improve started (%s, pid %d)", "asked" if manual else "nightly", self.learning.pid)

        def wait() -> None:
            rc = self.learning.wait()
            import self_improve
            self.log.info("self-improve finished (rc %s): %s", rc, self_improve.report())
            try:
                self.app.reload_learning()
            except Exception:
                self.log.exception("reload after self-improve failed")
            if manual:
                self.app.announce("학습이 끝났어요. " + self_improve.report())
        threading.Thread(target=wait, daemon=True, name="self-improve").start()
        return True

    def _learning(self, text: str) -> bool:
        t = text.replace(" ", "")
        import self_improve
        if re.search(r"(학습|배운|배웠|고친|고쳤|개선).*(되돌려|취소|원래대로|롤백)|(되돌려|롤백).*(학습|고친)", t):
            msg = self_improve.rollback()
            self.app.reload_learning()
            self.app.say(msg)
            return True
        if re.search(r"(어젯밤|밤에|자동으로|스스로|혼자)?.*(뭐|뭘|무엇을?)\s?(고쳤|배웠|학습했|개선했|바꿨)|학습(한|된)\s?(거|내용|결과)", t):
            self.app.say(self_improve.report())
            return True
        if re.search(r"(9b|9비|구비|지휘자|로컬\s?모델|학습\s?자료|고칠\s?점).*(얼마나|몇\s?개|모였|쌓였|학습할\s?때|학습해야)", t, re.I):
            r = self_improve.train_readiness(pc, update=False)
            if r["ready"]:
                self.app.say(self_improve.readiness_text(r))
            else:
                self.app.say(f"로컬 9B 고칠 점은 지금 {r['cases']}개 모였어요. {r['need']}개가 모이고 최근 일주일 답의 "
                             f"{round(r['min_rate'] * 100)}퍼센트 넘게 문제가 있으면 학습할 때라고 알려 드릴게요. "
                             f"지금은 {round(r['rate'] * 100)}퍼센트예요.")
            return True
        if re.search(r"(지금|당장|오늘\s?거|지금까지\s?거)\s?(학습|자가\s?개선|개선\s?작업)\s?(해|시작|돌려)", t):
            if self.start_learning(manual=True):
                self.app.say("지금까지 대화로 학습을 시작할게요. 몇 분 걸리고, 끝나면 알려 드릴게요.")
            else:
                self.app.say("이미 학습하고 있어요.")
            return True
        return False

    def _watch(self) -> None:
        next_check = 0.0
        while True:
            time.sleep(1)
            now = time.time()
            if now >= next_check:
                next_check = now + 60
                try:
                    if self._learning_due():
                        self.start_learning()
                except Exception:
                    self.log.exception("self-improve scheduling failed")
            with self.lock:
                due = [i for i in self.items if i["due"] <= now]
                if due:
                    self.items = [i for i in self.items if i["due"] > now]
                    self._save()
            for item in due:
                late = now - item["due"]
                if late > 600:                                  # the app was off: say it was missed
                    self._announce(item, missed=True)
                else:
                    self._announce(item)

    def _announce(self, item: dict, missed: bool = False) -> None:
        msg = item.get("text") or ""
        if missed:
            line = f"놓친 알림이 있어요. {_when(item['due'])} 알림" + (f", {msg}" if msg else "") + "."
        elif item.get("kind") == "timer":
            line = (f"{item.get('label', '')} 됐어요. " if item.get("label") else "시간 됐어요. ") + (f"{msg}." if msg else "")
        elif item.get("kind") == "alarm":
            line = f"{_when(item['due'])}이에요. 일어날 시간이에요." + (f" {msg}." if msg else "")
        else:
            line = f"{_when(item['due'])} 알림이에요." + (f" {msg}." if msg else "")
        self.log.info("reminder fired (%s): %s", item.get("kind"), line)
        repeat = 3 if item.get("kind") == "alarm" and not missed else 1
        for k in range(repeat):
            try:
                self.app.announce(line)
            except Exception:
                self.log.exception("reminder announce failed")
            if k < repeat - 1:
                time.sleep(6)

    def handle(self, text: str) -> bool:
        for fn in (self._learning, self._info, self._media, self._reminder, self._note):
            try:
                if fn(text):
                    return True
            except Exception:
                self.log.exception("extras %s failed for %r", fn.__name__, text)
        return False

    def _info(self, text: str) -> bool:
        cmd = info_command(text)
        if not cmd:
            return False
        lt = time.localtime()
        if cmd[0] == "time":
            h = lt.tm_hour
            self.app.say(f"지금은 {'오전' if h < 12 else '오후'} {h % 12 or 12}시" + (f" {lt.tm_min}분" if lt.tm_min else "")
                         + "이에요.")
        elif cmd[0] == "date":
            self.app.say(f"오늘은 {lt.tm_mon}월 {lt.tm_mday}일 {_DAYS[lt.tm_wday]}요일이에요.")
        else:
            place = cmd[1] or self.app_config("home_city", "수영구")
            if place not in CITIES:
                return False
            t = time.time()
            line = _weather(place, cmd[2])
            self.log.info("weather %s day %d (%.1fs): %s", place, cmd[2], time.time() - t, line)
            if not line:
                return False                                 # the service is down: let Hermes search it
            self.app.say(line)
        self.log.info("instant %s: %s", cmd[0], text)
        return True

    def app_config(self, key: str, default):
        try:
            import hermes_voice
            return hermes_voice.CONFIG.get(key, default)
        except Exception:
            return default

    def _media(self, text: str) -> bool:
        cmd = media_command(text)
        if not cmd:
            return False
        reply = run_media(*cmd)
        self.log.info("media %s %s: %s", cmd[0], cmd[1], text)
        self.app.say(reply)
        return True

    def _reminder(self, text: str) -> bool:
        cmd = reminder_command(text)
        if not cmd:
            return False
        if cmd[0] == "list":
            with self.lock:
                items = sorted(self.items, key=lambda i: i["due"])
            if not items:
                self.app.say("맞춰 둔 알림이 없어요.")
            else:
                parts = [f"{_when(i['due'])}" + (f" {i['text']}" if i.get("text") else "") + f", {_left(i['due'])} 남음"
                         for i in items[:5]]
                self.app.say(f"알림이 {len(items)}개 있어요. " + ". ".join(parts) + ".")
            return True
        if cmd[0] == "cancel":
            with self.lock:
                if not self.items:
                    self.app.say("취소할 알림이 없어요.")
                    return True
                if cmd[1]:
                    n, self.items = len(self.items), []
                    self._save()
                    self.app.say(f"알림 {n}개를 모두 취소했어요.")
                    return True
                nxt = min(self.items, key=lambda i: i["due"])
                self.items.remove(nxt)
                self._save()
            self.app.say(f"{_when(nxt['due'])} 알림" + (f", {nxt['text']}" if nxt.get("text") else "") + "을 취소했어요.")
            return True
        _, due, msg, kind = cmd
        secs = due - time.time()
        label = ""
        if kind == "timer":
            m, s = divmod(int(round(secs)), 60)
            h, m = divmod(m, 60)
            label = (f"{h}시간 " if h else "") + (f"{m}분 " if m else "") + (f"{s}초" if s else "")
            label = label.strip()
        item = {"id": uuid.uuid4().hex[:8], "due": due, "text": msg, "kind": kind, "label": label,
                "said": text, "set_at": time.time()}
        with self.lock:
            self.items.append(item)
            self._save()
        self.log.info("reminder set (%s) for %s: %r <- %r", kind, time.strftime("%m-%d %H:%M:%S", time.localtime(due)),
                      msg, text)
        if kind == "timer":
            self.app.say(f"{label} 뒤에 알려 드릴게요." + (f" {msg}." if msg else ""))
        else:
            self.app.say(f"{_when(due)}에 {'깨워' if kind == 'alarm' else '알려'} 드릴게요." + (f" {msg}." if msg else ""))
        return True

    def _note(self, text: str) -> bool:
        cmd = note_command(text)
        if not cmd:
            return False
        lines = _note_lines()
        if cmd[0] == "add":
            lines.append(f"- [ ] {time.strftime('%Y-%m-%d %H:%M')} {cmd[1]}")
            _write_notes(lines)
            self.log.info("note added: %s", cmd[1])
            self.app.say(f"메모했어요. {cmd[1]}.")
            return True
        open_lines = [l for l in lines if not l.startswith("- [x]")]
        if cmd[0] == "read":
            if not open_lines:
                self.app.say("적어 둔 메모가 없어요.")
                return True
            items = [_note_text(l) for l in open_lines]
            head = f"메모가 {len(items)}개 있어요. "
            listed = ". ".join(f"{k}번, {t}" for k, t in enumerate(items[:7], 1))
            self.app.say(head + listed + "." + (" 더 있어요." if len(items) > 7 else ""))
            return True
        if cmd[0] == "delete_all":
            if not open_lines:
                self.app.say("지울 메모가 없어요.")
                return True
            _archive(open_lines, "모두 지움")
            _write_notes([l for l in lines if l.startswith("- [x]")])
            self.log.info("notes cleared: %d moved to the archive", len(open_lines))
            self.app.say(f"메모 {len(open_lines)}개를 지웠어요. 보관 파일에 남겨 뒀으니 필요하면 되찾을 수 있어요.")
            return True
        _, n, done = cmd
        if not (1 <= n <= len(open_lines)):
            self.app.say(f"{n}번째 메모가 없어요. 지금 메모는 {len(open_lines)}개예요.")
            return True
        target = open_lines[n - 1]
        _archive([target], "완료" if done else "지움")
        lines.remove(target)
        _write_notes(lines)
        self.log.info("note %d %s: %s", n, "done" if done else "deleted", target)
        self.app.say(f"{n}번 메모, {_note_text(target)}, {'완료로 정리했어요' if done else '지웠어요'}.")
        return True
