"""Handing work on (escalation), error explanations, PC-trouble guides and task guides, the US market command.
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
"""
from __future__ import annotations

from hv_config import *  # noqa: F401,F403
from hv_state import *  # noqa: F401,F403
from hv_audio import *  # noqa: F401,F403
from hv_asr import *  # noqa: F401,F403
from hv_tts import *  # noqa: F401,F403
from hv_understand import *  # noqa: F401,F403
from hv_understand import _LOCAL_PROVIDERS  # noqa: F401

ESCALATE_PY = HERMES_HOME / "scripts" / "escalate.py"
ESCALATION_DEFAULTS = HERMES_HOME / "escalations" / "defaults.json"     # shared with Hermes' skill
BACKEND_KO = {"claude": "클로드 코드", "opencode": "오픈코드"}
MODEL_KO = {"fable": "페이블", "fable-5.2": "페이블 5.2", "opus": "오퍼스", "sonnet": "소네트", "haiku": "하이쿠",
            "argon": "아르곤", "carbon": "카본", "gemini-pro": "제미나이 프로", "flash": "플래시"}
PERMISSION_KO = {"plan": "분석만", "ask": "확인 후 실행", "auto": "알아서"}


def escalation_defaults() -> dict | None:
    try:
        d = json.loads(ESCALATION_DEFAULTS.read_text(encoding="utf-8"))
        return d if d.get("backend") and d.get("model") else None
    except (OSError, ValueError):
        return None


def set_escalation_defaults(backend: str | None = None, model: str | None = None,
                            permission: str | None = None, clear: bool = False) -> None:
    """Delegate to escalate.py so the file format and model validation live in one place."""
    args = ["--clear"] if clear else [a for k, v in (("--backend", backend), ("--model", model),
                                                       ("--permission", permission)) if v for a in (k, v)]
    py = pc.hermes_tool_python(HERMES_HOME)
    r = subprocess.run([str(py), str(ESCALATE_PY), "defaults", *args], capture_output=True, timeout=30,
                       creationflags=NO_WINDOW)
    log.info("escalation defaults %s -> rc %d %s", args, r.returncode, r.stdout.decode("utf-8", "replace")[:200])


_BACKEND_WORDS = [("오픈코드", "opencode"), ("opencode", "opencode"), ("클로드", "claude"), ("claude", "claude")]
_MODEL_WORDS = [("제미나이프로", "gemini-pro"), ("페이블", "fable"), ("fable", "fable"), ("오퍼스", "opus"),
                ("opus", "opus"), ("소네트", "sonnet"), ("소넷", "sonnet"), ("sonnet", "sonnet"), ("하이쿠", "haiku"),
                ("haiku", "haiku"), ("아르곤", "argon"), ("플래시", "flash"), ("카본", "carbon")]
_PERM_WORDS = [("분석만", "plan"), ("알아서", "auto"), ("확인", "ask")]
_GEMINI_ONLY = {"argon", "flash", "carbon", "gemini-pro"}       # these exist only through OpenCode


def escalation_default_command(text: str) -> tuple[str, dict | None] | None:
    """Spoken preset for error hand-over: ("set", {...}) | ("clear", None) | ("report", None) | None.
    Needs a 'default/from now on' word so "클로드한테 넘겨" (escalate now) is not mistaken for it."""
    t = text.replace(" ", "").lower()
    defaultish = re.search(r"(기본|디폴트|default|앞으로|항상|매번|자동으로)", t)
    errorish = re.search(r"(오류|에러|문제|상위모델|에스컬|넘겨|맡겨|해결|수정)", t)
    if not (defaultish and errorish):
        return None
    if re.search(r"(매번물어|묻게|물어봐|기본값(을)?(지워|삭제|해제|없애|취소)|디폴트(를)?(지워|삭제|해제|없애|취소))", t):
        return "clear", None
    backend = next((v for w, v in _BACKEND_WORDS if w in t), None)
    model = next((v for w, v in _MODEL_WORDS if w in t), None)
    perm = next((v for w, v in _PERM_WORDS if w in t), None)
    if not (backend or model or perm):
        return ("report", None) if re.search(r"(뭐|무엇|확인|어떻게|알려)", t) else None
    if model in _GEMINI_ONLY:
        backend = "opencode"
    return "set", {"backend": backend, "model": model, "permission": perm}


