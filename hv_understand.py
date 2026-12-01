"""Reading what the user said: approvals, volume/voice/memory/model commands, quick PC commands, tidying, stop / correction / TV / barge-in intents.
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
"""
from __future__ import annotations

import socket

from hv_config import *  # noqa: F401,F403
from hv_state import *  # noqa: F401,F403
from hv_audio import *  # noqa: F401,F403
from hv_asr import *  # noqa: F401,F403
from hv_asr import _VOCAB_ONLY  # noqa: F401
from hv_tts import *  # noqa: F401,F403
from hv_tts import _speech_cache  # noqa: F401

_APPROVAL_KIND_KO = [
    (r"-e/-c|script execution", "짧은 프로그램 코드를 바로 실행하려고"),
    (r"delete|remove|rm\b|del\b", "파일을 지우는 명령을 실행하려고"),
    (r"registry|reg\b", "레지스트리를 바꾸는 명령을 실행하려고"),
    (r"install|pip|npm|winget|choco", "프로그램을 설치하는 명령을 실행하려고"),
    (r"shutdown|restart|reboot|stop-computer", "컴퓨터를 끄거나 다시 켜는 명령을 실행하려고"),
    (r"kill|taskkill|stop-process", "실행 중인 프로그램을 강제로 끄려고"),
    (r"curl|wget|invoke-webrequest|download", "인터넷에서 무언가를 내려받으려고"),
]


def approval_kind_ko(desc: str, command: str) -> str:
    text = f"{desc} {command}".lower()
    for pattern, ko in _APPROVAL_KIND_KO:
        if re.search(pattern, text):
            return ko
    return "주의가 필요한 명령을 실행하려고"


_APPROVE_NO = re.compile(r"(아니|아뇨|싫|하지\s?마|말고|안\s?돼|안\s?되|취소|거부|거절|그만|멈춰|중지|노노|\bno\b|nope)", re.I)
_APPROVE_WHY = re.compile(r"(뭐\s?(한다고|하는|하려|할|야|냐|데)|왜|무슨|어떤|뭔데|먼저\s?(얘기|말|설명)|설명|이유)")
_APPROVE_YES = re.compile(r"(승인|실행\s?해|실행해|실행\s?시켜|실행|해\s?줘|해\s?봐|진행|허락|응|어\s?해|네|예|그래|좋아|오케이|ok|"
                          r"okay|yes|돼|괜찮아|알았어|그렇게\s?해)", re.I)


_APPROVE_YES_CLEAR = re.compile(r"(승인|실행\s?해|실행해|실행\s?시켜|해\s?줘|진행\s?해|허락|그래\s?해|그렇게\s?해|오케이|ok)", re.I)


def approval_intent(text: str, clear_only: bool = False) -> str:
    """'yes' | 'no' | 'why' | '' for an answer to '실행할까요?'. Negation wins, then a question, then a yes.
    clear_only: the phrase failed the voice check (maybe the TV), so a bare '네'/'예'/'응' does not approve."""
    t = clean_utterance(fix_asr(text or "")) if text else ""
    if not norm(t):
        return ""
    if _APPROVE_NO.search(t):
        return "no"
    if _APPROVE_WHY.search(t):
        return "why"
    return "yes" if (_APPROVE_YES_CLEAR if clear_only else _APPROVE_YES).search(t) else ""


def apply_volume(pcm: np.ndarray, volume: float) -> np.ndarray:
    """Scale int16 audio; above 100 % a soft limiter (tanh knee) avoids harsh clipping."""
    if abs(volume - 1.0) < 1e-3:
        return pcm
    x = pcm.astype(np.float32) / 32768.0 * volume
    if volume > 1.0:
        knee = 0.8
        over = np.abs(x) > knee
        x[over] = np.sign(x[over]) * (knee + (1 - knee) * np.tanh((np.abs(x[over]) - knee) / (1 - knee)))
    return (np.clip(x, -1, 1) * 32767).astype(np.int16)


def config_mtime() -> float:
    try:
        return (APP_DIR / "config.json").stat().st_mtime
    except OSError:
        return 0.0


