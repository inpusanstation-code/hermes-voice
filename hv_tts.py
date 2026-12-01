"""Text to speech: what is spoken (speakable, number reading, names), the voices, fixed prompts, sentence splitting.
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
"""
from __future__ import annotations

from hv_config import *  # noqa: F401,F403
from hv_state import *  # noqa: F401,F403
from hv_audio import *  # noqa: F401,F403
from hv_asr import *  # noqa: F401,F403

# ── text-to-speech ───────────────────────────────────────────────────────────────────────────
# Written-style leftovers that must never be read aloud (a voice answer is not a report).
_FILE_EXT = r"(?:py|ps1|psm1|js|ts|json|ya?ml|md|txt|exe|bat|cmd|vbs|log|db|dll|csv|xlsx?|docx?|pptx?|pdf|toml|ini|lnk|sh)"
_MD = [
    (re.compile(r"```.*?```", re.S), " "),                                   # code blocks
    (re.compile(r"`[^`\n]*`"), ""),                                          # inline code: commands, paths
    (re.compile(r"^\s*#{1,6}\s.*$", re.M), ""),                              # headings ('### 기본 정보')
    (re.compile(r"^\s*\|.*\|\s*$", re.M), ""),                               # table rows
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),                           # [text](link) -> text
    (re.compile(r"https?://\S+|www\.\S+"), ""),                              # URLs
    (re.compile(r"[A-Za-z]:[\\/][^\s,)]*|(?<![\w가-힣])(?:~|\.{1,2})?/[\w.\-]+(?:/[\w.\-]+)+"), ""),   # paths
    (re.compile(rf"[\w\-]+\.{_FILE_EXT}\b", re.I), ""),                      # file names (korea_map_helper.py)
    (re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b"), ""),                          # snake_case identifiers
    (re.compile(r"\((?:[^()가-힣]*|[^()]*(?:포트|port)\s*\d+[^()]*)\)"), ""),   # '(pc_helper)', '(포트 8788)'
    (re.compile(r"(?:포트|port)\s*\d{2,5}", re.I), ""),
    (re.compile(r"^\s*(?:[-•*+]|\d+[.)])\s+", re.M), ""),                     # bullets / '1.' list numbers
    (re.compile(r"\*\*([^*]+)\*\*\s*:?"), r"\1,"),                           # '**운영체제**:' -> '운영체제,'
    (re.compile(r"\s*->\s*|\s*→\s*"), "에서 "),
    (re.compile(r"(?<=[가-힣A-Za-z])/(?=[가-힣A-Za-z])"), ", "),             # '생성/편집' -> '생성, 편집'
    (re.compile(r"[*_`#>|]+"), ""),
    (re.compile(r"\(\s*\)|,\s*,"), ","),
]


# Names Hermes keeps writing wrong (it repeats its own earlier replies): fixed before they are spoken or shown.
_NAME_FIXES = [
    (re.compile(r"크림\s?(?:데저트|디저트)"), "크림슨 데저트"),          # Crimson Desert (05:20, 05:24)
    (re.compile(r"프로젝트\s?존\s?보이드|프로젝트\s?좀비\s?보이드"), "프로젝트 좀보이드"),
    (re.compile(r"(?<![가-힣])유폴(?=\s|$|[.,?!]|채널|의|에서)"), "위폴"),
    # CPU names: 'i7-14700' was read '아이칠-만 사천칠백'
    (re.compile(r"(?<![A-Za-z])[iI]3[-\s]?(?=\d)"), "아이쓰리 "), (re.compile(r"(?<![A-Za-z])[iI]5[-\s]?(?=\d)"), "아이파이브 "),
    (re.compile(r"(?<![A-Za-z])[iI]7[-\s]?(?=\d)"), "아이세븐 "), (re.compile(r"(?<![A-Za-z])[iI]9[-\s]?(?=\d)"), "아이나인 "),
]


# Sizes and percentages are read with Sino-Korean numbers: Hermes wrote '아홉 기가반' for 9.5GB (05:27), which is
# heard as wrong. Native numerals right before these units are switched ('아홉 기가반' -> '구 점 오 기가').
_NATIVE_TO_SINO = {"한": "일", "하나": "일", "두": "이", "둘": "이", "세": "삼", "셋": "삼", "네": "사", "넷": "사",
                   "다섯": "오", "여섯": "육", "일곱": "칠", "여덟": "팔", "아홉": "구"}