def service_up(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=2).read(64)
        return True
    except urllib.error.HTTPError:
        return True                                  # it answered (even 401/404 means it is running)
    except Exception:
        return False


_ERROR_EXPLANATIONS = [   # (pattern in the raw error, plain-language cause + what to do)
    (r"context (is )?too small|minimum_context",
     "주 모델인 스트라타가 잠깐 꺼져서 대체 모델로 넘어갔는데, 대체 모델의 대화 길이 설정이 작아서 헤르메스가 "
     "거절했어요. 스트라타가 다시 켜지면 해결되니 1분쯤 뒤에 다시 말해 주세요."),
    (r"401|unauthori[sz]ed|invalid api key|api key",
     "헤르메스 접속 키가 맞지 않아요. 헤르메스 설정의 키가 바뀐 것 같아요. 트레이에서 앱을 종료했다가 다시 켜 주세요."),
    (r"429|rate.?limit|too many requests",
     "요청이 한꺼번에 몰려서 잠깐 막혔어요. 조금 뒤에 다시 말해 주세요."),
    (r"blocked|deny rule|denied|forbidden",
     "보안 설정 때문에 그 명령은 실행이 막혀 있어요. 레지스트리 수정 같은 위험한 작업은 허용하지 않게 해 뒀어요. "
     "다른 방법으로 해 달라고 말해 주세요."),
    (r"timed? ?out|timeout",
     "헤르메스 응답이 너무 오래 걸려서 중간에 끊겼어요. 로컬 모델이 디스코드 같은 다른 요청을 처리하느라 바빴을 수 "
     "있어요. 잠시 후에 다시 말해 주세요."),
    (r"didn't respond in time|temporarily unavailable|provider said|connection error",
     "모델 서버가 제때 답하지 않았어요. 잠깐 바빴거나 꺼져 있었을 수 있어요. 잠시 후에 다시 말해 주세요."),
    (r"hex",
     "음성을 글자로 바꾸는 헥스가 응답하지 않아요. 헥스 받아쓰기를 동시에 쓰고 있었다면 잠깐 멈추고 다시 말해 주세요."),
]


def running_game() -> str | None:
    """Name of a running game (same rule as Strata_GameWatcher, which stops Strata to free VRAM for it)."""
    if not pc.IS_WIN:
        return pc.running_game()
    ps = (r"Get-Process | ? { $_.Path -match '(?i)\\steamapps\\common\\|^C:\\XboxGames\\|\\Epic Games\\' -and "
          r"$_.Path -notmatch '(?i)\\(Steamworks Shared|wallpaper_engine|Lossless Scaling|Soundpad|CrosshairX|"
          r"Minecraft Launcher|GameSave)\\' } | Select -First 1 -Expand Path")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=10,
                           creationflags=NO_WINDOW)
        path = r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return None
    if not path:
        return None
    m = re.search(r"(?i)\\(?:steamapps\\common|XboxGames|Epic Games)\\([^\\]+)", path)
    return m.group(1) if m else Path(path).stem


def game_pause_message(game: str) -> str:
    return (f"{game} 게임이 실행돼서, 그래픽 메모리를 비워 주려고 로컬 AI를 잠시 꺼 둘게요. "
            "게임을 끄면 자동으로 다시 켜지니까 그때 다시 불러 주세요.")