def reload_config() -> set[str]:
    """Re-read config.json (written by the settings panel) into CONFIG; returns the keys that changed."""
    try:
        data = json.loads((APP_DIR / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    new = {**DEFAULTS, **data}
    changed = {k for k, v in new.items() if CONFIG.get(k) != v}
    CONFIG.update(new)
    if changed & {"tts_engine", "supertonic_voice", "tts_voice", "supertonic_steps", "supertonic_speed",
                  "greetings", "no_speech_prompt", "not_understood_prompt"}:
        _speech_cache.clear()                                     # fixed prompts re-render in the new voice
        threading.Thread(target=warm_prompts, daemon=True).start()
    if changed:
        log.info("config reloaded: %s", ", ".join(sorted(changed)))
    return changed


def save_settings(**values) -> None:
    """Persist user-changed settings to config.json (merged) and apply them now."""
    path = APP_DIR / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.update(values)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    CONFIG.update(values)


VOL_MIN, VOL_MAX, VOL_STEP = 0.1, 2.0, 0.2
MAX_ECHO_GAIN = 0.4                 # learned echo level never exceeds this (see learn_echo)
_VOL_WORD = re.compile(r"(볼륨|음량|소리|목소리)")
_SYSTEM_VOL = re.compile(r"(컴퓨터|피씨|PC|pc|시스템|윈도우|전체|스피커|유튜브|음악|노래|영상)")
_KO_NUM = {"십": 10, "이십": 20, "삼십": 30, "사십": 40, "오십": 50, "육십": 60, "칠십": 70, "팔십": 80,
           "구십": 90, "백": 100, "백오십": 150, "이백": 200}


def volume_command(text: str, in_context: bool = False) -> tuple[str, float | None] | None:
    """Parse a spoken command for the assistant's own voice volume.
    Returns (action, value): ("set", v) | ("report", None); None if it is not such a command
    (system / media volume requests go to Hermes instead). ``in_context``: a volume command was
    just handled, so follow-ups like "아니 육십 퍼센트로" or "조금만 더" count without the word 볼륨."""
    t = text.replace(" ", "")
    if _SYSTEM_VOL.search(t):
        return None
    follow_up = in_context and re.search(r"(퍼센트|프로|%|\d|더|덜|조금|좀|많이|크게|작게|올려|내려|키워|줄여)", t)
    if not (_VOL_WORD.search(t) or follow_up):
        return None
    cur = CONFIG["tts_volume"]
    m = re.search(r"(\d{1,3})(퍼센트|%|프로)?", t) or None
    if m:
        return "set", int(m.group(1)) / 100
    for word, n in sorted(_KO_NUM.items(), key=lambda kv: -len(kv[0])):
        if re.search(word + r"(퍼센트|프로)", t):
            return "set", n / 100
    if re.search(r"(최대|제일크게|가장크게|끝까지)", t):
        return "set", VOL_MAX
    if re.search(r"(최소|제일작게|가장작게)", t):
        return "set", VOL_MIN
    if re.search(r"(기본|원래|보통|초기화|리셋)", t):
        return "set", 1.0
    big = 2 if re.search(r"(많이|확|더많이|훨씬)", t) else 1
    if re.search(r"덜(줄|작|낮|내)", t):                      # "덜 줄여" = reduce less -> a bit louder
        return "set", cur + VOL_STEP / 2
    if re.search(r"덜(키|크|올|높)", t):                      # "덜 키워" = a bit quieter
        return "set", cur - VOL_STEP / 2
    if re.search(r"(올려|키워|크게|높여|업|키우)", t):
        return "set", cur + VOL_STEP * big
    if re.search(r"(내려|줄여|작게|낮춰|다운|줄이)", t):
        return "set", cur - VOL_STEP * big
    if re.search(r"(몇|얼마|어느정도|지금)", t):
        return "report", None
    return None


_VOICE_WORD = re.compile(r"(목소리|보이스|음성|성우)")
_VOLUME_HINT = re.compile(r"(볼륨|음량|크게|작게|키워|줄여|올려|내려|높여|낮춰|퍼센트|%|프로)")


def voice_command(text: str, awaiting_choice: bool = False) -> tuple[str, str | None] | None:
    """Spoken voice selection: ("set", name) | ("tour", "all"|"female"|"male") | ("report", None) | None."""
    t = text.replace(" ", "")
    if _VOLUME_HINT.search(t):
        return None                                           # "목소리 크게" is a volume command
    if re.search(r"(인식|등록|구별|알아듣|알아들)", t):
        return None                                           # about recognising the USER's voice, not ours
    name = next((n for n in VOICES if n in t), None)
    if name and (awaiting_choice or _VOICE_WORD.search(t) or
                 re.search(r"(바꿔|변경|으로|로해|로할|골라|선택|할래|로가|로부탁)", t)):
        return "set", name
    if not _VOICE_WORD.search(t):
        return None
    if re.search(r"(누구|뭐야|지금|현재|이름이|무슨목소리)", t) and not re.search(r"(바꿔|들려|있어|골라)", t):
        return "report", None
    if re.search(r"(남자|남성)", t):
        return "tour", "male"
    if re.search(r"(여자|여성)", t):
        return "tour", "female"
    if re.search(r"(뭐|어떤|종류|목록|샘플|들려|소개|골라|고를|선택|있어|바꿔|바꾸|변경|다른)", t):
        return "tour", "all"
    return None


_KO_SMALL = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "열": 10, "삼십": 30, "십": 10,
             "이십": 20, "사십": 40, "오십": 50, "육십": 60}


def memory_command(text: str) -> tuple[str, int | None] | None:
    """('reset', None) for '새 대화 시작해' / '다 잊어버려'; ('set', minutes) for '대화 기억 시간 하루로'."""
    t = text.replace(" ", "")
    if re.search(r"(새대화|새로운대화|새로시작|처음부터다시|다잊어|잊어버려|대화초기화|기억(을)?지워|대화리셋)", t):
        return "reset", None
    # "이거 계속 기억해줘" is a fact for Hermes' memory, not this setting: require 대화 / 기억 시간
    if not re.search(r"(대화|기억시간|기억기간|기억하는시간)", t) or \
            not re.search(r"(시간|동안|유지|기억해|기억하지|기억안|하루|일주일|계속|분|무제한|영원)", t):
        return None
    if re.search(r"(기억하지마|기억안|매번새|끄|꺼)", t):
        return "set", 0
    if re.search(r"(계속|무제한|영원|항상|평생)", t):
        return "set", -1
    if "일주일" in t:
        return "set", 7 * 1440
    if "하루" in t:
        return "set", 1440
    if "반나절" in t:
        return "set", 360
    m = re.search(r"(\d+)(분|시간|일)", t) or next(
        (re.search(f"({w})(분|시간|일)", t) for w in sorted(_KO_SMALL, key=len, reverse=True)
         if re.search(f"{w}(분|시간|일)", t)), None)
    if not m:
        return None
    n = int(m.group(1)) if m.group(1).isdigit() else _KO_SMALL[m.group(1)]
    return "set", n * {"분": 1, "시간": 60, "일": 1440}[m.group(2)]


def speaker_command(text: str) -> str | None:
    """'내 목소리 등록해줘' -> enroll | '목소리 등록 지워줘' -> reset | '목소리 구별 꺼줘/켜줘' -> off/on."""
    t = text.replace(" ", "")
    if not re.search(r"(내목소리|제목소리|목소리등록|목소리구별|목소리인식|화자|내음성|제음성|음성인식|음성등록|"
                     r"목소리를?알아|음성을?알아)", t):
        return None
    if re.search(r"(지워|삭제|초기화|없애|리셋)", t):
        return "reset"
    # '내 음성 인식 안 되어 있냐?' / '내 목소리 등록돼 있어?' (04:34: answered with the voice tour, '저는 서연이에요')
    if re.search(r"(되어\s?있|돼\s?있|되있|됐어|됐냐|되나|되냐|있냐|있어\?|있나|맞아|하고\s?있|알아듣고|알아들어|"
                 r"상태|어떻게\s?돼)", t) and not re.search(r"(해줘|해주|다시해|새로)", t):
        return "status"
    if re.search(r"(구별|인식|화자)", t) and re.search(r"(꺼|끄|중지|그만|해제)", t):
        return "off"
    if re.search(r"(구별|인식|화자)", t) and re.search(r"(켜|다시)", t):
        return "on"
    if re.search(r"(등록|기억|학습|배워|익혀|알아들)", t):
        return "enroll"
    return None


_MODEL_PROVIDER = r"(클로드|앤트로픽|엔트로픽|코파일럿|깃허브|제미나이|제미니|재미나이|구글|스트라타|올라마|오라마)"
_MODEL_FAMILY = r"(오퍼스|오푸스|소네트|소넷|하이쿠|페이블|플래시|플래쉬|아르곤|젬마|제마|큐웬|퀜|큐엔|지피티|키미)"


# The voice models the user can pick by name (2026-12-02 00:39: '본사이로 하라고' was offered Claude 4.x models from
# Hermes' global list instead). The recognizer hears 본사이 as '본 사이로', '본사일로', '본사유', '본사에'.
_NOTE_9B = r"C:\Users\incho\Documents\claude code\new-model\conductor_train\coach_live.md"
_SUB = "claude-subscription-directsdk-experimental"
VOICE_CHOICES = [
    (r"(본\s?사[이일유에]|분재|본사이|bonsai)",
     {"provider": "bonsai", "model": "bonsai", "spoken": "로컬 본사이 27B", "tag": "bonsai", "guides": True}),
    (r"(지휘자|컨덕터|conductor|9\s?b|구\s?비)",
     {"provider": "conductor-9b", "model": "conductor-9b", "spoken": "로컬 지휘자 9B", "tag": "9b", "guides": True,
      "note_file": _NOTE_9B}),
    (r"(하이쿠|하이퀴|하이크|haiku)",
     {"provider": _SUB, "model": "claude-haiku-5-5[1m]", "spoken": "클로드 하이쿠 5.5", "tag": "haiku"}),
    (r"(소네트|소넷|솔리트|sonnet)",
     {"provider": _SUB, "model": "claude-sonnet-5-5[1m]", "spoken": "클로드 소네트 5.5", "tag": "sonnet"}),
    (r"(오퍼스|오푸스|opus)",
     {"provider": _SUB, "model": "claude-opus-5-5[1m]", "spoken": "클로드 오퍼스 5.5", "tag": "opus"}),
]
_NOT_MODEL_TALK = re.compile(r"(뉴스|소식|브리핑|정리|요약|검색|찾아|주가|주식|날씨|설명|회사|발표|출시)")


def voice_model_choice(text: str, awaiting: bool = False) -> dict | None:
    """'본사이로 바꿔', '하이쿠로 해' (or just '본사이로' while we wait for a pick) -> that voice model."""
    t = (text or "").lower()
    if _NOT_MODEL_TALK.search(t):
        return None
    hits = [m for pat, m in VOICE_CHOICES if re.search(pat, t)]
    if len(hits) != 1:
        return None
    switch = re.search(r"(바꿔|바꾸|변경|로\s?해|으로\s?해|로\s?하|으로\s?하|써\s?줘|쓰자|로\s?가|모델)", t)
    if not (awaiting or switch):
        return None
    if not awaiting and hits[0]["provider"] == "bonsai" and not re.search(r"(본\s?사이|bonsai|모델|바꿔)", t):
        return None                                   # '본사에 해' alone could be about a head office
    return dict(hits[0])


def model_command(text: str, awaiting: bool = False) -> tuple[str, str | None] | None:
    """Hermes model switch by voice (like Discord's /model): ("list"|"report", None) | ("set", spoken name).
    Hand-over phrases ('클로드한테 넘겨/맡겨') stay with the escalation flow."""
    t = text.replace(" ", "")
    if re.search(r"(넘겨|맡겨|에스컬|물어봐|시켜)", t):
        return None
    # 04:51 '구글 클라우드 AI잖아 내가 어플 설치까지' (about the Gemini APP) became a model switch, and '모델 바꾸라는
    # 게 아니라 어플을 열라고' read the model list out loud. Talk about an app, an explanation ('…잖아') or a
    # denial ('…가 아니라') is not a model command.
    if re.search(r"(앱|어플|프로그램|설치|열어|열라|실행|바탕화면|아이콘|창)", t):
        return None
    if re.search(r"잖아요?[.?!]*$", t) or (re.search(r"(아니라|아니고|말라|하지마)", t)
                                          and not re.search(r"(로바꿔|으로바꿔|로해|으로해)", t)):
        return None
    if len(norm(t)) > 40:            # a model name buried in a long ramble (TV mixed in) is not a command
        return None
    if _NOT_MODEL_TALK.search(t):    # '최근 엔트로픽 뉴스 브리핑해줘' while a pick was awaited (00:38:56)
        return None
    named = re.search(_MODEL_PROVIDER, t) or re.search(_MODEL_FAMILY, t)
    modelish = re.search(r"(모델|엔진|인공지능|ai|에이아이|두뇌)", t, re.I)
    asks_list = re.search(r"(목록|리스트|종류|뭐뭐|있어|있나|있니|골라|고를|선택|바꿀수)", t)
    if modelish and not named and not asks_list and re.search(r"(지금|현재|이름|너|니가|네가|무슨|뭐니|뭐야|뭐냐|누구)", t):
        return "report", None        # '너 모델 이름이 뭐니' (00:37): one line, not the whole list (00:38)
    if modelish and re.search(r"(뭐|뭘|어떤|목록|리스트|종류|있어|있나|알려|골라|선택)", t) and not named:
        return "list", None
    if named and (modelish or awaiting or re.search(r"(바꿔|바꾸|변경|교체|로해|으로해|로가|써줘|쓰자|쓸래|로돌려|으로돌려)", t)):
        return "set", text
    if modelish and re.search(r"(바꿔|바꾸|변경|교체)", t):
        return ("set", text) if re.search(r"(원래|기본|처음)", t) else ("list", None)
    return None


SWITCH_MODEL_PY = HERMES_HOME / "scripts" / "switch_model.py"
_LOCAL_PROVIDERS = {"strata", "ollama-local", "llamacpp", "conductor-9b", "bonsai"}


def voice_model_key() -> str:
    """'anthropic/claude-haiku-5-5', or 'default' (Hermes' own model). A Hermes conversation stores the model it
    started with and keeps it ahead of the request's, so a change of this key starts a new conversation."""
    vm = CONFIG.get("voice_model")
    return f"{vm['provider']}/{vm['model']}" if vm and vm.get("provider") and vm.get("model") else "default"


def voice_model_spoken() -> str:
    vm = CONFIG.get("voice_model")
    return (vm.get("spoken") or vm.get("model")) if vm else "헤르메스 기본 로컬 모델"


_provider_urls: dict = {"mtime": None, "urls": {}}


def local_server_up(provider: str) -> bool:
    """Is a local model provider's server listening? 2026-12-02 00:15-00:20: the 9B server (port 8082) was not
    running, and every request waited 120 s for nothing ('Hermes stalled', then 'custom didn't respond in time').
    True when unknown (not local, no address in Hermes' config, Hermes on another machine)."""
    if provider not in _LOCAL_PROVIDERS:
        return True
    from urllib.parse import urlparse
    if (urlparse(CONFIG["api_url"]).hostname or "") not in ("127.0.0.1", "localhost"):
        return True                                       # Hermes runs elsewhere: its localhost is not ours
    cfg = HERMES_HOME / "config.yaml"
    try:
        mtime = cfg.stat().st_mtime
        if _provider_urls["mtime"] != mtime:
            urls, cur = {}, None
            for line in cfg.read_text(encoding="utf-8").splitlines():
                m = re.match(r"^  ([\w.-]+):\s*$", line)
                if m:
                    cur = m.group(1)
                m = re.match(r"^    base_url:\s*[\"']?([^\"'\s]+)", line)
                if m and cur:
                    urls[cur] = m.group(1)
            _provider_urls.update(mtime=mtime, urls=urls)
    except OSError:
        return True
    url = _provider_urls["urls"].get(provider)
    if not url:
        return True
    u = urlparse(url)
    if u.hostname not in ("127.0.0.1", "localhost"):
        return True
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=0.5):
            return True
    except OSError:
        return False