_NATIVE_NUM = "|".join(sorted(_NATIVE_TO_SINO, key=len, reverse=True))
_NATIVE_BEFORE_UNIT = re.compile(rf"(?<![가-힣])(열\s?(?:{_NATIVE_NUM})?|{_NATIVE_NUM})\s?(?=(?:기가|메가|테라|킬로바이트|퍼센트))")


def _sino_unit(m: re.Match) -> str:
    w = m.group(1).replace(" ", "")
    if w.startswith("열"):
        rest = w[1:]
        return "십" + (_NATIVE_TO_SINO.get(rest, "") if rest else "") + " "
    return _NATIVE_TO_SINO[w] + " "


_TOOL_MARKUP = re.compile(r"<\s*/?\s*(?:function|parameter|tool_call|tool_use|invoke)\b", re.I)


def cut_tool_markup(text: str) -> str:
    """A tool call the model wrote as text ('… 보겠습니다. < <function= <parameter= </parameter') is never read:
    everything from the first tag on is dropped (18:05 it was read aloud)."""
    m = _TOOL_MARKUP.search(text or "")
    return (text[:m.start()].rstrip(" <") if m else text) if text else text


def fix_names(text: str) -> str:
    text = cut_tool_markup(text)
    for pattern, repl in _NAME_FIXES:
        text = pattern.sub(repl, text)
    # the local Qwen sometimes slips Chinese into Korean ('…알려주시면升级 가능 여부', 17:49)
    text = text.replace("升级", "업그레이드 ").replace("确认", "확인").replace("推荐", "추천")
    text = re.sub(r"(?<![(（])[一-鿿]{1,6}(?![^(（]*[)）])", "", text)   # Hanzi left outside parentheses
    text = _NATIVE_BEFORE_UNIT.sub(_sino_unit, text)
    text = re.sub(r"(?<=[일이삼사오육칠팔구십])\s?(기가|메가|테라)반", r" 점 오 \1", text)     # '구 기가반' -> '구 점 오 기가'
    return text


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def spoken_limit() -> int:
    """Sentences spoken before stopping with the 'more' prompt; 0 in config = no limit."""
    return CONFIG.get("max_spoken_sentences") or 10 ** 9


def cut_heard(sentence: str, frac: float) -> tuple[str, str]:
    """Split a sentence at the point the user had heard when they cut in (frac of its audio), on a word boundary:
    (heard, not heard). Korean TTS time is close enough to proportional to the characters for this."""
    k = int(len(sentence) * max(0.0, min(1.0, frac)))
    if k <= 0:
        return "", sentence
    if k >= len(sentence):
        return sentence, ""
    sp = sentence.rfind(" ", 0, k + 1)
    if sp <= 0:                                   # not even the first word was finished
        return "", sentence
    return sentence[:sp].rstrip(" ,"), sentence[sp:].lstrip()