def explain_error(raw: object) -> str:
    """Turn an exception / raw error text into what happened, why, and what to do — never the raw message."""
    text = f"{type(raw).__name__}: {raw}" if isinstance(raw, BaseException) else str(raw)
    log.warning("explaining error to user: %s", text[:500])
    vm = CONFIG.get("voice_model") or {}
    if vm.get("provider") in _LOCAL_PROVIDERS and not local_server_up(vm["provider"]):
        # 2026-12-02 00:20: the 9B server was off and the user heard 'custom didn't respond in time...' in English
        return (f"{vm.get('spoken') or '로컬 모델'} 서버가 꺼져 있어서 답을 못 받았어요. 서버를 켜거나, 설정에서 다른 "
                "음성 모델을 고르면 돼요.")
    for pattern, explanation in _ERROR_EXPLANATIONS:
        if re.search(pattern, text, re.I):
            return explanation
    if not service_up("http://127.0.0.1:8642/health"):
        return ("헤르메스 게이트웨이가 꺼져 있어서 연결이 안 돼요. 감시 프로그램이 자동으로 다시 켜니까 1분쯤 뒤에 "
                "다시 불러 주세요.")
    if not service_up("http://127.0.0.1:8080/v1/models") and "strata" in str(CONFIG.get("voice_model") or "strata"):
        return ("로컬 모델 스트라타가 꺼져 있어요. 스트라타 켜 줘 라고 말하면 켤게요. 켜지는 데 1분쯤 걸려요.")
    if re.search(r"connection|refused|reset|10054|10061|remote end", text, re.I):
        return "헤르메스와의 연결이 중간에 끊겼어요. 서비스가 재시작되는 중이었을 수 있어요. 다시 한 번 말해 주세요."
    return ("작업 중에 예상하지 못한 오류가 났어요. 자세한 내용은 로그에 남겨 뒀어요. 필요하면 상위 모델에게 넘겨서 "
            "원인을 확인해 볼까요?")


# also Hermes' plain-English provider failures (2026-12-02 00:19-00:20: both were read aloud as they were)
_ERRORISH = re.compile(r"^\s*(❌|⚠️?|error\b|exception\b|traceback\b|api call failed|provider said:|"
                       r"\w+ didn't respond in time|.{0,40}temporarily unavailable)", re.I)


def _echo_like(clause: str, S: str) -> bool:
    """A sentence the ASR heard a bit differently from ours ('있긴 한데' -> '있지만데'): close to some stretch
    of what we said (best window of about its length)."""
    c = norm(clause)
    if len(c) < 10:                      # short ones only when said word for word ('확인해 볼게요'), never fuzzily:
        return len(c) >= 6 and c in S    # 'Paseo 열어 줘' must not look like 'Paseo가 있긴…'
    best = 0.0
    for L in (len(c), len(c) + 2, len(c) + 4):     # never a shorter window: a shared name alone is not an echo
        for i in range(0, max(1, len(S) - L + 1)):
            r = difflib.SequenceMatcher(None, c, S[i:i + L]).ratio()
            if r > best:
                best = r
                if best >= 0.65:
                    return True
    return False


def remove_echo(heard: str, spoken: str, min_block: int = 8) -> str:
    """Remove the parts of a phrase that are our own recent speech coming back through the TV, wherever they
    sit, keeping the user's words around them. 03:06-03:08: 'PASIO라는 앱은 여전히 찾을 수 없네요 … 그거 맞아
    그거 맞아 …' (our sentence + the user) and the filler '확인해 볼게요. 잠깐만.' went to Hermes as the user's
    words - one even made it check the PC's status.
    1) whole sentences that resemble what we said go; 2) in the rest, a word goes when most of its letters are
    inside a stretch of 8+ letters that also appears, in order, in what we said (shorter ones are often the
    user reusing our words: "컴퓨터 상태 말고…", "Paseo 열어 줘")."""
    S = norm(spoken)
    if not heard.strip() or not S:
        return heard
    parts = [c for c in re.split(r"(?<=[.?!])\s+", heard.strip()) if c]
    clauses = [c for c in parts if not _echo_like(c, S)]
    if len(clauses) < len(parts):        # the phrase had our echo in it: a short tail of ours goes too ('잠깐만')
        clauses = [c for c in clauses if not (len(norm(c)) <= 5 and norm(c) and norm(c) in S)]
    words = " ".join(clauses).split()
    h_chars, owner = [], []
    for wi, w in enumerate(words):
        for ch in norm(w):
            h_chars.append(ch)
            owner.append(wi)
    H = "".join(h_chars)
    if len(H) < min_block:
        return " ".join(words)
    covered = [0] * len(words)
    for blk in difflib.SequenceMatcher(None, H, S, autojunk=False).get_matching_blocks():
        if blk.size >= min_block:
            for i in range(blk.a, blk.a + blk.size):
                covered[owner[i]] += 1
    return " ".join(w for wi, w in enumerate(words) if not norm(w) or covered[wi] < 0.5 * len(norm(w)))


