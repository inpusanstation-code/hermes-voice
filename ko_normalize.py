"""Korean text normalization for TTS: digits, units, times, dates and English words -> Hangul readings.

Supertonic reads raw digits and Latin letters poorly ("18기가", "CPU"), so every sentence is rewritten
into what a Korean speaker would say before synthesis.  Display text is left untouched.
"""
from __future__ import annotations

import re

# ── numbers ──────────────────────────────────────────────────────────────────────────────────
_SINO = "영일이삼사오육칠팔구"
_DIGIT_NAME = "공일이삼사오육칠팔구"          # digit-by-digit (phone numbers, ids)
_SMALL_UNITS = [(1000, "천"), (100, "백"), (10, "십")]
_BIG_UNITS = [(10 ** 16, "경"), (10 ** 12, "조"), (10 ** 8, "억"), (10 ** 4, "만")]
_NATIVE_ONES = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
_NATIVE_TENS = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]


def _sino_under_10000(n: int) -> str:
    out = []
    for value, name in _SMALL_UNITS:
        q, n = divmod(n, value)
        if q:
            out.append(("" if q == 1 else _SINO[q]) + name)
    if n:
        out.append(_SINO[n])
    return "".join(out)


def sino(n: int) -> str:
    """Sino-Korean reading: 18 -> 십팔, 10000 -> 만, 123456 -> 십이만삼천사백오십육."""
    if n == 0:
        return "영"
    if n < 0:
        return "마이너스 " + sino(-n)
    out = []
    for value, name in _BIG_UNITS:
        q, n = divmod(n, value)
        if q:
            out.append(("" if (q == 1 and name == "만" and not out) else _sino_under_10000(q)) + name)
    if n:
        out.append(_sino_under_10000(n))
    return " ".join(out)


def native(n: int) -> str:
    """Native attributive reading for counters (1..99): 1 -> 한, 20 -> 스무, 23 -> 스물세."""
    if not 0 < n < 100:
        return sino(n)
    tens, ones = divmod(n, 10)
    if tens == 2 and ones == 0:
        return "스무"
    return _NATIVE_TENS[tens] + _NATIVE_ONES[ones]


def decimal(text: str) -> str:
    """'3.14' -> 삼 점 일사 (digits after the point are read one by one)."""
    whole, _, frac = text.partition(".")
    return sino(int(whole.replace(",", "") or 0)) + " 점 " + "".join(_SINO[int(d)] for d in frac)


def digits(text: str) -> str:
    return " ".join(_DIGIT_NAME[int(d)] for d in text if d.isdigit())


# counters that take native numbers (한 개, 두 명, 세 시간 …)
_NATIVE_COUNTERS = ("개", "명", "마리", "살", "시간", "시", "잔", "권", "대", "가지", "번째", "번", "군데",
                    "곳", "벌", "켤레", "송이", "그루", "장", "줄", "통", "달", "척", "채", "알", "판", "쪽")
# words that only START like a native counter take Sino numbers: 97달러 = 구십칠 달러 (not 아흔일곱, 20:23),
# 3개월 = 삼 개월, 2대비, 5장기 …
_NOT_NATIVE = ("달러", "개월", "시즌", "시리즈", "대비", "대로", "장기", "장중", "시장", "번지", "명령", "통화", "판매", "쪽지")
_MONTH = {6: "유월", 10: "시월"}

# units written after a number (longest first); value = reading
_UNITS = {
    "%": "퍼센트", "℃": "도", "°C": "도", "°": "도", "TB": "테라바이트", "GB": "기가바이트",
    "MB": "메가바이트", "KB": "킬로바이트", "kB": "킬로바이트", "GHz": "기가헤르츠", "MHz": "메가헤르츠",
    "kHz": "킬로헤르츠", "Hz": "헤르츠", "km": "킬로미터", "cm": "센티미터", "mm": "밀리미터",
    "kg": "킬로그램", "mg": "밀리그램", "ms": "밀리초", "fps": "프레임", "W": "와트", "kW": "킬로와트",
    "V": "볼트", "x": "배", "K": "천", "k": "천", "m": "미터", "g": "그램", "L": "리터",
    "ml": "밀리리터", "mL": "밀리리터", "s": "초", "h": "시간",
}
_CURRENCY_PREFIX = {"$": "달러", "₩": "원", "€": "유로", "¥": "엔", "£": "파운드"}