def speakable(text: str) -> str:
    text = fix_names(text)
    # the local 9B sometimes slips a Chinese character into Korean ('잘動하고'): the voice would read it as noise
    text = _CJK.sub("", text)
    for pattern, repl in _MD:
        text = pattern.sub(repl, text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    text = re.sub(r"^[,.:\s]+|[,:\s]+$", "", text)
    return text if re.search(r"[가-힣A-Za-z0-9]", text) else ""


# Named voices the user can pick by speaking ("유나 목소리로 바꿔줘"): name -> (engine, voice id)
VOICES = {
    "서연": ("supertonic", "F1"), "지민": ("supertonic", "F2"), "하은": ("supertonic", "F3"),
    "유나": ("supertonic", "F4"), "수아": ("supertonic", "F5"),
    "민준": ("supertonic", "M1"), "도윤": ("supertonic", "M2"), "서준": ("supertonic", "M3"),
    "하준": ("supertonic", "M4"), "지호": ("supertonic", "M5"),
    "선희": ("edge", "ko-KR-SunHiNeural"), "인준": ("edge", "ko-KR-InJoonNeural"),
}
VOICE_GENDER = {n: "female" for n in ("서연", "지민", "하은", "유나", "수아", "선희")} | \
               {n: "male" for n in ("민준", "도윤", "서준", "하준", "지호", "인준")}

_supertonic: dict = {"styles": {}}


def _supertonic_engine(voice_id: str | None = None):
    """Load Supertonic once (ONNX on CPU; a few threads so Strata's CPU experts keep theirs)."""
    if "tts" not in _supertonic:
        os.environ.setdefault("SUPERTONIC_INTRA_OP_THREADS", "4")
        from supertonic import TTS
        t = time.time()
        _supertonic["tts"] = TTS(auto_download=True)
        log.info("supertonic loaded in %.1fs (%d Hz)", time.time() - t, _supertonic["tts"].sample_rate)
    voice_id = voice_id or CONFIG["supertonic_voice"]
    if voice_id not in _supertonic["styles"]:
        _supertonic["styles"][voice_id] = _supertonic["tts"].get_voice_style(voice_name=voice_id)
    return _supertonic["tts"], _supertonic["styles"][voice_id]


def current_voice() -> tuple[str, str]:
    return (CONFIG["tts_engine"],
            CONFIG["supertonic_voice"] if CONFIG["tts_engine"] == "supertonic" else CONFIG["tts_voice"])


def voice_name(engine: str, voice_id: str) -> str:
    return next((n for n, v in VOICES.items() if v == (engine, voice_id)), voice_id)


def has_batchim(word: str) -> bool:
    ch = word[-1]
    return "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 != 0


_GLUED_LATIN = re.compile(r"(?<=[가-힣])[a-z]{2,8}(?![A-Za-z0-9])")
_FOREIGN_SCRIPT = re.compile(r"[؀-ۿ֐-׿Ѐ-ӿ぀-ヿ一-鿿฀-๿]+")


def synthesize(text: str, voice: tuple[str, str] | None = None) -> np.ndarray:
    engine, voice_id = voice or current_voice()
    if engine == "supertonic":
        try:
            tts, style = _supertonic_engine(voice_id)
            # a local model slips in stray scripts ('4초 حب·4초呼', '7초憋혀'): the Korean voice can't read them
            text = re.sub(r"\s{2,}", " ", _FOREIGN_SCRIPT.sub("", text)).strip() or text
            text = _GLUED_LATIN.sub("", text)     # '6주 미지wen' (Bonsai, 2026-12-02): lower-case junk glued to Korean
            spoken = ko_normalize.normalize(text)          # 18GB -> 십팔 기가바이트, CPU -> 씨피유
            if spoken != text:
                log.info("tts normalize: %s -> %s", text, spoken)
            wav, _ = tts.synthesize(spoken, voice_style=style, lang=CONFIG["language"],
                                    total_steps=CONFIG["supertonic_steps"],
                                    speed=CONFIG["supertonic_speed"])
            pcm = np.clip(np.asarray(wav, dtype=np.float32).reshape(-1), -1, 1)
            peak = float(np.abs(pcm).max()) if pcm.size else 0.0
            if peak > 0.02:                                   # output peaks ~0.3: normalize to 0.85
                pcm = pcm * (0.85 / peak)
            if tts.sample_rate != TTS_RATE:
                n = int(len(pcm) * TTS_RATE / tts.sample_rate)
                pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm)
            return (pcm * 32767).astype(np.int16)
        except Exception:
            log.exception("supertonic failed; falling back to edge for this sentence")
    return _edge_synthesize(text, voice_id if engine == "edge" else CONFIG["tts_voice"])


def _edge_synthesize(text: str, edge_voice: str) -> np.ndarray:
    async def _mp3() -> bytes:
        chunks = []
        async for chunk in edge_tts.Communicate(text, edge_voice).stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
        return b"".join(chunks)
    mp3 = asyncio.run(_mp3())
    pcm = subprocess.run([FFMPEG, "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1",
                          "-ar", str(TTS_RATE), "pipe:1"], input=mp3, capture_output=True,
                         check=True, creationflags=NO_WINDOW).stdout
    return np.frombuffer(pcm, dtype=np.int16)


_speech_cache: dict[str, np.ndarray] = {}