def strip_echo(heard: str, spoken: str) -> str:
    """Drop a leading fragment that is the very END of what we just said, caught before the user's reply
    ('…말해 주세요 수영구 맛집 추천해줘' -> '수영구 맛집 추천해줘'). Words the user merely repeats from the
    middle of our sentence ('근처 추천 장소 찾아보라니까') are kept: only a suffix of our speech counts."""
    end = norm(spoken)[-40:]
    words = heard.split()
    cut = 0
    for i in range(1, min(len(words), 6) + 1):
        prefix = norm(" ".join(words[:i]))
        if len(prefix) < 3:
            continue
        # the echo tail is our LAST words: the prefix must sit at the end of what we said
        if end.endswith(prefix) or (len(prefix) >= 4 and prefix in end[-(len(prefix) + 4):]):
            cut = i
    return " ".join(words[cut:]) if cut else heard


def asks_question(text: str) -> bool:
    tail = (text or "").strip()[-60:]
    return tail.endswith("?") or bool(re.search(r"(까요|나요|할래요|주세요|알려주세요)[.!]?$", tail))


# PC 문제 = 기기·기능 이름 + 고장 말 (둘 다 있어야). 하는 방법을 묻는 PC 작업도 넣는다.
PC_TOPIC = re.compile(r"(소리|스피커|이어폰|헤드셋|헤드폰|마이크|와이파이|와이 ?파이|인터넷|네트워크|랜선|유선|블루투스|프린터|"
                      r"화면|모니터|해상도|키보드|마우스|USB|usb|드라이버|업데이트|윈도우|컴퓨터|컴|PC|피시|노트북|게임|앱|"
                      r"프로그램|설치|스팀|디스크|용량|저장 ?공간|시계|시간|알림|그래픽|공유 ?폴더|부팅|브라우저|크롬|엣지|시작 ?프로그램)")
PC_FAULT = re.compile(r"(안 ?(돼|되|된|나|나와|나오|켜|먹|잡|들려|열려|떠|붙|연결)|못 ?(들|했|해|찾|잡)|먹히지|꺼져|꺼지|끊|느려|느리|버벅|렉|튕|멈춰|멈추|먹통|오류|에러|"
                      r"깜빡|늦어|늦게|빨라|이상해|이상하|고장|꽉 ?차|가득|틀려|틀리|인식|시끄러|작아|커서|안 ?맞)")
PC_HOWTO = re.compile(r"(고쳐|해결|최신 ?(버전)?인지|깔고 ?싶|설치하(고|려)|설치 ?방법|정리하고 ?싶|정리해 ?줘|어떻게 (깔|설치|정리|바꾸|설정))")
GUIDE_DONE = re.compile(r"(됐어|됐다|된다|되네|돼요|됐네|됐습니다|해결|고쳐졌|나온다|나와요|잘 ?돼|이제 ?(돼|되|잘))")
GUIDE_NOT = re.compile(r"(안 ?(돼|되|나)|아직|여전히|그대로|똑같)")


US_MARKET = re.compile(r"(미국\s?증시|미국\s?주식|미국\s?증권|미장|뉴욕\s?증시|나스닥|다우\s?(존스|지수)?|s&p|에스\s?앤\s?피|"
                       r"필라델피아\s?반도체)", re.I)


def us_market_request(text: str) -> bool:
    """'미국 증시 브리핑 해 줘', '나스닥 어때', '미장 소식' (not '삼성전자 주가')."""
    return bool(US_MARKET.search((text or "").split("[")[0]))


def market_cmd() -> str:
    if CONFIG.get("market_cmd"):
        return CONFIG["market_cmd"]
    script = WORKSPACE / "us_market_briefing.py"
    if pc.IS_WIN:   # the interpreter Hermes' own cron uses for this script (it has Pillow)
        py = next(iter(sorted((HERMES_HOME / "tools").glob("python-3*-win32-x64/python.exe"), reverse=True)), None)
        return f'"{py or "python"}" "{script}" --voice'
    return f"/usr/bin/python3 {script} --voice"