# ── English ──────────────────────────────────────────────────────────────────────────────────
_LETTERS = {"A": "에이", "B": "비", "C": "씨", "D": "디", "E": "이", "F": "에프", "G": "지", "H": "에이치",
            "I": "아이", "J": "제이", "K": "케이", "L": "엘", "M": "엠", "N": "엔", "O": "오", "P": "피",
            "Q": "큐", "R": "알", "S": "에스", "T": "티", "U": "유", "V": "브이", "W": "더블유", "X": "엑스",
            "Y": "와이", "Z": "지"}
_WORDS = {  # lower-case english -> Korean reading (common in this setup)
    "chrome": "크롬", "windows": "윈도우", "window": "윈도우", "discord": "디스코드", "youtube": "유튜브",
    "hermes": "헤르메스", "python": "파이썬", "google": "구글", "firefox": "파이어폭스", "edge": "엣지",
    "steam": "스팀", "opencode": "오픈코드", "strata": "스트라타", "qwen": "큐웬", "github": "깃허브",
    "notion": "노션", "ollama": "올라마", "whale": "웨일", "naver": "네이버", "kakao": "카카오",
    "notebooklm": "노트북 엘엠", "gemini": "제미나이", "claude": "클로드", "openai": "오픈에이아이",
    "chatgpt": "챗지피티", "gpt": "지피티", "nvidia": "엔비디아", "intel": "인텔", "amd": "에이엠디",
    "ryzen": "라이젠", "rtx": "알티엑스", "excel": "엑셀", "word": "워드", "powershell": "파워셸",
    "terminal": "터미널", "file": "파일", "folder": "폴더", "ok": "오케이", "okay": "오케이",
    "wifi": "와이파이", "wi-fi": "와이파이", "bluetooth": "블루투스", "usb": "유에스비", "app": "앱",
    "web": "웹", "email": "이메일", "e-mail": "이메일", "hex": "헥스", "tailscale": "테일스케일",
    "linux": "리눅스", "mac": "맥", "iphone": "아이폰", "android": "안드로이드", "galaxy": "갤럭시",
    "samsung": "삼성", "apple": "애플", "microsoft": "마이크로소프트", "spotify": "스포티파이",
    "netflix": "넷플릭스", "zoom": "줌", "slack": "슬랙", "telegram": "텔레그램", "server": "서버",
    "update": "업데이트", "download": "다운로드", "upload": "업로드", "login": "로그인", "error": "에러",
    "test": "테스트", "api": "에이피아이", "ai": "에이아이", "llm": "엘엘엠", "tts": "티티에스",
    "stt": "에스티티", "vram": "브이램", "ram": "램", "ssd": "에스에스디", "hdd": "에이치디디",
    "cpu": "씨피유", "gpu": "지피유", "os": "오에스", "pc": "피씨", "tv": "티비", "lg": "엘지",
    "anthropic": "앤트로픽", "fable": "페이블", "mythos": "미토스", "haiku": "하이쿠", "sonnet": "소네트",
    "opus": "오퍼스", "bonsai": "본사이", "copilot": "코파일럿", "deepmind": "딥마인드", "meta": "메타",
}
# Korean spellings a model gets wrong (2026-12-02 00:46: '앤트롭릭', '인투픽' for Anthropic)
_KO_NAME_FIXES = [
    (re.compile(r"(앤트롭릭|엔트롭릭|엔트롭닉|인투픽|인트로픽|안트로픽|앤쓰로픽|엔쓰로픽|엔트로픽)"), "앤트로픽"),
]


def _spell(word: str) -> str:
    return "".join(_LETTERS.get(c.upper(), c) for c in word if c.isalnum())