# (pattern on tool name + preview label, line) — said once per turn when Hermes starts such a tool
TOOL_FILLERS = [
    (r"korea_map_helper|maps?\b|geocode", "지도에서 찾아볼게요."),
    (r"escalate\.py.*\bstart\b", "상위 모델에게 넘길게요."),
    (r"escalate\.py.*\b(wait|reply)\b", "상위 모델이 작업 중이에요. 조금만 기다려 주세요."),
    (r"pc_helper|sysinfo|topmem", "컴퓨터 상태를 확인해 볼게요."),
    (r"wepoll_notebooklm", "노트북엘엠 작업을 하고 있어요."),
    (r"us_market_briefing|stocks?\b", "시장 정보를 모으고 있어요."),
    (r"^web_search|^web_extract|search", "인터넷에서 찾아볼게요."),
    (r"^browser", "브라우저로 확인해 볼게요."),
    (r"^(write_file|patch)", "파일을 고치는 중이에요."),
    (r"^(read_file|search_files)", "파일을 살펴볼게요."),
    (r"^vision", "화면을 살펴보고 있어요."),
    (r"^delegate_task", "작업을 나눠서 처리하고 있어요."),
    (r"^(terminal|process|execute_code)", "컴퓨터에서 확인해 볼게요."),
]   # skill_view, memory, todo … are internal: no line


def tool_filler(event: dict) -> str | None:
    probe = f"{event.get('tool', '')} {event.get('label', '')}"
    return next((line for pattern, line in TOOL_FILLERS if re.search(pattern, probe, re.I)), None)


def fixed_lines() -> list[str]:
    return [*CONFIG["greetings"], CONFIG["no_speech_prompt"], CONFIG["not_understood_prompt"],
            *CONFIG["fillers_first"], *CONFIG["fillers_more"], *CONFIG["fillers_long"],
            *(line for _p, line in TOOL_FILLERS)]


def cached_speech(text: str) -> np.ndarray:
    """Fixed prompts (greetings, fillers, …) are synthesized once and reused."""
    if text not in fixed_lines():
        return synthesize(text)
    if text not in _speech_cache:
        _speech_cache[text] = synthesize(text)
    return _speech_cache[text]


def warm_prompts() -> None:
    for text in fixed_lines():
        try:
            cached_speech(text)
        except Exception:
            log.exception("prompt warm-up failed")


def tone(freq: float, ms: int, vol: float = 0.25) -> np.ndarray:
    t = np.arange(int(TTS_RATE * ms / 1000)) / TTS_RATE
    env = np.minimum(1, np.minimum(t, t[::-1]) * 60)          # 16 ms fade in/out
    return (np.sin(2 * np.pi * freq * t) * env * vol * 32767).astype(np.int16)


BEEP_START = np.concatenate([tone(660, 90), tone(880, 110)])
BEEP_END = np.concatenate([tone(880, 90), tone(560, 130)])
CHIME = np.concatenate([tone(988, 120), tone(0.0001, 60, 0.0), tone(1319, 160), tone(0.0001, 60, 0.0), tone(988, 120),
                        tone(1319, 220)])                     # reminders / alarms


# ── sentence splitting for streamed replies ──────────────────────────────────────────────────
# A sentence ends at . ! ? … ~ followed by real whitespace (or a newline). While streaming, punctuation at
# the very end of the buffer is NOT an end yet ("평점 4." may continue as "4.5점"), and a dot between digits
# never is.
# A newline always ends a sentence too (list items and headings rarely end with a period).
_SENT_END = re.compile(r"(.+?(?:(?:(?<!\d)[.!?。…~]+|\d[!?。…~]+)(?=\s)|\n))", re.S)
_SENT_END_FINAL = re.compile(r"(.+?(?:(?:(?<!\d)[.!?。…~]+|\d[!?。…~]+)(?=\s|$)|\n))", re.S)


def pop_sentences(buf: str, final: bool = False) -> tuple[list[str], str]:
    out, pos = [], 0
    for m in (_SENT_END_FINAL if final else _SENT_END).finditer(buf):
        out.append(m.group(1))
        pos = m.end()
    rest = buf[pos:]
    if len(rest) > 140:                                        # long clause without punctuation
        cut = max(rest.rfind(",", 0, 140), rest.rfind(" ", 0, 140))
        if cut > 40:
            out.append(rest[:cut + 1])
            rest = rest[cut + 1:]
    if final and rest.strip():
        out.append(rest)
        rest = ""
    return [s for s in (speakable(x) for x in out) if s], rest