def pc_trouble(text: str) -> bool:
    t = (text or "").split("[")[0]
    return bool(PC_TOPIC.search(t) and (PC_FAULT.search(t) or PC_HOWTO.search(t)))


def guide_solved(text: str) -> bool:
    """'오 이제 된다', '됐어 고마워' 같은 짧은 해결 보고 (안 돼·아직 같은 말이 섞이면 아니다)."""
    t = (text or "").split("[")[0].strip()
    return len(t) <= 40 and bool(GUIDE_DONE.search(t)) and not GUIDE_NOT.search(t)


def guide_failed(text: str) -> bool:
    """'아직 안 돼', '그대로야' 같은 짧은 '안 됐다' 보고."""
    t = (text or "").split("[")[0].strip()
    return len(t) <= 40 and bool(re.search(r"(안 ?(돼|되|나|나와)|그대로|똑같|여전히|안 ?고쳐)", t))


def guide_list() -> str:
    """Hermes 스킬 폴더의 PC 가이드 목록 '- 이름: 설명' (늘 있는 ask-claude-new-guide는 맨 끝)."""
    root, rows, last = Path(CONFIG.get("guide_dir") or ""), [], ""
    for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
        try:
            head = f.read_text(encoding="utf-8")[:1500]
        except OSError:
            continue
        plat = re.search(r"^platforms:\s*\[?([^\]\n]*)", head, re.M)   # shared folder: skip the other OS's guides
        if plat and plat.group(1).strip():
            names = {x.strip().strip("'\"").lower() for x in plat.group(1).split(",")}
            if ("windows" if pc.IS_WIN else "linux") not in names:
                continue
        n = re.search(r"^name:\s*(\S+)", head, re.M)
        d = re.search(r"^description:\s*(.+)$", head, re.M)
        line = f"- {n.group(1) if n else f.parent.name}: {d.group(1).strip() if d else ''}"
        if f.parent.name == "ask-claude-new-guide":
            last = line
        else:
            rows.append(line)
    return "\n".join(rows[-40:] + ([last] if last else []))


def _guide_files():
    """(SKILL.md path, its text) for the guides of this OS in the shared guide folder."""
    root = Path(CONFIG.get("guide_dir") or "")
    for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        plat = re.search(r"^platforms:\s*\[?([^\]\n]*)", text[:1500], re.M)
        if plat and plat.group(1).strip():
            names = {x.strip().strip("'\"").lower() for x in plat.group(1).split(",")}
            if ("windows" if pc.IS_WIN else "linux") not in names:
                continue
        yield f, text


def task_guides(request: str, limit: int = 2) -> list[tuple[str, str]]:
    """Guides written in advance for jobs the 9B can't do well on its own (2026-11-22): a guide whose
    'triggers:' regex matches the request is handed over whole, so the 9B follows it without having to find
    and open it first (one tool call = one more prompt read). [(name, body)]"""
    head, out = (request or "").split("[")[0], []
    for f, text in _guide_files():
        m = re.search(r"^triggers:\s*(.+)$", text[:1500], re.M)
        if not m:
            continue
        try:
            if not re.search(m.group(1).strip().strip("'\""), head, re.I):
                continue
        except re.error as e:
            log.warning("guide %s: bad triggers: %s", f.parent.name, e)
            continue
        body = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S).strip()
        out.append((f.parent.name, body[:CONFIG.get("task_guide_max_chars", 2000)]))
        if len(out) >= limit:
            break
    return out


def guide_cli(*args: str) -> str:
    """new-model의 guide_server.py를 명령으로 부른다(--pending / --result). 실패하면 빈 문자열."""
    py, srv = CONFIG.get("guide_python"), CONFIG.get("guide_server")
    if not (py and srv and Path(py).exists() and Path(srv).exists()):
        return ""
    try:
        r = subprocess.run([py, "-X", "utf8", srv, *args], capture_output=True, text=True, encoding="utf-8",
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (r.stdout or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("guide_server %s failed: %s", args[:1], e)
        return ""