_WEB_WORDS = re.compile(r"(뉴스|소식|브리핑|헤드라인|속보|검색|알아\s?봐|알아\s?봐\s?줘|최신|요즘\s?.{0,12}(어때|뭐|있어)|"
                        r"최근\s?.{0,12}(발표|출시|소식|동향|이슈|업데이트)|주가|시세|환율|코인|비트코인|증시|나스닥|코스피|"
                        r"맛집|근처|주변|가볼\s?만|경기\s?결과|스코어|순위|개봉|공연|가격|얼마야|리뷰|평점|"
                        r"찾아\s?(봐|줘|보|달))")
_LOCAL_TASK = re.compile(r"(파일|폴더|메모장|메모|프로그램|앱|창|탭|바탕화면|다운로드\s?폴더|문서\s?폴더|내\s?컴퓨터|피씨|PC)", re.I)


def needs_web(request: str) -> bool:
    """News, web search, prices, places: a local model summarises tens of thousands of characters of results
    badly (Bonsai 2026-12-02: '클레익스', 'IPO 로우드', '케이지우드 어크', '미지wen'). '파일 찾아줘' stays local."""
    t = (request or "").split("[")[0]
    if not _WEB_WORDS.search(t):
        return False
    return not (_LOCAL_TASK.search(t) and re.search(r"찾아", t) and not re.search(r"(뉴스|소식|검색)", t))


def model_ladder() -> list[dict] | None:
    """The step-up models from the voice model upward (Haiku -> Sonnet -> Opus), or None when step-up is off or
    the voice model is not on the ladder."""
    if not CONFIG.get("step_up_enabled"):
        return None
    vm, ladder = CONFIG.get("voice_model"), CONFIG.get("voice_model_ladder") or []
    if not vm:
        return None
    i = next((k for k, m in enumerate(ladder) if m["model"] == vm.get("model") and m["provider"] == vm.get("provider")),
             None)
    if i is None and vm.get("provider") in _LOCAL_PROVIDERS:
        # another local model picked in settings (Bonsai is the ladder's first rung; the 9B can be chosen instead):
        # it takes the local rung's place, the Claude rungs above stay
        cloud = [m for m in ladder if m["provider"] not in _LOCAL_PROVIDERS]
        return [vm] + cloud if cloud else None
    return ladder[i:] if i is not None and len(ladder) - i > 1 else None


_PUSHBACK = re.compile(r"(아니\s?그게|그게\s?아니|왜\s?안\s?(해|돼|되|했)|못\s?(알아|하|찾)|다시\s?(해|해봐|해\s?줘|찾아)|제대로|"
                       r"틀렸|안\s?되잖|안\s?했잖|못\s?했잖|엉뚱|이상한\s?(소리|거)|그거\s?아니)")


def is_pushback(text: str) -> bool:
    """'아니 그게 아니라', '왜 안 해', '다시 해 봐', '제대로 해': the last answer missed. Short remarks only - a long
    new request that happens to contain '다시' is a new request."""
    return len(norm(text)) <= 40 and bool(_PUSHBACK.search(text))


def brain_command(text: str) -> str | None:
    """'클라우드로 바꿔' -> 'cloud', '로컬로 바꿔 / 기본 모델로 돌려' -> 'local' (the voice conversation only)."""
    t = text.replace(" ", "")
    if not re.search(r"(바꿔|바꾸|변경|전환|써줘|쓰자|쓸래|로해|으로해|돌려|가자)", t):
        return None
    if re.search(r"(클라우드|cloud|온라인모델|api모델)", t, re.I):
        return "cloud"
    if re.search(r"(로컬|local|기본모델|원래모델|내컴퓨터모델|스트라타)", t, re.I) and not re.search(r"(올라마|오라마)", t):
        return "local"
    return None


_PROVIDER_WORDS = [("claude", "클로드"), ("anthropic", "클로드"), ("gemini", "제미나이"), ("google", "구글"),
                   ("copilot", "코파일럿"), ("openai", "오픈에이아이"), ("strata", "스트라타"), ("ollama", "올라마")]
_SPOKEN_MODEL_WORDS = {"sonnet": "소네트", "opus": "오퍼스", "haiku": "하이쿠", "fable": "페이블", "flash": "플래시",
                       "pro": "프로", "argon": "아르곤", "qwen": "큐웬", "gemma": "젬마"}


def spoken_model_name(cur: dict) -> str:
    """A name to say out loud. A provider Hermes has no Korean name for came out raw
    ('claude-subscription-directsdk-experimental의 sonnet'); make it '클로드 구독의 소네트'."""
    spoken = cur.get("spoken") or ""
    if not re.search(r"[a-z]+-[a-z]+-", spoken):
        return spoken
    prov = (cur.get("provider") or "").lower()
    name = next((ko for en, ko in _PROVIDER_WORDS if en in prov), prov.split("-")[0])
    if "subscription" in prov:
        name += " 구독"
    model = cur.get("model") or ""
    parts = [_SPOKEN_MODEL_WORDS.get(p, p) for p in re.split(r"[-_\s]+", model.lower()) if p]
    return f"{name}의 {' '.join(parts)}"


_HERMES_PY: Path | None = None       # a Hermes venv that can really import Hermes (found once, then reused)