def _english(m: re.Match) -> str:
    word = m.group(0)
    low = word.lower()
    if low in _WORDS:
        return _WORDS[low]
    if word.isupper() and len(word) <= 6:          # acronym: spell letters (CPU -> 씨피유)
        return _spell(word)
    return word                                     # unknown word: leave for the engine


# ── rules ────────────────────────────────────────────────────────────────────────────────────
_NUM = r"\d{1,3}(?:,\d{3})+|\d+"


def _num_value(text: str) -> int:
    return int(text.replace(",", ""))


def _time(m: re.Match) -> str:
    h, mi = int(m.group(2)), int(m.group(3))
    prefix = m.group(1) or ""
    if not prefix and 0 <= h <= 24:
        prefix = "오전 " if h < 12 else "오후 "
    hour12 = h % 12 or 12
    return f"{prefix}{native(hour12)} 시" + (f" {sino(mi)} 분" if mi else "")


def _counted(m: re.Match) -> str:
    raw, space, counter = m.group(1), m.group(2), m.group(3)
    if "." in raw:
        return decimal(raw) + " " + counter                         # 4.2점 -> 사 점 이 점
    n = _num_value(raw)
    if counter.startswith("월") and 1 <= n <= 12:                 # 6월 -> 유월, 10월에 -> 시월에
        return _MONTH.get(n, sino(n) + "월") + counter[1:]
    if n == 1 and counter.startswith("번째"):
        return "첫 " + counter
    if counter.startswith(_NATIVE_COUNTERS) and 0 < n < 100 and not counter.startswith(_NOT_NATIVE):
        return native(n) + " " + counter
    return sino(n) + " " + counter


def _unit(m: re.Match) -> str:
    raw, unit = m.group(1), m.group(3)
    value = decimal(raw) if "." in raw else sino(_num_value(raw))
    return f"{value} {_UNITS[unit]}"


def _currency(m: re.Match) -> str:
    raw = m.group(2)
    value = decimal(raw) if "." in raw else sino(_num_value(raw))
    return f"{value} {_CURRENCY_PREFIX[m.group(1)]}"


def _bare(m: re.Match) -> str:
    raw = m.group(0)
    if "." in raw:
        return decimal(raw)
    plain = raw.replace(",", "")
    if len(plain) >= 5 and plain.startswith("0"):      # 010…, ids: digit by digit
        return digits(plain)
    return sino(int(plain))


def _model_code(m: re.Match) -> str:
    """5600X -> 오천육백 엑스; real units (12GB) are left for the unit rule."""
    if m.group(2) in _UNITS:
        return m.group(0)
    return f"{sino(int(m.group(1)))} {_spell(m.group(2))}"


