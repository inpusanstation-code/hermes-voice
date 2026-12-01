"""Speech to text (hex on Windows, faster-whisper on Linux), the second pass and the misheard-word fixes.
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
"""
from __future__ import annotations

from hv_config import *  # noqa: F401,F403
from hv_state import *  # noqa: F401,F403
from hv_audio import *  # noqa: F401,F403

# ── speech-to-text via hex (the running Hex app transcribes on CPU) ──────────────────────────
def hex_app_running() -> bool:
    if not pc.IS_WIN:                       # Linux: faster-whisper runs in-process
        return True
    return subprocess.run([HEX_CLI, "status"], capture_output=True, timeout=15,
                          creationflags=NO_WINDOW).returncode == 0


def ensure_hex_app() -> bool:
    """Only transcribe through the running app: the standalone CLI path loads the model on the
    GPU (~870 MB) and can starve Strata."""
    if not pc.IS_WIN or hex_app_running():
        return True
    version = (HEX_ROOT / "current-version").read_text(encoding="utf-8").strip()
    subprocess.Popen([HEX_ROOT / "versions" / version / "hex.exe", "app"],
                     creationflags=subprocess.DETACHED_PROCESS | NO_WINDOW,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        time.sleep(1)
        if hex_app_running():
            return True
    return False


def _hex_transcribe(path: str, model: str) -> str:
    """One hex run (one retry on a transient failure, e.g. exit 4 while a dictation is running).
    'No speech was heard' is an answer, not a hiccup: it is not retried (that cost ~2 s per noise).
    Linux: faster-whisper with the same contract (RuntimeError('no speech ...') for silence)."""
    if not pc.IS_WIN:
        return pc.linux_transcribe(path, model, CONFIG)
    for attempt in (1, 2):
        res = subprocess.run([HEX_CLI, "transcribe", "--model", model, "--language", CONFIG["language"], path],
                             capture_output=True, timeout=120, creationflags=NO_WINDOW)
        if res.returncode == 0:
            break
        err = res.stderr.decode("utf-8", "replace").strip()[:300]
        log.warning("hex transcribe (%s) attempt %d failed (%d): %s", model, attempt, res.returncode, err)
        if "no speech" in err:
            break
        time.sleep(0.8)
    if res.returncode != 0:
        raise RuntimeError(f"hex transcribe failed ({res.returncode})")
    try:
        return res.stdout.decode("utf-8").strip()
    except UnicodeDecodeError:          # delegated replies come back in the ANSI code page
        return res.stdout.decode("mbcs", "replace").strip()


# A command that names an app/target but has no action word ('유튜브 다들하고' for '유튜브 닫으라고') is where
# the fast model fails. Only then is the phrase run again through the bigger model (Whisper large-v3-turbo,
# ~7 s on CPU; the GPU is full with Strata), which heard 닫으라고/닫더라고 where Qwen heard 다들하고.
_TARGET_WORD = re.compile(r"(유튜브|메모장|크롬|브라우저|네이버|넷플릭스|스팀|게임|음악|노래|영상|창|탭|프로그램|앱)")
_ACTION_WORD = re.compile(r"(켜|꺼|끄|닫|열|틀|실행|종료|재생|멈|정지|찾|검색|보여|알려|줘|띄워|내려|올려|바꿔|"
                          r"줄여|키워|뭐|어때|있어|없어|\?)")


_SUSPECT = re.compile(r"(다들\s?하고|다들\s?하라고)")    # Qwen's hearing of '닫으라고' (01:26-01:27 log)


def needs_second_pass(text: str) -> bool:
    # only short commands: '음악이랑 Windows 듀얼 부팅...' (a question) got a Whisper pass and took 17.3 s (07:50)
    if not text or len(norm(text)) > 40:
        return False
    if _SUSPECT.search(text):
        return True
    return len(norm(text)) <= 15 and bool(_TARGET_WORD.search(text)) and not _ACTION_WORD.search(text)


def transcribe(audio: np.ndarray, second_pass: bool = True) -> str:
    if not ensure_hex_app():
        raise RuntimeError("hex app unavailable")
    with tempfile.TemporaryDirectory(prefix="hermes-voice-") as tmp:
        path = os.path.join(tmp, "utt.wav")
        with wave.open(path, "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(ENGINE_RATE)
            w.writeframes(audio.astype(np.int16).tobytes())
        text = fix_asr(_hex_transcribe(path, CONFIG["asr_model"]))
        second = CONFIG.get("asr_model_second")
        if second and second_pass and needs_second_pass(text) and \
                pc.asr_second_pass_differs(CONFIG["asr_model"], second, CONFIG):
            t = time.time()
            try:
                alt = fix_asr(_hex_transcribe(path, second))
            except RuntimeError:
                alt = ""
            use = bool(alt) and bool(_ACTION_WORD.search(alt)) and not re.search(r"[A-Za-z]{4,}", alt)
            log.info("asr second pass (%.1fs): %r -> %r%s", time.time() - t, text, alt, "" if use else " (kept first)")
            if use:
                text = alt
    return text


# Words the small ASR model keeps mishearing (from logs/utterances). Hex's vocabulary (hex vocabulary list)
# catches some; this catches the rest. Only non-words or forms followed by an open/close verb are touched.
_ASR_FIXES = [
    (re.compile(r"(명후장|매모장|매모창|메모창|외모장|매물장|명\s?모장)"), "메모장"),
    (re.compile(r"매우\s?(짱|장)(?=\s?(을|좀|켜|열|꺼|닫))"), "메모장"),
    (re.compile(r"매우\s?장쾌적"), "메모장 켜줘"),
    (re.compile(r"오빠스|오푸스"), "오퍼스"),
    (re.compile(r"(인트로픽|인트로핑|엔트로핑|엔트롭닉|앤트롭릭|엔트롭릭|인투픽|안트로픽|앤쓰로픽|엔쓰로픽)"), "앤트로픽"),
    (re.compile(r"닫더라고"), "닫으라고"),                 # a command to the assistant, not a story
    (re.compile(r"헤르메즈|허르메스"), "헤르메스"),
    (re.compile(r"(?<![가-힣])유폴(?=\s|$|[.,?!]|채널|의|에서)"), "위폴"),   # the user's channel, misheard (03:22, 04:13 logs)
    (re.compile(r"크림\s?(?:데저트|디저트)"), "크림슨 데저트"),   # Crimson Desert, heard as 크림데저트 (05:20)
    (re.compile(r"(?:프로젝트\s?)?(?:존|좀비|촘)\s?보이드"), "프로젝트 좀보이드"),   # heard as '존 보이드' (05:27)
    (re.compile(r"뭐가인지"), "뭐가 있는지"),                          # '게임 뭐가 있는지' heard as '뭐가인지' (05:31)
    # 19:56-19:57 '미증시' heard as '위증시' / '미정시' and briefed as the Korean market (KOSPI)
    (re.compile(r"(?<![가-힣])(위|미|비|이)\s?(증시|정시|쯩시|증세)(?=\s|$|[.,?!]|소식|브리핑|뉴스|어때|좀)"), "미국 증시"),
    (re.compile(r"(?<![가-힣])(응급|은급|음급|운급|윽급|으급|믹|미국)\s?증\s?시(?=\s|$|[.,?!]|소식|브리핑|뉴스|어때|좀)"), "미국 증시"),
    (re.compile(r"미\s?증권"), "미국 증권"),
    (re.compile(r"(?<![가-힣])미장(?=\s|$|[.,?!]|소식|브리핑|어때)"), "미국 증시"),
    (re.compile(r"(티비|TV|tv|텔레비)\s?수리"), r"\1 소리"),            # 'TV 소리를 왜 받아들이냐' heard as 'TV 수리' (04:32)
    # '재미나이 앱켜주' (04:57): the ASR drops the last vowel of 줘 and glues the verb to 앱
    (re.compile(r"(앱|어플)(?=켜|열어|꺼|닫아|틀어|실행)"), r"\1 "),
    (re.compile(r"(켜|열어|틀어|꺼|닫아|해|들어가|보여|찾아|알려|바꿔|띄워|보내|적어|재생해|실행해)\s?주(?=[.?!]|$)"), r"\1 줘"),
]


# On TV noise the model can print the vocabulary itself ('아, 헤르메스, 오퍼스, 스트라타, 큐웬, 유튜브'):
# a comma list of three or more vocabulary terms is never something the user said ('헤르메스, 유튜브 켜줘' is).
_VOCAB = r"(?:메모장|헤르메스|오퍼스|스트라타|큐웬|유튜브)"
_VOCAB_LIST = re.compile(rf"(?:^|(?<=\s))(?:아,?\s*)?{_VOCAB}(?:\s*,\s*{_VOCAB}){{2,}}\s*[.,]?")


def is_vocab_noise(text: str, busy: bool = False) -> bool:
    """Nothing but hint words: two or more is noise; over the app one is too, unless it is a call ('헤르메스')."""
    t = text.strip()
    if not _VOCAB_ONLY.match(t):
        return False
    terms = re.findall(_VOCAB, t)
    return len(terms) >= 2 or (busy and terms != ["헤르메스"])


_KEO = re.compile(r"(?<![가-힣])커(?=\s?(달라고|달라|줘|봐|보라고|줄래|라고))")   # '유튜브 좀 커달라고' = 켜달라고


_LEARNED_FIXES = APP_DIR / "learned" / "asr_fixes.json"
_PENDING_NOTICE = APP_DIR / "learned" / "pending_notice.json"   # self_improve.py NOTICE


def take_pending_notice() -> str:
    """The nightly run's one-time notice (self_improve.notify_if_ready), removed once read."""
    try:
        text = json.loads(_PENDING_NOTICE.read_text(encoding="utf-8")).get("text", "")
        _PENDING_NOTICE.unlink()
    except (OSError, ValueError):
        return ""
    log.info("pending notice: %s", text)
    return text
_learned_cache: dict = {"mtime": None, "rules": []}


def learned_fixes() -> list[tuple[re.Pattern, str]]:
    """Fix rules the nightly self-improvement learned (self_improve.py): 'wrong' matched with any spacing, not
    inside a longer word. Re-read whenever the file changes (and gone again after a rollback)."""
    try:
        mtime = _LEARNED_FIXES.stat().st_mtime
    except OSError:
        _learned_cache.update(mtime=None, rules=[])
        return []
    if mtime != _learned_cache["mtime"]:
        rules = []
        try:
            for r in json.loads(_LEARNED_FIXES.read_text(encoding="utf-8")):
                key = r.get("wrong_key") or ""
                if len(key) >= 2 and r.get("right"):
                    rules.append((re.compile(r"(?<![가-힣])" + r"\s?".join(map(re.escape, key))), r["right"]))
        except (OSError, ValueError, re.error):
            log.exception("learned asr fixes unreadable")
        _learned_cache.update(mtime=mtime, rules=rules)
    return _learned_cache["rules"]


def fix_asr(text: str) -> str:
    fixed = _VOCAB_LIST.sub("", text).strip()
    if _TARGET_WORD.search(fixed):
        fixed = _KEO.sub("켜", fixed)
    for pat, rep in _ASR_FIXES:
        fixed = pat.sub(rep, fixed)
    if len(norm(fixed)) <= 30:          # learned rules: short commands only - '다들하고' is also a real phrase
        for pat, rep in learned_fixes():   # ('모두가 다들하고 있어'), and misheard commands are what hurts
            fixed = pat.sub(rep, fixed)
    if fixed != text:
        log.info("asr fix: %s -> %s", text, fixed)
    return fixed




# (moved here from the command-reading part: used by is_vocab_noise above and by it)
_VOCAB_ONLY = re.compile(r"^(?:(?:메모장|헤르메스|오퍼스|스트라타|큐웬|유튜브)(?:은|는|이|가|을|를|도|에|,)?\s*)+[.?!]?$")


def norm(s: str) -> str:
    return re.sub(r"[^\w가-힣]", "", s).lower()