def hermes_python(env: dict) -> Path | None:
    """The newest Hermes venv that can import hermes_cli. 'Newest' alone broke on 11-17: Hermes left a
    half-made environment (no hermes_cli, so switch_model.py died with ModuleNotFoundError and '모델 뭐야'
    got '목록을 가져오지 못했어요')."""
    global _HERMES_PY
    if _HERMES_PY is not None and _HERMES_PY.exists():
        return _HERMES_PY
    venvs = sorted((HERMES_HOME / "installs").glob(f"*/environments/*/{pc.VENV_PY_GLOB}"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for py in venvs:
        try:
            ok = subprocess.run([str(py), "-c", "import hermes_cli.inventory"], capture_output=True, timeout=60,
                                env=env, creationflags=NO_WINDOW).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if ok:
            _HERMES_PY = py
            log.info("switch_model: using Hermes venv %s", py.parent.parent.parent.name)
            return py
        log.warning("switch_model: skipping Hermes venv without hermes_cli: %s", py.parent.parent.parent.name)
    return None


def run_switch_model(*args: str, timeout: float = 120) -> dict | None:
    """switch_model.py runs in Hermes' own venv (it uses Hermes' provider catalog and config writer)."""
    global _HERMES_PY
    env = {**os.environ, "HERMES_HOME": str(HERMES_HOME), "PYTHONPATH": str(HERMES_HOME / "hermes-agent"),
           "PYTHONIOENCODING": "utf-8"}
    py = hermes_python(env)
    if py is None:
        log.error("switch_model: no Hermes venv can import hermes_cli")
        return None
    try:
        r = subprocess.run([str(py), str(SWITCH_MODEL_PY), *args], capture_output=True, timeout=timeout,
                           env=env, creationflags=NO_WINDOW)
        if r.returncode != 0 and b"ModuleNotFoundError" in r.stderr:      # that venv broke since: look again
            _HERMES_PY = None
            py = hermes_python(env)
            if py is not None:
                r = subprocess.run([str(py), str(SWITCH_MODEL_PY), *args], capture_output=True, timeout=timeout,
                                   env=env, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        log.error("switch_model %s timed out", args)
        return None
    out = r.stdout.decode("utf-8", "replace").strip().splitlines()
    log.info("switch_model %s -> rc %d %s", args, r.returncode, (out[-1] if out else r.stderr.decode("utf-8", "replace"))[:300])
    try:
        return json.loads(out[-1]) if out else None
    except ValueError:
        return None


def describe_models(data: dict) -> str:
    """Speakable summary of what Hermes can switch to (newest model per family, duplicates folded)."""
    parts = []
    for p in data["providers"]:
        if p["provider"] in ("copilot-acp", "llamacpp"):
            continue                                  # same models as 코파일럿 / 올라마
        names = list(dict.fromkeys(m["spoken"] for m in p["models"] if re.search(r"[가-힣]", m["spoken"])))
        if p["provider"] == "copilot":
            parts.append("깃허브 코파일럿으로도 클로드, 제미나이, 지피티 모델을 쓸 수 있어요")
            continue
        if names:
            label = p["name"]
            if not re.search(r"[가-힣]", label):          # 'Claude Subscription DirectSDK (Experimental)'
                label = spoken_model_name({"provider": p["provider"], "model": "", "spoken": "x-x-"}).rstrip("의 ")
            parts.append(f"{label}{'은' if has_batchim(label) else '는'} {', '.join(names[:5])}")
    return "고를 수 있는 모델은 " + ". ".join(parts) + "."


_END_WORD = re.compile(r"(그만|그만해|그만하자|꺼져|꺼|끝|끝내|종료|종료해|됐어|됐고|닥쳐|잘자|잘가|수고했어|대화종료|stop)"
                       r"(요|줘|라|라고)?$", re.I)
_END_FILLER = {"아", "야", "이제", "그냥", "좀", "제발", "헤르메스", "너", "빨리", "됐고", "다", "해", "요", "줘", "라고", "했지",
               "했잖아", "말고", "더", "이만", "오늘은", "그럼"}


_PROMISE = re.compile(r"(켜|열어|실행|찾아|틀어|검색|확인|띄워|재생|보여|알아|바꿔|설정|정리|만들어|보내)"
                      r"\s?(드릴게요|줄게요|볼게요|드리겠|보겠|할게요|하겠습니다|드릴께요|줄께요|볼께요)")
# 21:30 '오늘 주요 뉴스 좀 읽어보라니까' (and even '뉴스 읽어줘', '뉴스 들려줘') was dropped as 'not a request': the verbs
# 읽다/들려주다/말하다 were missing, and no general '…줘 / …봐 / …보라니까' ending was accepted.
_ACTION_REQ = re.compile(r"(켜|열어|실행|찾아|틀어|검색|확인|띄워|재생|보여|알아봐|알려|바꿔|설정|정리|만들어|보내|꺼|닫아|"
                         r"줄여|높여|올려|내려|해\s?줘|해\s?봐|할\s?수\s?있|읽어|들려|말해|브리핑|요약|설명|추천|번역|계산|"
                         r"적어|기억해|"
                         r"(?:줘|줄래|봐|보라니까|보라고|봐봐|달라니까|달라고|하라니까|하라고)요?\s*[.?!~]*\s*$)")


def is_promise(answer: str) -> bool:
    """An answer that only announces an action ('크롬을 켜드릴게요.') and is short enough to be nothing else."""
    return bool(answer) and len(answer) <= 80 and bool(_PROMISE.search(answer))


# 17:15-17:16: '지금 바로 견적 짜드리겠습니다… 최신 가격을 확인하겠습니다' / '네, 지금 바로 견적 짜고 있습니다' and the turn
# ended with no tool at all - three times, then the app went quiet. The LAST sentence is the tell, whatever was asked.
_PROMISE_END = re.compile(r"(드리겠습니다|드릴게요|드릴께요|하겠습니다|할게요|보겠습니다|볼게요|봐야겠(네요|어요|습니다)|"
                          r"(확인|검색|진행|작업|준비)\s?중(이에요|입니다|이에요)|(짜|찾|만들|정리하|알아보)고\s?있(습니다|어요)|"
                          r"잠시만\s?기다려\s?주세요)[.!…]*\s*$")


def ends_with_promise(answer: str) -> bool:
    """The answer stops on an announcement ('…견적 짜드리겠습니다.') instead of a result or a question."""
    a = (answer or "").strip()
    if not a or a.endswith("?"):
        return False
    last = re.split(r"(?<=[.!?])\s+", a)[-1]
    # '그 숫자만 알려주시면 판단해 드릴게요' waits for the USER (17:49: nudged twice by mistake and confused Hermes)
    if re.search(r"(시면|으시면|주시면|하시면|면\s|다면|거든|알려\s?주|말씀해\s?주)", last):
        return False
    # '다음부터는 그런 응답은 안 하게 할게요' is an apology about the future, not work left undone (19:44: nudged,
    # and Hermes made up a search to have something to show)
    if re.search(r"(다음부터|앞으로|이제부터|다음엔|다음에는|조심|주의)", last) or re.search(r"(죄송|미안)", a[:40]):
        return False
    return bool(_PROMISE_END.search(last))


def is_action_request(text: str) -> bool:
    return bool(_ACTION_REQ.search(text))


# ── tidy what the user said before it goes to Hermes (rules only: instant, and they never add or change content.
# An LLM rewrite took 9-10 s on the CPU and turned '유튜브 닫으라고' into '다들 유튜브를 닫으라고 해') ──
_FILLER_LEAD = re.compile(r"^(?:(?:어+|아+|음+|으음|흠|에이?|저기|저|야|자|막|뭐야|아이씨|아씨|어머|우와|와)[,.!?…~]*\s+)+")
_SWEAR = re.compile(r"(?:(?<![가-힣])(?:야\s+)?(?:이|이런|저)\s+)?(?:(?:멍청한|명청한|명초한|미친|개)\s*)?"
                    r"(?<![가-힣])(시발|씨발|ㅅㅂ|개새끼|새끼|병신|미친놈|비형신)(?:야|아)?(?![가-힣])[,.!?]*")
_FILLER_MID = re.compile(r"(?<=\s)(?:음+|으음|어+)(?=\s)\s*")
_NAG_MID = re.compile(r"\s*(몇\s?번을[^.?!]*?(얘기|말)하냐고|천\s?번은\s?(얘기|말)했다)")
_WORD_REPEAT = re.compile(r"(?<![\w가-힣])([가-힣A-Za-z][\w가-힣]*)(?:[,\s]+\1(?![\w가-힣]))+")   # not '1시 1시 반'
_PHRASE_REPEAT = re.compile(r"(?<![\w가-힣])((?:[가-힣A-Za-z][\w가-힣]*\s+){1,3}[가-힣A-Za-z][\w가-힣]*)(?:[,\s]+\1(?![\w가-힣]))+")
_NAG = re.compile(r"^(몇\s?번을.*(얘기|말)하냐고|천\s?번은\s?(얘기|말)했다|내가\s?(몇\s?번|분명히).*(말|얘기)했잖아)$")
_COMMAND_ENDINGS = [            # reported / nagging commands -> a plain request (at the end of a clause)
    (r"해\s?(?:달라고|달라니까|보라고|보라니까|라고|라니까)", "해 줘"),
    (r"하라고|하라니까", "해 줘"),
    (r"닫으라고|닫으라니까", "닫아 줘"),
    (r"멈추라고|멈추라니까", "멈춰 줘"),
    (r"끄라고|끄라니까", "꺼 줘"),
    (r"(켜|꺼|열어|닫아|틀어|찾아)라(?:고|니까)?", r"\1 줘"),
    (r"([가-힣]+?)\s?주라고", r"\1 줘"),
    (r"([가-힣]+?)\s?(?:달라고|달라니까|달라니깐)", r"\1 줘"),
    (r"([가-힣]+?)\s?보라고|([가-힣]+?)\s?보라니까", r"\1\2 줘"),
    (r"줘\s?봐", "줘"),
]
# The specific verbs may also be rewritten mid-clause ('유튜브 닫으라고 유튜브를 닫으라고' said twice in one
# breath); the generic '…달라고/보라고/주라고' only at the end ('알아달라 달라고 했잖아' must stay as it is).
_COMMAND_ENDINGS = [(re.compile(p + (r"(?=[.?!]*$|\s)" if i < 6 else r"(?=[.?!]*$)")), r)
                    for i, (p, r) in enumerate(_COMMAND_ENDINGS)]


def _drop_doubled(core: str) -> str:
    """'유튜브 닫아 줘 유튜브를 닫아 줘' (said twice in one breath) -> '유튜브를 닫아 줘' (the later half)."""
    words = core.split()
    best, cut = 0.0, None
    for i in range(1, len(words)):
        a, b = norm(" ".join(words[:i])), norm(" ".join(words[i:]))
        if len(a) < 3 or len(b) < 3 or abs(len(a) - len(b)) > 0.25 * max(len(a), len(b)):
            continue                                    # halves of about the same size only
        r = difflib.SequenceMatcher(None, a, b).ratio()
        if r >= 0.8 and r > best:
            best, cut = r, i
    return " ".join(words[cut:]) if cut else core


PC_HELPER = pc.pc_helper_command()[-1]
_QUICK_VERB_OPEN = r"(?:열어|켜|틀어|실행해|실행시켜|띄워)"
_QUICK_VERB_CLOSE = r"(?:닫아|꺼|종료해|끝내)"
_QUICK = re.compile(rf"^(?P<name>[가-힣A-Za-z0-9][가-힣A-Za-z0-9 ]{{0,18}}?)\s*(?:을|를)?\s*(?:좀\s*)?"
                    rf"(?P<verb>{_QUICK_VERB_OPEN}|{_QUICK_VERB_CLOSE})\s*(?:줘|주세요|줄래|봐|봐\s?줘)?[.?!\s]*$")
# anything more than 'open/close <app>' is Hermes' job (search terms, channels, latest video, settings ...)
_QUICK_NOT = re.compile(r"(에서|검색|최신|채널|영상|동영상|숏츠|쇼츠|노래|음악|뉴스|볼륨|소리|목소리|화면|컴퓨터|피씨|"
                        r"모니터|불|알림|와이파이|블루투스|이거|그거|저거|거기|다시|전부|모두|다|"
                        # '방금 켰던 앱을 꺼 줘' is not an app called '방금 켰던 앱' (11-24): which one is Hermes' job
                        r"방금|아까|켰던|열었던|틀었던|^(이|그|저)\s|창$|"
                        r"열고|켜고|틀고|닫고|끄고|하고|그리고|랑|및|,)")      # two things at once: Hermes


_YT_PREFIX = r"(?:(?:유튜브|유투브|youtube)\s*(?:에서|에)?\s*)?"
_YT_VERB = r"(?:좀\s*)?(?:열어|틀어|켜|재생해|재생|보여|들어가|가|띄워)\S*\s*(?:줘|주세요|줄래|봐)?[.?!\s]*$"
_YT_LATEST = re.compile(rf"^{_YT_PREFIX}(?P<name>[가-힣A-Za-z0-9@_.][가-힣A-Za-z0-9@_. ]{{0,24}}?)\s*"
                        rf"(?:유튜브\s*)?(?:채널\s*(?:의|에서|에|들어가서|가서|들어가|열고|열어서)?\s*)?"
                        rf"(?:(?:최신|최근|새로\s?올라온|새)\s*(?P<kind>동영상|영상|숏츠|쇼츠|숏폼)|(?P<kind2>숏츠|쇼츠))"
                        rf"\s*(?:을|를)?\s*{_YT_VERB}", re.I)
_YT_CHANNEL = re.compile(rf"^{_YT_PREFIX}(?P<name>[가-힣A-Za-z0-9@_.][가-힣A-Za-z0-9@_. ]{{0,24}}?)\s*"
                         rf"(?:유튜브\s*)?채널\s*(?:을|를|로|에)?\s*{_YT_VERB}", re.I)
# '연합뉴스 유튜브 틀어줘', '연합 뉴스 유튜브로 들어가 줘' (no word 채널): the channel, not the YouTube home page
_YT_NAMED = re.compile(rf"^(?P<name>[가-힣A-Za-z0-9@_.][가-힣A-Za-z0-9@_. ]{{0,24}}?)\s*(?:의\s*)?(?:유튜브|유투브|youtube)"
                       rf"\s*(?:로|에|를|을)?\s*{_YT_VERB}", re.I)
_FIX_TERM = re.compile(r"^(?P<a>[가-힣A-Za-z0-9]+?)(?:이|가)?\s*(?:,\s*)?아니(?:라|고)\s*,?\s*(?P<b>[가-힣A-Za-z0-9 ]+?)"
                       r"(?:이야|야|이라고|라고|요)?[.?!\s]*$")


def apply_term_fix(text: str, last: str) -> str | None:
    """Right after a request: '연암이 아니라 연합' -> the last request with 연암 replaced by 연합 (04:22: this went to
    Hermes as a new request, 83 s). None if it is not that shape or the word is not in the last request."""
    m = _FIX_TERM.match((text or "").strip())
    if not m or not last:
        return None
    a, b = m.group("a"), m.group("b").strip()
    if len(a) < 2 or a not in last or not b:
        return None
    return last.replace(a, b, 1)


_GAMES_ASK = re.compile(r"(깔린|깔려\s?있는|설치된|설치돼\s?있는|설치되어\s?있는|있는)\s*게임.*(뭐|뭘|알려|목록|있어|있나|몇)"
                        r"|게임\s*(목록|리스트)|무슨\s*게임.*(깔려|설치)")
_SIZE_ASK = re.compile(r"^(?P<name>[가-힣A-Za-z0-9 ]{2,24}?)\s*(?:의\s*)?(?:게임\s*)?(?:용량|크기|설치\s?용량)\s*(?:이|은|는|가)?\s*"
                       r"(?:얼마|몇|어느\s?정도|어떻게|알려)")


_DEICTIC = re.compile(r"^(여기|여기서|여기에서|거기|거기서|이|그|저|이\s?채널|그\s?채널|이\s?채널에서|그\s?채널에서|"
                      r"이거|그거|현재|지금|방금|이\s?유튜버|그\s?유튜버)$")
_NOT_A_NAME = re.compile(r"(동영상|영상|없어|있어|안\s?돼|안\s?되|라고|해서|인데|는데|했는데|틀어|재생)")
_PLAYPAUSE = re.compile(r"(재생\s?(을|이)?\s?(눌러|좀\s?눌러|해\s?줘|시켜|안\s?(돼|되))|일시\s?정지|영상\s?(멈춰|정지|다시\s?틀어)|"
                        r"(일시\s?정지|재생)\s?(풀어|해제))")


def press_media_play_pause() -> None:
    """The keyboard's play/pause media key: the browser playing the video toggles it (19:08 '재생을 눌러줘야지':
    Hermes said it could not press play)."""
    pc.media_key("playpause")                             # VK_MEDIA_PLAY_PAUSE / playerctl play-pause


def quick_pc_command(text: str) -> tuple[str, str] | None:
    """'유튜브 틀어줘' / '메모장 열어 줘' / '크롬 꺼 줘' -> ('open'|'close', name): the app runs pc_helper itself.
    Hermes took 5-60 s just to decide to call this one command (re-reading its 30k-token conversation).
    '위폴 채널 열어줘' -> ('channel', '위폴'), '위폴 최신 동영상 틀어줘' -> ('latest', '위폴') (04:13: Hermes took 86 s:
    a web search for the address, then a second pass over 5k tokens of results)."""
    t = (text or "").strip()
    if _PLAYPAUSE.search(t) and len(norm(t)) <= 24:
        return "playpause", ""
    # '여기 컴퓨터에 깔린 게임이 뭐가 있어' / '크림슨 데저트 용량이 얼마야': read from this PC every time (05:24 Hermes
    # answered from its earlier reply instead, with the old misreading '크림데저트')
    if _GAMES_ASK.search(t):
        return "games", ""
    m = _SIZE_ASK.match(t)
    if m and not re.search(r"(디스크|드라이브|컴퓨터|메모리|램|하드|ssd)", m.group("name"), re.I):
        # '존 보이드는 용량이' (05:27): the topic particle is not part of the name
        return "size", re.sub(r"(?<=[가-힣])(은|는|이|가|의)$", "", m.group("name").strip())
    m = _YT_LATEST.match(t)
    if m and len(m.group("name").split()) <= 3:
        kind = m.group("kind") or m.group("kind2") or ""
        return ("shorts" if re.search(r"숏|쇼츠", kind) else "latest"), m.group("name").strip()
    m = _YT_CHANNEL.match(t)
    if m and len(m.group("name").split()) <= 3:
        return "channel", m.group("name").strip()
    m = _YT_NAMED.match(t)          # channel names may contain 뉴스/음악 ('연합뉴스'): a narrower exclusion list
    if m and len(m.group("name").split()) <= 3 and \
            not re.search(r"(에서|검색|영상|동영상|숏츠|쇼츠|이거|그거|저거|거기|다시|열고|켜고|그리고|,)", m.group("name")) \
            and m.group("name").strip() not in ("음악", "노래", "뉴스", "영상", "동영상", "게임", "먹방"):
        return "channel", m.group("name").strip()
    m = _QUICK.match(t)
    if not m:
        return None
    name = re.sub(r"\s+", " ", m.group("name")).strip()
    if not name or len(name.split()) > 3 or _QUICK_NOT.search(name):
        return None
    # '한번 확인해보고 열어줘' is not an app called '한번 확인해보고' (04:50): no verb forms or filler in a name
    if re.search(r"(한번|확인|해보|해서|그냥|지금|이제|빨리|좀)", name) or \
            any(re.search(r"(고|서|면|는데|해|하는|하자)$", w) for w in name.split()):
        return None
    return ("close" if re.fullmatch(_QUICK_VERB_CLOSE, m.group("verb")) else "open"), name


def isolate_command(text: str) -> tuple[str, str] | None:
    """'메모장 열어줘. 아까 이거 얼마? 뭐라고?' (04:17: the TV kept talking after the user, and the speaker check kept
    all 9.9 s) -> ('메모장 열어줘.', '아까 이거 얼마? 뭐라고?'). One clause is a whole app command and no other clause
    asks for anything: the rest is background, not part of the request. None = use the whole text."""
    clauses = [c.strip() for c in re.split(r"(?<=[.?!])\s+", (text or "").strip()) if c.strip()]
    if len(clauses) < 2:
        return None
    hits = [i for i, c in enumerate(clauses) if quick_pc_command(c)]
    if len(hits) != 1:
        return None
    others = [c for i, c in enumerate(clauses) if i != hits[0]]
    if any(_CORRECTION_ACTION.search(c) for c in others):    # '메모장 열어줘. 그리고 크롬도 켜 줘' is two requests
        return None
    if any(re.search(r"(왜|잖아|네가|너가|니가)", c) for c in others):   # said to us ('제미나이가 왜 없어?'), not TV
        return None
    return clauses[hits[0]], " ".join(others)


AGENT_LOG = HERMES_HOME / "logs" / "agent.log"
_API_IN = re.compile(r"API call #\d+: .*? in=(\d+)")


def hermes_context_tokens(session_id: str) -> int | None:
    """Size of the conversation as Hermes last sent it to the model ('[voice-…] … API call #3: … in=37522').
    The gateway API has no field for it (its session totals are cumulative), but agent.log records every call."""
    try:
        with open(AGENT_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    tag = f"[{session_id}]"
    for line in reversed(tail.splitlines()):
        if tag in line:
            m = _API_IN.search(line)
            if m:
                return int(m.group(1))
    return None


_STORE_KO = {"Steam": "스팀", "Epic Games": "에픽게임즈", "Xbox/Microsoft Store": "엑스박스", "기타": "그 밖에"}


def speak_game_list(out: str) -> str:
    """'설치된 게임 5개\n[Steam] Crimson Desert Enhanced(크림슨 데저트), …' -> one spoken sentence with the Korean
    names ('스팀에는 크림슨 데저트, 프로젝트 좀보이드, 림월드가 있고, 엑스박스에는 마인크래프트 두 가지가 있어요')."""
    total = re.search(r"설치된 게임 (\d+)개", out)
    parts = []
    for store, items in re.findall(r"^\[([^\]]+)\]\s*(.+)$", out, re.M):
        names = []
        for item in re.split(r",\s*(?![^()]*\))", items):
            ko = re.search(r"\(([^()]*[가-힣][^()]*)\)\s*$", item)
            names.append(ko.group(1) if ko else re.sub(r"\s*\([^)]*\)\s*$", "", item).strip())
        counted = []
        for n in dict.fromkeys(names):
            c = names.count(n)
            counted.append(f"{n} {ko_normalize.native(c)} 가지" if c > 1 else n)
        parts.append(f"{_STORE_KO.get(store, store)}에는 {', '.join(counted)}")
    if not parts:
        return speakable(out.splitlines()[-1] if out else "") or "게임 목록을 가져오지 못했어요."
    head = f"설치된 게임은 {total.group(1)}개예요. " if total else ""
    return head + "가 있고, ".join(parts) + "가 있어요."


def run_pc_helper(mode: str, name: str, timeout: int = 60) -> tuple[bool, str]:
    args = [*pc.pc_helper_command(), "-Mode", mode]
    if name:                                             # 'games' takes no name; an empty -Name is a parse error
        args += ["-Name", name]
    res = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    out = res.stdout.decode("utf-8", "replace").strip()
    return res.returncode == 0, out


TIDY_MARK = "정리:"
# 05:20: '사용자가 컴퓨터에 설치된 게임 목록을 알려달라고 했습니다. 메모리 규칙 2에 따라 .ps1을 games 모드로 호출해야
# 합니다.' was read aloud - the model's plan, not an answer.
_PLAN_TALK = re.compile(r"^\s*사용자(가|는|께서)\s.*(했습니다|물어봤습니다|물었습니다|요청했습니다|원합니다|원하고 있습니다)[.]?\s*$"
                        r"|메모리\s?(규칙|지침)|(규칙|지침)\s?\d+\s?(에\s?따라|대로)|(\.ps1|모드로\s?호출|도구를\s?(호출|사용)해야)"
                        # 05:27: '음성 앱 메모에서 pchelper가 … 실패한 걸 보면 … 찾아야 합니다', '… 다시 확인해야 합니다'
                        r"|음성\s?앱\s?메모|pc_?helper|pchelper|피씨\s?헬퍼"
                        r"|(확인|검색|조회|호출|실행|찾아|찾)(해)?야\s?(합니다|해요|겠습니다|겠어요|한다)")


def drop_plan_talk(text: str) -> str:
    """The answer without Hermes' thinking-out-loud sentences (for the chat bubble; speech skips them one by one)."""
    parts = re.split(r"(?<=[.?!])\s+", text)
    return " ".join(p for p in parts if not _PLAN_TALK.search(p)).strip()

_CORRECTION = re.compile(r"[,\s]+(?:아\s+|어\s+)?(?:아니다|아니야|아니고|아니|말고)[,.\s]+")
_CORRECTION_ACTION = re.compile(r"(열어|켜|틀어|찾아|검색|알려|보여|띄워|재생|닫아|꺼|바꿔|들어가|보내|적어|써|해\s?줘|줘)")


def _apply_correction(core: str) -> str:
    """'메모장 아니 유튜브 틀어줘' -> '유튜브 틀어줘', '메모장 열어줘 아니다 유튜브 열어줘' -> '유튜브 열어줘'.
    Only when the part after the correction is a whole request (has its own verb) and what it replaces is short
    or a whole request too; '지수한테 보내 줘 아니다 수진이한테' is left for Hermes (the verb is in the first part)."""
    parts = _CORRECTION.split(" " + core)
    if len(parts) < 2:
        return core
    left, right = parts[-2].strip(), parts[-1].strip()
    if not left or not _CORRECTION_ACTION.search(right):
        return core
    if len(left.split()) <= 3 or _CORRECTION_ACTION.search(left):
        return right
    return core


def clean_utterance(text: str) -> str:
    """'어 뭐야 뉴스 정리해 달라고.' -> '뉴스 정리해 줘.'  Removes fillers, swearing, repeats and nagging,
    turns reported commands into plain requests. Never adds words; returns the original if nothing is left."""
    clauses = [c.strip() for c in re.split(r"(?<=[.?!])\s+", text.strip()) if c.strip()]
    out: list[str] = []
    for c in clauses:
        c = _SWEAR.sub("", c)
        c = _NAG_MID.sub("", c)
        c = _FILLER_LEAD.sub("", c).strip()
        c = _FILLER_MID.sub("", c)
        c = _PHRASE_REPEAT.sub(r"\1", c)                   # '알려 달라고 알려 달라고' -> once
        c = _WORD_REPEAT.sub(r"\1", c)
        core = c.rstrip(".?!… ")
        if not core or _NAG.match(core):
            continue
        end = c[len(core):].strip() or ""
        for pat, rep in _COMMAND_ENDINGS:
            core = pat.sub(rep, core)
        core = _apply_correction(core)
        core = _drop_doubled(core)
        n = norm(core)
        if len(n) <= 1 and len(clauses) > 1:          # a lone '아.' / '응.' between real clauses
            continue
        # the same thing said twice ('유튜브 닫아 줘. 유튜브를 닫아 줘.'): keep the later, usually clearer one
        if out and difflib.SequenceMatcher(None, norm(out[-1]), n).ratio() >= 0.8:
            out.pop()
        out.append(core + (end if end in (".", "?", "!") else ("?" if end.startswith("?") else ".")))
    out = _drop_junk_clauses(out)
    cleaned = re.sub(r"\s{2,}", " ", " ".join(out)).strip()
    return cleaned if len(norm(cleaned)) >= 2 else text


_DANGLING = re.compile(r"\s+(?:더|저|그|좀|아|어|음|네)[.?!]?$")
_POLITE_END = re.compile(r"(요|습니다|니다|세요|죠|까요)[.?!]?$")
_REQUEST = re.compile(r"(줘|주세요|해\s?줘|해\s?봐|알려|켜|꺼|열어|닫아|틀어|찾아|바꿔|들어가)")


def _drop_junk_clauses(clauses: list[str]) -> list[str]:
    """Meaningless pieces the ASR wrote down with the request (01:5x-02:5x logs): the vocabulary on its own
    ('메모장은 헤르메스 오퍼스'), a dangling syllable ('…필요해요? 더'), and - only at the start or end - a polite
    non-request line when the user talks to Hermes in banmal (TV: '가수 더 필요해요?')."""
    kept = [c for c in clauses if not _VOCAB_ONLY.match(c)]
    kept = [_DANGLING.sub(lambda m: "." if m.group(0).strip()[-1:] not in ".?!" else m.group(0).strip()[-1:], c)
            if len(norm(c)) > 3 else c for c in kept]
    kept = [c for c in kept if len(norm(c)) > 1 or len(kept) == 1]
    banmal = [c for c in kept if not _POLITE_END.search(c)]
    if len(kept) >= 2 and banmal and any(_REQUEST.search(c) or c.endswith("?") or "잖아" in c for c in banmal):
        while len(kept) >= 2 and _POLITE_END.search(kept[-1]) and not _REQUEST.search(kept[-1]):
            kept.pop()
        while len(kept) >= 2 and _POLITE_END.search(kept[0]) and not _REQUEST.search(kept[0]):
            kept.pop(0)
    return kept or clauses


_CONTINUE = re.compile(r"(계속|이어서|마저|나머지|그\s?다음|다음\s?거|더\s?(말해|알려|들려|얘기|해\s?봐)|끊지\s?말고)")
_DETAIL = re.compile(r"(자세히|자세하게|구체적|상세|더\s?길게|풀어서)")


def followup_kind(text: str) -> str | None:
    """'계속 하라고 좀', '끊지 말고 계속 해' -> 'continue'; '더 자세히 해' -> 'detail'; a new request -> None.
    Only short remarks count: '계속' inside a longer, different request is that request."""
    if len(norm(text)) > 20:
        return None
    if _DETAIL.search(text):
        return "detail"
    if _CONTINUE.search(text):
        return "continue"
    return None


def is_more_command(text: str) -> bool:
    """'계속', '계속해 줘', '더 말해 봐', '나머지도 알려 줘', '응 계속' -> read the rest of a long answer."""
    t = re.sub(r"[^\w가-힣]", "", text)
    return bool(re.fullmatch(r"(응|네|어|그래)?(계속|계속해|더|나머지|그다음|다음|마저)(도)?(말해|알려|들려|읽어|해|얘기해)?"
                             r"(줘|봐|주세요|줄래)?(요)?", t))


def is_end_command(text: str) -> bool:
    """'그만', '꺼져', '아 그냥 꺼져', '이제 됐어 종료해' -> end the conversation (Hermes never sees it)."""
    if norm(text) in {norm(w) for w in CONFIG["stop_words"]}:
        return True
    words = re.sub(r"[.,!?~…]+", " ", text).split()
    return bool(words) and any(_END_WORD.match(w) for w in words) and \
        all(_END_WORD.match(w) or w in _END_FILLER for w in words)


def is_restart_command(text: str) -> bool:
    """'앱 재시작해 줘' / '헤르메스 보이스 다시 시작해' — this app only (PC / gateway restarts go to Hermes)."""
    t = text.replace(" ", "").lower()
    # ASR often hears 재시작 as 제시작 / 재 시작
    return bool(re.search(r"(재시작|제시작|재기동|다시시작|리스타트|restart|껐다켜|껐다가켜|재실행|제실행|다시실행|다시켜)", t)
                and re.search(r"(앱|어플|보이스|음성|헤르메스|프로그램|너)", t)
                and not re.search(r"(컴퓨터|피씨|pc|윈도우|게이트웨이|스트라타|서버|디스코드)", t))


def restart_app() -> None:
    """Start the new instance first (it waits for our single-instance mutex), then exit."""
    env = {**os.environ, "HERMES_VOICE_RESTART": "1"}
    args = [str(pc.venv_python(gui=True)), str(APP_DIR / "hermes_voice.py"), *sys.argv[1:]]
    try:
        pc.spawn_detached(args, cwd=str(APP_DIR), env=env)
    except OSError:
        log.exception("restart: could not start the new instance")
    log.info("restarting app")
    os._exit(0)




_NEGATIVE = re.compile(r"(아니|아뇨|싫|하지\s?마|말고|안\s?돼|안\s?되|노노|취소|그만|멈춰|중지|왜|뭔|무슨|잠깐|"
                       r"기다려|보류|거절|nope|\bno\b)", re.I)
_AFFIRMATIVE = re.compile(r"^(응|어|네|예|그래|좋아|좋습니다|오케이|ok|okay|yes|진행|승인|실행|해)", re.I)


def is_yes(text: str) -> bool:
    """Strict approval: a short, clearly affirmative answer with no negation/complaint in it."""
    if not text or _NEGATIVE.search(text):
        return False
    t = norm(text)
    return bool(_AFFIRMATIVE.match(t)) and len(t) <= 14


def same_as_spoken(heard: str, spoken: str) -> bool:
    """True when an 'utterance' is really our own TTS coming back through the room (echo)."""
    h, s = norm(heard), norm(spoken)
    if len(h) < 4 or not s:          # "네", "응" are real answers even if we said them too
        return False
    if h in s:
        return True
    from difflib import SequenceMatcher
    m = SequenceMatcher(None, h, s).find_longest_match(0, len(h), 0, len(s))
    return m.size >= max(4, int(len(h) * 0.6))


# what the user said over our speech: keep talking (backchannel), stop (and wait), or stop and answer it
_BACKCHANNEL = {"응", "어", "엉", "웅", "네", "예", "넵", "그래", "그래요", "그렇구나", "그렇군", "그렇네", "그치", "그렇지",
                "맞아", "맞아요", "맞네", "오", "와", "우와", "아", "아하", "음", "흠", "으음", "헐", "대박", "좋아", "좋다",
                "좋네", "좋네요", "괜찮네", "괜찮다", "멋지다", "신기하다", "재밌네", "맛있겠다", "알겠어", "알겠어요",
                "알았어", "오케이", "ok", "okay", "굿", "ㅋㅋ", "하하", "호오", "오호", "그래서", "진짜", "정말", "그렇게"}
_MODIFIER = {"거기", "그거", "이거", "저거", "완전", "되게", "너무", "진짜", "정말", "엄청", "꽤", "오", "아", "와", "음", "요"}
_STOP = re.compile(r"^(잠깐|잠깐만|잠시만|잠깐만요|잠시만요|그만|그만해|그만해요|그만해줘|멈춰|멈춰봐|스톱|stop|됐어|됐어요|"
                   r"이제\s?됐어|조용|조용히\s?해|조용히해|쉿|중지|알았어\s?그만|알겠어\s?그만|됐고|아\s?잠깐|어\s?잠깐|"
                   r"그만\s?말해|말\s?그만)$", re.I)
_STOP_WORD = re.compile(r"^(잠깐|잠시만|그만|멈춰|멈추|멈춰라|스톱|stop|됐|조용|쉿|중지|중단|취소|닥쳐|그만둬|스탑)", re.I)
_STOP_FILLER = {"좀", "제발", "이제", "일단", "아", "어", "야", "헤르메스", "그냥", "봐", "해", "하라고", "라고",
                "말", "말고", "요", "얘기", "말하지", "마", "하지", "됐다고", "그만하라고", "멈추라고", "있어", "했잖아",
                "했지", "했는데", "했어", "하라니까", "라니까", "빨리", "당장", "지금"}
_QUESTIONISH = re.compile(r"(\?|뭐|뭔|어디|언제|얼마|왜|어떻게|어때|누구|몇|있어|있나|없어|알려|해줘|해 줘|찾아|말고|아니|"
                          r"다시|근데|그런데|그럼|틀렸|잘못)")


# not 멈춰/취소/중지: '음악 멈춰 줘', '예약 취소해 줘' are requests (plain '멈춰'/'취소' is still a stop via _STOP)
_STRONG_STOP = re.compile(r"(그만|때려\s?치|때려\s?쳐|때를\s?치|집어\s?치|관둬|관두라|하지\s?마|닥쳐|스톱|스탑|조용히)")
_ACTION_REQUEST = re.compile(r"(열어|켜\s?줘|켜|틀어|찾아|검색|알려|보여|띄워|재생|닫아|꺼\s?줘|바꿔|들어가|보내|적어|써\s?줘|해\s?줘)")


def is_stop_request(text: str) -> bool:
    """'그만해 그만해 때려쳐', '그만 하라고 시간이 이렇게 지났는데 (욕) 못하는 게 말이 되냐 그만해' -> stop, never a new
    request for Hermes (03:53-03:55: each of these went to Hermes as a request and started another long wait).
    A stop word with no other action in it; '그만 찾고 유튜브 열어 줘' is still a request."""
    t = _SWEAR.sub(" ", text or "")
    if not _STRONG_STOP.search(t):
        return False
    rest = _STRONG_STOP.sub(" ", t)
    rest = re.sub(r"(그만\s?)?(해\s?줘|하라고|하라니까|해라|해)", " ", rest)
    return not _ACTION_REQUEST.search(rest)


_REPLY_START = re.compile(r"^(아니|아뇨|응|어|네|예|그래|좋아|싫어|됐어|계속|다음|더|다시|그만|잠깐|괜찮|오케이|ok|yes|no)",
                          re.I)


def is_reply_like(text: str) -> bool:
    """A short answer or command: '계속', '계속 하라고', '응', '아니 그거 말고', '메모장 열어 줘'. Used to keep a short
    phrase the speaker check was unsure about; TV lines rarely look like this."""
    if not text:
        return False
    cleaned = clean_utterance(fix_asr(text))
    n = norm(cleaned)
    if not n or len(n) > 20:
        return False
    if re.search(r"(습니다|입니다|여러분|하겠습|드리겠)", cleaned) and not quick_pc_command(cleaned):
        return False                                    # a newsreader's '네 알겠습니다, 다음 소식입니다'
    return bool(is_more_command(cleaned) or followup_kind(cleaned) or is_yes(cleaned) or is_end_command(cleaned)
                or is_stop_request(cleaned) or _REPLY_START.match(n) or quick_pc_command(cleaned))


_TO_US = re.compile(r"(너|니가|네가|너가|헤르메스|티비|티브이|티뷔|tv|텔레비|말고|아니라|틀렸|잘못|그게\s?아니|다시\s?(해|말|찾)|"
                    r"끊지|멈춰|그만|잠깐|계속|더\s?자세히)", re.I)
_POLITE_CLAUSE_END = re.compile(r"(요|습니다|니다|세요|죠)[.?!]*$")


_CORRECTION_WORDS = re.compile(r"(아니|말고|아니라|아니고|틀렸|잘못|다시|그게\s?아니|그거\s?말고|취소|바꿔서|대신)")


_NOT_CALLED = re.compile(r"(안\s?불렀|부르지\s?(도\s?)?않았|부르지도\s?않|부른\s?적\s?(이\s?)?없|안\s?부른|"
                         r"(티비|tv|텔레비)\s?소리(야|라고|잖아|였|라니까|를\s?왜|에\s?(왜|반응))|"
                         r"(티비|tv|텔레비)(에|소리에)\s?(또\s?|왜\s?)*반응|왜\s?(또\s?)?나(옴|와\b|왔|오냐|오는)|"
                         r"(티비|tv|텔레비)\s?(소리|수리)(를|에|는|도)?\s?(왜\s?|자꾸\s?|또\s?)*(받아들|반응|대답|답하|듣))", re.I)


# The user's "you got it wrong" reactions: '그만그만그만', '멈춰멈춰', '아니아니아니', '아냐아냐', '그게 아니라'.
# Alone (no new content after them) they mean: stop, you misheard or are off track, listen to me again.
_OOPS_UNIT = (r"그만해?|그만하라고|멈춰(?:봐|라)?|멈추라고|스톱|스탑|아니야?|아냐|아니요|아뇨|아니라고|아니라니까|"
              r"잠깐만?|잠시만|그게아니라|그게아니고|그거아니야|그거아니라고|그거말고|틀렸어|틀렸다고|야|아|어|으|좀|"
              r"됐어|아이|아니그게")
_OOPS = re.compile(rf"(?:{_OOPS_UNIT})+")
_OOPS_STRONG = re.compile(r"(그게아니|그거아니|그거말고|아니라고|아니라니까|틀렸)")


def is_oops_reaction(text: str) -> bool:
    t = re.sub(r"[^가-힣a-z]", "", (text or "").lower())
    if not t or not _OOPS.fullmatch(t):
        return False
    units = re.findall(rf"(?:{_OOPS_UNIT})", t)
    core = [u for u in units if u not in ("야", "아", "어", "으", "좀", "아이")]
    # one '아니' is an answer ('열까요?' - '아니'); two or more, or '그게 아니라', is the reaction
    return len(core) >= 2 or bool(_OOPS_STRONG.search(t))


_RESTATE_STOP = {"좀", "줘", "해줘", "해줘봐", "해", "봐", "하라니까", "하라고", "하니까", "라니까", "이거", "그거", "지금",
                 "빨리", "제발", "다시", "그러니까", "아니", "아니라", "내가", "말이야", "말한", "거", "것"}
_INSIST = re.compile(r"(하라니까|하라고|라니까|했잖아|말했잖아|하니까$|하니까\.?$)")


def is_restatement(prev: str, new: str) -> bool:
    """The user says the same request again because we got it wrong or took too long: '응급증 시 브리핑 좀 해줘봐'
    -> '미국 증시 브리핑을 하니까'. Shares a content word (2+ syllables, not a filler) or reads mostly the same."""
    import difflib
    a, b = clean_utterance(fix_asr(prev or "")), clean_utterance(fix_asr(new or ""))
    if not norm(a) or not norm(b):
        return False

    def words(t: str) -> set[str]:
        out = set()
        for w in re.findall(r"[가-힣A-Za-z0-9]+", t):
            w = re.sub(r"(을|를|이|가|은|는|도|에|에서|으로|로|의|좀)$", "", w)
            if len(w) >= 2 and w not in _RESTATE_STOP:
                out.add(w.lower())
        return out

    common = words(a) & words(b)
    ratio = difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()
    return bool(common) and (ratio >= 0.35 or bool(_INSIST.search(b)) or len(common) >= 2) or ratio >= 0.6


def is_not_called(text: str) -> bool:
    """'안 불렀다고', '부르지도 않았는데 왜 나와', '그건 티비 소리라고' (20:21-20:50: four of these went to Hermes as
    requests and became endless background jobs). The app answers them itself and goes quiet."""
    return bool(_NOT_CALLED.search(clean_utterance(fix_asr(text or ""))))


_TV_ASIDE = re.compile(r"(그건\s?|저건\s?|이건\s?)?(티비|tv|텔레비전?)\s?(소리|수리)\S*\s*((는|를|에|은|도)\s*)?"
                       r"((듣지|반응하지|대답하지|답하지|신경\s?쓰지)\s?(말고|마|마라|말라고|말라니까)?)?", re.I)


def request_in_not_called(text: str) -> str:
    """19:59 '미국 증시 오늘 소식을 브리핑 해보라고 TV 소리 듣지 말고' read as 'we weren't called' and the request
    was dropped. Remove the TV aside; what is left, if it is a request of its own, is the user's real request."""
    t = clean_utterance(fix_asr(text or ""))
    rest = _TV_ASIDE.sub(" ", t)
    rest = _NOT_CALLED.sub(" ", rest)
    rest = re.sub(r"(내가\s?(물어본|말한)\s?(거야|거라고|건데))", " ", rest)
    rest = re.sub(r"\s+", " ", rest).strip(" ,.")
    asks = _ACTION_REQUEST.search(rest) or re.search(r"(브리핑|요약|정리해|말해|얘기해)", rest)
    return rest if asks and len(norm(rest)) >= 6 and looks_like_request(rest) and not is_stop_request(rest) else ""


def is_tv_like(text: str) -> bool:
    """Polite-only lines not said to us ('…장군에게 꿈을 꾸셨습니다', '…그렇다고요'): TV dialogue, not a request."""
    cleaned = clean_utterance(fix_asr(text or ""))
    clauses = [c for c in re.split(r"(?<=[.?!])\s+", cleaned) if norm(c)]
    return bool(clauses) and all(_POLITE_CLAUSE_END.search(c) for c in clauses) and \
        not _ACTION_REQ.search(cleaned) and not re.search(r"(너|니가|네가|헤르메스)", cleaned) and \
        not re.search(r"(주세요|줄래요|주실래요|주시겠어요|추천|알려|찾아|보여|열어|틀어|꺼|닫아|켜|얼마|어때|뭐예요|뭔가요)",
                      cleaned)                          # a polite REQUEST to us ('추천 좀 해 주세요') still counts


_QUESTION = re.compile(r"(\?|？|뭐|뭘|무엇|어디|언제|왜|어떻게|어때|얼마|누구|몇|무슨|어느|있어|없어|있나|없나|있니|"
                       r"할까|볼까|될까|되나|돼\b|맞아|아니\?|알아\?|알고\s?있|아니$|냐|니$|나요|까요)")
_STATEMENT_TO_US = re.compile(r"(좋아|싫어|고마워|됐어|알겠어|그래|잘했어|별로|최고|대박|맞아|아니야|틀렸|이상해|안\s?돼|"
                              r"계속|다음|그만|잠깐|기억해|잊어|저장해|해\s?봐|하자|보자|가자)")


def looks_like_request(text: str) -> bool:
    """Worth sending to Hermes: a question, a command, words to us, or a short reaction to its answer.
    A dangling statement ('내 내가 봉쇄했는데', 04:30) or TV narration is not."""
    cleaned = clean_utterance(fix_asr(text or ""))
    if not norm(cleaned):
        return False
    return bool(is_directed_at_us(cleaned) or _QUESTION.search(cleaned) or _STATEMENT_TO_US.search(cleaned)
                or _ACTION_REQ.search(cleaned) or quick_pc_command(cleaned))


def is_correction(text: str) -> bool:
    """A correction of the request in progress ('아니 광안리 쪽으로', '그거 말고 나스닥 기준으로'): it replaces the
    running request, unlike a new, unrelated one which may run alongside it."""
    return bool(_CORRECTION_WORDS.search(clean_utterance(fix_asr(text or ""))))


_COMPLAINT = re.compile(r"(왜\s?(?:답|대답|말|응답)\s?(?:을\s?)?안|답\s?안\s?하|대답\s?안\s?하|대답\s?(?:해|좀)|무시|도망|"
                        r"못\s?들었|안\s?들려|듣고\s?있|내\s?말|물어\s?봤|물어\s?본|씹|딴\s?소리|엉뚱|느려|빨리\s?(?:해|좀))")


def is_directed_at_us(text: str) -> bool:
    """Said to the assistant: a command, a correction, a stop, or words addressing it. TV dialogue in a voice like
    the user's ('가축이라서 그렇다고요', '그냥 궁금해서 뭔가 다른가 해서…') is none of these."""
    cleaned = clean_utterance(fix_asr(text or ""))
    if not norm(cleaned):
        return False
    if is_stop_request(cleaned) or quick_pc_command(cleaned) or is_more_command(cleaned) or followup_kind(cleaned):
        return True
    if _TO_US.search(cleaned):
        return True
    # complaints about how we respond are said to us: '물어본데 왜 답안하고 도망가' (07:53, dropped as TV -> the user quit)
    if is_pushback(cleaned) or _COMPLAINT.search(cleaned):
        return True
    clauses = [c for c in re.split(r"(?<=[.?!])\s+", cleaned) if norm(c)]
    if clauses and all(_POLITE_CLAUSE_END.search(c) for c in clauses):
        return False                                  # the user talks to us in banmal; polite lines are the TV's
    # a banmal question about what we just said: '거기 주차 돼?', '그럼 얼마야?', '그거 맞아?'
    if re.search(r"(돼|있어|없어|어때|뭐야|얼마야|얼마|맞아|해|나|냐|니|지|래)\s*[?？]\s*$", cleaned) and \
            not _POLITE_CLAUSE_END.search(clauses[-1] if clauses else cleaned):
        return True
    return bool(_ACTION_REQ.search(cleaned))


_TAIL_STOP = re.compile(r"(그만|그만해|그만해요|그만하라고|그만하라니까|멈춰|멈춰요|멈춰봐|멈추라고|스톱|스탑|조용히?\s?해?|"
                        r"닥쳐|중지|됐어|됐다고)$")


def tail_stop(text: str) -> bool:
    """The phrase ENDS on a stop said at least twice, or once after only short words ('어? 됐다 자 멈춰 멈춰',
    '그건 아니고 그만해 그만해'), and asks for nothing else: stop. '음악 멈춰 줘' / '그만 찾고 유튜브 열어' are requests."""
    words = [w for w in re.sub(r"[.,!?~…]+", " ", text or "").split() if w]
    if not words or not _TAIL_STOP.fullmatch(words[-1]) or _ACTION_REQUEST.search(" ".join(words)):
        return False
    stops = sum(bool(_TAIL_STOP.fullmatch(w) or _STOP_WORD.match(w)) for w in words)
    return stops >= 2 or len(words) <= 4


def barge_intent(text: str) -> str:
    """'ignore' (nothing usable) | 'continue' (a backchannel: '응', '오 좋다') | 'stop' ('잠깐', '그만')
    | 'interrupt' (a correction, question or new request: stop and answer it)."""
    t = re.sub(r"[.,!~…]+", " ", text or "").strip()
    if not norm(t):
        return "ignore"
    if is_stop_request(t):
        return "stop"
    compact = re.sub(r"\s+", " ", t).strip()
    if _STOP.match(compact.rstrip("요 ").strip() or compact):
        return "stop"
    words = [w.strip("?") for w in compact.split() if w.strip("?")]   # '그만해 멈추라고', '야 좀 멈춰 봐', '취소해'
    if any(_STOP_WORD.match(w) for w in words) and \
            all(_STOP_WORD.match(w) or w in _STOP_FILLER for w in words):
        return "stop"
    if tail_stop(compact):                   # 19:56 '어? 됐다. 자, 멈춰. 멈춰.' went to Hermes as a request
        return "stop"
    if _QUESTIONISH.search(compact):
        return "interrupt"
    if re.fullmatch(r"(응|네|넵|예|어|엉|웅|음|오|아)+요?", norm(compact)):     # '네네', '응응', '어어'
        return "continue"
    tokens = [re.sub(r"요$", "", w) or w for w in compact.split()]
    if len(tokens) <= 4 and all(w in _BACKCHANNEL or w in _MODIFIER for w in tokens) and \
            any(w in _BACKCHANNEL for w in tokens):
        return "continue"
    return "interrupt"