_UNIT_RE = "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
# Hangul counts as \w in Python, so word boundaries use digit lookarounds instead of \b.
_RULES = [
    # ratings and list formatting, before any number rule: ★4.5 / 4.5/5 / (리뷰 123) / 평점: 4.5
    (re.compile(r"[★⭐☆✨]\s*(\d(?:\.\d+)?)"), lambda m: f"별점 {m.group(1)}"),
    (re.compile(r"(?<![\d.])(\d(?:\.\d+)?)\s*/\s*(5|10)(?:\.0)?(?![\d.])"),
     lambda m: f"{m.group(2)}점 만점에 {m.group(1)}"),
    (re.compile(r"[\U0001F300-\U0001FAFF☀-➿️]"), lambda m: " "),   # other emoji
    (re.compile(r"\s*[(\[]\s*"), lambda m: ", "),
    (re.compile(r"\s*[)\]]\s*"), lambda m: ", "),
    (re.compile(r"(?<!\d)\s*:\s*|\s*:\s*(?!\d)"), lambda m: ", "),
    (re.compile(r"\s+/\s+|\s*·\s*"), lambda m: ", "),
    # phone numbers 010-1234-5678
    (re.compile(r"(?<!\d)0\d{1,2}-\d{3,4}-\d{4}(?!\d)"), lambda m: digits(m.group(0))),
    # versions / IPs 3.14.7 -> 삼 점 십사 점 칠
    (re.compile(r"(?<![\d.])\d+(?:\.\d+){2,}(?![\d.])"),
     lambda m: " 점 ".join(sino(int(p)) if len(p) < 3 else digits(p) for p in m.group(0).split("."))),
    # time ranges 11:30~21:00 -> 11:30부터 21:00까지 (the times are read by the next rule)
    (re.compile(r"(?<!\d)(\d{1,2}:\d{2})\s*[~∼-]\s*(\d{1,2}:\d{2})(?!\d)"), lambda m: f"{m.group(1)}부터 {m.group(2)}까지"),
    # times 20:37, 오후 3:05
    (re.compile(r"(오전 |오후 )?(?<!\d)([01]?\d|2[0-4]):([0-5]\d)(?!\d)"), _time),
    # model codes 5600X, 4090Ti
    (re.compile(r"(?<![\d.])(\d+)([A-Z][A-Za-z]{0,2})(?![A-Za-z])"), _model_code),
    # ranges 1~3문장 -> 일에서 삼 문장 (the right side keeps its counter for the rules below)
    (re.compile(r"(?<![\d.])(\d+)\s*[~∼]\s*(?=\d)"), lambda m: sino(int(m.group(1))) + "에서 "),
    # negative temperatures / numbers
    (re.compile(r"(?<![\w.])-(\d+(?:\.\d+)?)\s?(?:℃|°C|도)"),
     lambda m: "영하 " + (decimal(m.group(1)) if "." in m.group(1) else sino(int(m.group(1)))) + " 도"),
    (re.compile(r"(?<![\w.])-(?=\d)"), lambda m: "마이너스 "),
    # currency prefix $20
    (re.compile(r"([$₩€¥£])\s?((?:" + _NUM + r")(?:\.\d+)?)"), _currency),
    # number + unit (18GB, 23%, 3.5GHz)
    (re.compile(r"((?:" + _NUM + r")(?:\.\d+)?)(\s?)(" + _UNIT_RE + r")(?![A-Za-z])"), _unit),
    # number + Hangul counter (3개, 2026년, 6월, 18기가)
    (re.compile(r"((?:" + _NUM + r")(?:\.\d+)?)(\s?)([가-힣]+)"), _counted),
    # remaining numbers
    (re.compile(r"(?:" + _NUM + r")(?:\.\d+)?"), _bare),
    # english words / acronyms
    (re.compile(r"[A-Za-z][A-Za-z\-]*[A-Za-z]|[A-Za-z]"), _english),
    # symbols
    (re.compile(r"\s*&\s*"), lambda m: " 앤드 "),
    (re.compile(r"\s*\+\s*"), lambda m: " 플러스 "),
]


def normalize(text: str) -> str:
    for pattern, repl in _KO_NAME_FIXES:
        text = pattern.sub(repl, text)
    for pattern, repl in _RULES:
        text = pattern.sub(repl, text)
    text = re.sub(r"\s*[~∼]\s*", "에서 ", text)                  # any range left over
    text = re.sub(r"\s*,(\s*,)+", ",", text)                   # collapse ", ," left by removed symbols
    text = re.sub(r"^\s*,\s*|\s*,\s*(?=[.!?]|$)", "", text)     # no leading / trailing comma
    return re.sub(r"\s{2,}", " ", text).strip()


if __name__ == "__main__":
    for s in ["지금 메모리는 18기가 정도 쓰고 있어요.", "CPU 사용률은 23%이고 GPU VRAM은 11.2GB예요.",
              "크롬 탭이 3개, 디스코드 창이 2개 열려 있어요.", "지금은 20:37이에요. 회의는 오후 3:05에 시작해요.",
              "2026년 6월 14일, 10월 1일", "가격은 $20이고 1,234,567원입니다.", "Python 3.14.7 버전, 1~3문장",
              "Chrome이랑 Discord, YouTube 켜져 있어요.", "전화번호는 010-1234-5678이에요.",
              "20명, 25살, 12시간, 100개, 1번째", "Ryzen 5600X, RTX 3060 12GB"]:
        print(f"{s}\n  -> {normalize(s)}")
