# Hermes Voice

AI 비서(Hermes Agent)와 **말로 대화하게 해 주는** 트레이 앱. 내 PC의 로컬 모델이 먼저 답하고, 어려운 일은 클라우드 모델로 넘긴다.

## 최근 바뀐 것 (2026-12-02)
- 음성 기본 모델이 **Bonsai 2.5 27B**(llama.cpp)로 바뀜. 직접 학습한 9B도 설정에서 고를 수 있음
- 로컬 모델 서버는 **필요할 때만** 켜지고, 20분 동안 안 쓰면 꺼져 그래픽 카드 메모리를 비움. 게임이나 Factory IO가 돌 때는 켜지 않음
- 로컬 모델이 꺼져 있으면 기다리지 않고 다음 모델로 넘김. 뉴스·검색은 바로 클라우드 모델로
- 같은 도구를 6번 되풀이하거나 40번 넘게 부르면 멈추고 다음 모델로 넘김
- 모델 이름을 말해서 바꿀 수 있음. 영어로 나오던 오류는 한국어로 설명

```
스마트폰 마이크 → VB-Cable(CABLE Output) → "Hey Hermes" / F8 → 말 끝 감지(1.2초)
→ hex(Qwen3-ASR, CPU) → Hermes 게이트웨이 API(127.0.0.1:8642, 도구 전부) → Edge TTS → 기본 스피커
→ 8초 안에 이어서 말하면 연속 대화, 아니면 대기
```

## 사용법
- **시작:** "Hey Hermes"(영어 발음) 또는 **F8** → 삑 소리 후 한국어로 말하기
- **끊기:** 말하는 중/생각 중에 **F8** → 즉시 멈추고 다시 듣기
- **내 목소리만 듣기:** "내 목소리 등록해줘" → 헤르메스가 말하는 문장 5개를 따라 읽으면 등록. 이후 TV·다른 사람 목소리는 무시 (듣기·끼어들기 모두). "목소리 구별 꺼줘/켜줘", "목소리 등록 지워줘". 설정 패널 › 듣기에서 기준값 조정 (내 말을 무시하면 내리기). 무시된 소리는 `logs\utterances\*-other-voice.wav`로 남음
- **내 입력은 별도 채널:** 대화 중에는 헤르메스가 말하든 생각하든 마이크가 항상 내 말을 문장 단위로 받아 둠 (말 끝나고 바로 대답해도 안 씹힘). 문장마다 ① 등록한 내 목소리인지 ② 헤르메스 자기 목소리 메아리인지 ③ TV인지 확인하고 받아 적은 뒤에야 판단:
  - 헤르메스가 듣는 중 → 다음 요청
  - 헤르메스가 말하는/생각하는 중 → "응/오 좋다" 계속, "잠깐/그만" 멈춤, 질문·정정은 멈추고 그 말에 답함 (설정 › 듣기 › "말하는 중에도 내 말로 끊기"를 끄면 끊지 않고 답이 끝난 뒤 처리)
  - 소리만으로는 목소리를 줄이거나 멈추지 않음 (예전에 TV 때문에 볼륨이 오락가락하던 문제)
- **말풍선 두 개:** 위 "나"(입력 채널이 지금 뭘 하는지 + 내가 한 말), 아래 "Hermes"(상태 + 헤르메스가 한 말). 끌어서 옮기거나 트레이 › 말풍선 위치에서 모서리 선택
  - "응", "네네", "오 좋다", "아 그렇구나" 같은 맞장구 → 원래 볼륨으로 **계속 말함**
  - "잠깐", "그만", "됐어", "조용히 해" → **멈추고** 다음 말을 기다림 (Hermes에 보내지 않음)
  - 질문·정정·새 요청 ("아니 광안리 쪽으로", "거기 주차 돼?") → **멈추고 그 말에 답함**. 어디까지 들었는지를 Hermes에 함께 알려서 이미 한 말은 반복하지 않음
  - 답변이 막 끝난 뒤에 겹친 말은 무엇이든 다음 대답으로 처리
  - **긴 답도 끝까지 (2026-11-22):** 예전에는 12문장에서 멈추고 "계속이라고 말해 주세요"라고 물었다(11-14 "계속 끊고 계속 할지
    물어보고"). 이제 끊지 않고 끝까지 말하고, 사용자가 원할 때 끼어든다. 되살리려면 `config.json` `"max_spoken_sentences": 12`
  - **끼어든 곳을 문장 안에서도 정확히:** 예전에는 문장이 재생을 시작하는 순간 "들었다"로 쳐서, 긴 문장 앞부분에서 끼어들면 못 들은
    뒷부분까지 들은 걸로 Hermes에 알렸다(그래서 안 들은 말이 빠짐). 이제 재생이 멈춘 위치(스피커 지연 0.3초 뺌, `heard_lag_sec`)로
    그 문장을 낱말 경계에서 잘라 들은 데까지만 알리고("그 문장의 뒷부분 '…'은 못 들었다"), 티비 소리였다며 이어 말할 때도 거기서부터.
    점검 `cutin_check.py`(스피커 없이)
  - 설정 패널 › 듣기 › "끼어들면 상황 판단"을 끄면 예전처럼 무슨 말이든 바로 멈춤
- **끝내기:** "그만" / "대화 종료" / "됐어", 또는 8초 침묵, 또는 듣는 중에 F8
- **승인 필요한 명령:** Hermes가 "실행할까요?" 하고 물으면 "응/네/해" → 실행, 그 외 → 거부
- 트레이 아이콘 색: 회색=대기, 초록=듣는 중, 주황=생각 중, 파랑=말하는 중
- 트레이 메뉴: 말하기 시작/끊기, 말풍선 표시 토글, 로그 열기, 종료

## 말하기 전 문장 검사 (`answer_guard.py`, 2026-11-22)
답은 문장마다 소리 내기 직전에 한 번 거른다 (어느 모델이든). 밤마다 모으는 9B 실수(collect.py)를 듣기 전에 막는 것:
- 도구 부르기 전에 하는 "찾아보겠습니다" 한 줄 → 빼기 (앱이 따로 "찾아볼게요"라고 함). 조건이 붙은 말("원하시면 확인해 보겠습니다")은 둠
- 합니다체 → 해요체 ("떨어졌습니다" → "떨어졌어요", "원인입니다" → "원인이에요", "합니다" → "해요"). 활용이 확실한 끝말만 바꾸고
  "덥습니다"처럼 불규칙은 그대로
- 화씨 → 섭씨 ("42℉(약 5.5°C)" → "6도")
- 웹 검색한 차례에서 **이 대화의 도구 결과 어디에도 없는 숫자**가 든 문장 → 빼기 (5% 안 반올림, 억·만·billion 환산, "4만 5천" 한 덩어리,
  날짜·시각·"Windows 11" 같은 이름은 안 봄). 앤트로픽 IPO "813억 달러"를 "8130억"이라고 한 문장이 여기 걸림. 그날까지의 실제 답
  177문장(검색 뒤) 중 걸리는 건 그 하나뿐
- 끄기: `config.json`의 `"answer_guard": false` / 점검: `guard_check.py` (Hermes 없이), 로그 `guard:` 줄

## 말 정리 (Typeless 방식)
요청을 Hermes에 보내기 전에 로컬 모델(Strata)이 말한 내용을 **최종 의도대로** 다시 적는다 (`refine.py`, 약 3초).
- 군더더기·더듬은 말·두 번 한 말 삭제, "~하라니까" 같은 말투 → "~해 줘"
- 말을 바꾸면 마지막 것만: "9시로, 아 아니다 9시 반" → "9시 반", "지수 말고 수진이한테" → 수진
- 순서 바꾸기("주차 먼저") 반영, 짧은 이유는 괄호, 세 개 이상 나열은 번호 목록, 전화번호·시간은 글 형식
- 이름을 짐작해 채우지는 않음 (내용이 빠지는 일이 있어서 뺌 — 단서 그대로 Hermes에 감)
- 원문은 항상 Hermes에 함께 감. Strata가 꺼져 있거나 8초 넘거나 결과가 이상하면 예전 규칙 정리로 대체
- 끄기: `config.json`에 `"refine_requests": false` / 점검: `refine_check.py` (Strata 필요)

## 영상 조작 · 타이머/알람 · 음성 메모 (앱이 바로 처리, extras.py)
| 말 | 동작 |
|---|---|
| "영상 멈춰 / 일시정지 / 다시 틀어 / 계속 재생" | 재생·일시정지 (미디어 키) |
| "다음 영상 / 이전 영상" | 다음·이전 (미디어 키) |
| "10초 앞으로 / 30초 뒤로 / 1분 앞으로" | 유튜브 창에서 앞뒤로 이동 |
| "전체화면" / "음소거" / "영상(컴퓨터) 소리 키워·줄여 (많이·조금)" | 유튜브 전체화면 / 시스템 음소거 / 시스템 볼륨 ("소리 줄여"만 하면 헤르메스 목소리 볼륨) |
| "10분 뒤에 알려줘 / 30분 있다가 라면 물 끄라고 해줘 / 5분 타이머" | 타이머 (시간 되면 차임 + 말로 알림) |
| "7시에 깨워줘 / 오후 3시 반에 회의 있다고 알려줘" | 알람·알림 (깨워줘는 아침, 알람은 3번 반복) |
| "알람 뭐 있어 / 타이머 몇 분 남았어 / 알람 취소해 / 알람 다 취소해" | 목록·남은 시간·취소 |
| "메모해 둬 내일 은행 가기 / 우유 사기 적어 둬 / 할 일 추가해줘 보고서 쓰기" | `Hermes_Workspace/voice_notes.md`에 추가 |
| "메모 읽어줘 / 할 일 뭐 있어 / 두 번째 메모 지워 / 1번 메모 완료 / 메모 다 지워" | 읽기·지우기 (지운 메모는 `voice_notes_archive.md`에 보관) |

알림은 `reminders.json`에 저장돼 앱을 다시 켜도 남고, 대화 중이 아니어도 울림 (앱이 꺼져 있던 동안 지난 알림은 "놓친 알림"으로 알려 줌).

## 말로 하는 앱 설정 (Hermes를 거치지 않고 앱이 바로 처리)
| 말 | 동작 |
|---|---|
| "볼륨 올려 / 줄여 / 많이 키워 / 덜 줄여 / 70퍼센트로 / 최대 / 기본으로 / 지금 볼륨 몇이야" | 목소리(TTS) 볼륨만 (컴퓨터 볼륨과 별개, 저장됨). 직후 1분간은 "아니 60퍼센트로"처럼 볼륨 단어 없이도 됨 |
| "목소리 뭐 있어 / 목소리 들려줘 / 남자(여자) 목소리 들려줘" | 목소리들이 이름으로 자기소개 (중간에 이름을 말하면 바로 선택) |
| "유나 목소리로 바꿔줘" / 소개 직후 "유나" | 목소리 변경 (서연·지민·하은·유나·수아 / 민준·도윤·서준·하준·지호 / 선희·인준) |
| "지금 목소리 누구야" | 현재 목소리 |
| "앞으로 오류 나면 클로드 코드 오퍼스로 처리해" / "에러 기본값 오픈코드 아르곤으로" | 오류 시 묻지 않고 그 공급자·모델에게 자동으로 넘김 (트레이 › 에러 해결 기본값과 같은 설정) |
| "앞으로 오류 나면 매번 물어봐" / "에러 기본값 뭐야" | 기본값 해제 / 확인 |

- 부르면 인사("네, 말씀하세요")하고, 아무 말 없으면 안내 후 대기, 못 알아들으면 다시 말해 달라고 함 (오류 원문은 읽지 않음)
- Hermes가 말하거나 생각하는 중에 **그냥 말하면 끊고 처음부터 다 알아들음** (에코 학습으로 자기 목소리와 구분)
- 오류는 원인·해결책을 사람 말로 설명하고, 상위 모델에게 맡길지 묻거나(기본값이 있으면 바로 넘김)
- 승인은 "응/네/어/그래/진행/해"로 시작하는 짧은 대답만. "아니/왜/뭔/취소"가 섞이면 거절

## 상위 모델에게 문제 넘기기 (에스컬레이션)
Hermes가 해결 못 하는 문제나 "클로드한테 넘겨"라고 하면, Hermes가 **어디로(클로드 코드/오픈코드)·모델·권한**을
묻고 넘긴 뒤, 상위 모델의 질문·승인 요청·결과를 음성으로 그대로 중계한다. 끝날 때까지 반복.
- 권한: 분석만(plan) / 확인 후 실행(ask, 변경마다 "진행할까요?") / 알아서(auto)
- 같은 문제는 기존 세션(esc-001…)을 이어서 진행. 질문에 나중에 답해도 됨 (상태가 저장됨)
- 헬퍼: `%LOCALAPPDATA%\hermes\scripts\escalate.py` (options/list/start/reply/wait/show/close)
- Hermes 스킬: `escalate-to-coder`, 기록: `%LOCALAPPDATA%\hermes\escalations\registry.json`
- 점검: `escalation_e2e.py` — 음성 앱과 같은 API로 3턴 왕복(선택→승인→해결)을 실행

## 파일
- `hermes_voice.py` — 앱 본체(`HermesVoice`와 `main`). 2026-11-22에 5,900줄에서 나눔 — 나머지는 아래 파일에 있고, `hermes_voice`가
  모든 이름을 다시 내보내서 `hermes_voice.X`로 쓰던 점검 스크립트는 그대로 됨(`hv.cached_speech`·`hv.transcribe`를 바꿔 끼우는 것도)
  - `hv_config.py` 공용 import·경로·설정(`DEFAULTS`/`CONFIG`)·로그 / `hv_state.py` 상태·배경 작업(`Job`)
  - `hv_audio.py` 말소리 감지(Silero)·내 목소리 확인(`SpeakerID`)·에코 제거·리샘플 / `hv_asr.py` 음성 인식·두 번째 듣기·잘못 들은 말 고침
  - `hv_tts.py` 말하기(읽을 글 다듬기, 숫자 읽기, 목소리, 고정 문장, 문장 나누기)
  - `hv_understand.py` 사용자 말 알아듣기(승인, 볼륨·목소리·메모·모델 명령, 바로 하는 PC 명령, 말 정리, 그만·정정·TV·끼어들기)
  - `hv_actions.py` 상위 모델에 넘기기, 오류 설명, PC 문제 가이드·정답 가이드, 증시 명령 / `hv_ui.py` 트레이·말풍선·스트라타 켜고 끄기
- `HermesVoice.vbs` — 콘솔 없이 실행 (시작프로그램에 `Hermes Voice.lnk` 바로가기 등록됨)
- `config.json` (선택) — 기본값 덮어쓰기. 예: `{"hotkey": "f9", "followup_sec": 10, "wake_threshold": 0.5}`
- `selftest.py` — 마이크/스피커 없이 파이프라인 점검
- `live_test.py "질문"` — F8 누르고 가상 케이블로 질문을 말해 실제 경로 점검
- `logs/hermes-voice.log` — 단계별 시간(ASR, 첫 음성까지, 전체)
- `logs/turns.jsonl` (2026-11-22) — 차례마다 한 줄: 음성 인식·말 정리 시간, Hermes 첫 글자까지, **진짜 답이 들리기 시작할 때까지**
  (`first_answer_audio` — 예전 로그의 '첫 음성'은 "확인해 볼게요" 같은 기다림 말이라 늘 4초 안팎), 도구마다 언제 시작해 몇 초,
  음성 만들기 합, 모델, 끊겼는지. 밤샘 개선이 하루치를 요약(중간값, 가장 느린 셋과 그 이유)해 아침 보고에 "대답이 들리기 시작할 때까지
  보통 N초"로 넣음. 시험 실행(`guide_eval.py` 등)은 `turns-test.jsonl`
- `hermes_workspace/` — Hermes 스킬이 쓰는 PC 조작 스크립트의 **사본** (실제로 쓰는 건
  `C:\Users\incho\Documents\Hermes_Workspace\`에 있는 원본). 앱의 바로 실행(열기/닫기/유튜브 채널/최신 동영상)과
  Hermes 둘 다 이 스크립트를 부른다
  - `pc_helper.ps1` — `-Mode open | close | channel | latest | shorts | find | sysinfo …`
  - `list_installed.py` — 앱·게임·사이트 찾기, 열고 창을 맨 앞으로, 유튜브 채널(이름→ID 캐시) 열기
  - 원본을 고쳤으면 여기로 다시 복사해서 커밋할 것 (`youtube_channels.json` 캐시는 올리지 않음)

## 의존하는 것
- Hermes 게이트웨이 API 서버: `%LOCALAPPDATA%\hermes\.env`의 `API_SERVER_KEY` (앱이 실행 시 읽음)
- hex 앱 실행 중 (CPU 전사; 꺼져 있으면 앱이 띄움 — 단독 CLI는 GPU를 써서 Strata를 죽일 수 있어 사용 안 함)
- `%LOCALAPPDATA%\hermes\hermes-agent\tools\wakewords\hey_hermes.tflite`, Hermes 번들 ffmpeg

## 모델 단계 올리기 (로컬 지휘자 9B → 하이쿠 → 소네트 → 오퍼스)
- **첫 칸 = 로컬 지휘자 9B** (`conductor-9b`: Qwen3.5-9B + 직접 학습한 LoRA, llama-server 포트 8082, 프로젝트는 `new-model`).
  그 칸에만 행동 메모(`note_file` = `conductor_train/coach_live.md`)를 붙이고, PC 문제로 들리는 요청에는 지금 있는 PC 가이드 목록을
  붙여 가이드부터 열게 함(`"guides": true`, `guide_hint`). "됐어"라고 하면 받은 가이드를 앱이 `guide_server.py --result`로 스킬에 저장
- **프롬프트 캐시 (2026-11-22):** 고정 규칙(음성 답변 규칙, 넘기기 규칙, 칸의 행동 메모)은 **시스템 메시지**로 보낸다. Hermes가
  호출마다 붙이기만 하고 기록에는 안 남겨서 앞부분이 늘 같다 → 9B가 이어지는 대화에서 1~2천 토큰만 다시 읽음(전에는 5천~1만 7천,
  5~15초). 사용자 말에는 그때그때 바뀌는 메모와 시각만. 같이 바꾼 것: Hermes `config.yaml`의 `web.extract_char_limit: 6000`,
  `serve_conductor.py`의 `--checkpoint-min-step 1024`. 증시·뉴스 브리핑 58~135초 → 약 18초. 점검: `hermes_e2e.py "질문" --sid=<같은 값>`
- **음성:** 앱이 직접 처리 (`voice_model_ladder`, 설정 패널 › 대화). 하이쿠가 `[STEP_UP]`이라고 넘기거나, 실패하거나, 사용자가 "아니 그게 아니라/다시 해" 하면 같은 요청을 한 단계 위 모델이 각자의 대화에서 처리.
- **디스코드·CLI·cron (Hermes 쪽):** Hermes 기본 모델을 하이쿠 5.5로 두고, `SOUL.md`의 규칙에 따라 어려운 일은 `hermes_scripts/step_up.py`(Hermes `scripts/`에 둠)로 소네트 → 오퍼스에게 넘김. Hermes 기본 모델이 Claude가 아니면 스크립트는 쓰지 않음.

## 9B용 정답 가이드 (`guides/`, 2026-11-22)
9B는 정해진 순서를 따라 하는 건 잘한다. 그래서 지난 대화(윈도우·리눅스 Hermes 기록: 35B·하이쿠가 처리한 요청, 9B가 틀린 요청)를
보고 **자주 나오는 일의 정답 순서를 미리 가이드로** 써 둔다. 요청이 가이드의 `triggers:`(정규식)에 맞으면 앱이 그 가이드를 9B 요청에
통째로 붙인다(9B 칸만, 찾고 여는 도구 호출 없이). 맞는 게 없고 PC 문제면 예전처럼 가이드 목록 + `ask-claude-new-guide`.
- 실제로 쓰는 곳: Hermes 공용 스킬 `skills/guides/<이름>/SKILL.md`(= `/mnt/storage/HermesShared/skills/guides`, 윈도우와 공유).
  여기 `guides/`는 사본(고치면 거기 복사). 리눅스 명령이라 `platforms: [linux]`(윈도우 앱은 안 붙임)
- 지금 있는 것: `youtube-play`(채널·최신 영상·숏츠·재생·끄기), `news-briefing`, `weather`, `place-recommend`(지도 검색),
  `installed-games`(목록·용량), `pc-status`(상태·업그레이드, 이 PC 메인보드 사양), `what-i-can-do`, `linux-no-sound`,
  `linux-network`, `linux-disk-space`(⚠ 단계는 먼저 묻기)
- **윈도우판(2026-11-22):** `youtube-play-win`, `installed-games-win`, `place-recommend-win`, `pc-status-win`(`platforms: [windows]`) —
  명령은 지난 윈도우 대화에서 실제로 성공한 것만(`pc_helper.ps1 -Mode open/close/sysinfo/games/size/…`, Hermes 파이썬의
  `korea_map_helper.py`). 명령이 없는 `news-briefing`·`weather`·`what-i-can-do`는 두 OS 공용. 소리·인터넷·디스크 같은 PC 문제는 윈도우
  명령을 여기서 확인할 수 없어서 안 씀(윈도우에서는 예전처럼 `ask-claude-new-guide`). **윈도우 앱이 이 기능(`task_guides`)이 들어간
  코드로 올라가야 붙는다** — 윈도우 사본은 11-19 커밋(193c57e)에 머물러 있음
- **두 OS 공용 추가(11-24):** `price-check`(가격·시세·견적 — 기억으로 "백삼십만 원 선이 맞아요" 하던 것을 검색으로), `unknown-name`(처음 듣는
  이름은 "없어요" 하기 전에 검색 — "오말치라는 리눅스 아니?"에 "오마니나 오마르와 혼동하셨나 봐요" 하던 것). 34문제·새 대화 시험에서 그 셋이
  고쳐지고 다른 문제엔 안 붙음(그 시험은 temperature 0.3이라 판마다 ±2문제 흔들림 — 비교는 음성 시험(0)으로)
- 효과(같은 질문, 가이드 없이 → 있게): 게임 용량 윈도우 명령으로 실패 36초 → "5.5기가예요" 5초, "뭐 할 수 있어"가 내부 기능 나열 →
  자연스러운 소개, 맛집 도구 한 번 줄고 주소 안 읽음, DDR5 판단에 메인보드 확인·최대 128기가, 날씨는 페이지를 안 열어 13초
- 시험: `guide_eval.py "질문" …` / `guide_eval.py --no-guides "질문"` (소리 끈 실제 경로, 세션 `voice-test-…`)
- 가이드 쓸 때 주의: 예시 문장의 이름·숫자는 9B가 그대로 베낀다(행동 메모의 '림월드' 예시를 보고 없는 림월드를 말함) → "결과에
  나온 이름만"을 적고, 명령은 이 PC에서 먼저 돌려 본 것만. 끄기 `config.json` `"task_guides": false`

## 밤마다 스스로 개선 (`self_improve.py`)
새벽 3~6시, 15분 이상 대화가 없을 때 하루 한 번: 그날 문장을 Whisper로 다시 받아 적어 반복되는 오인식을 고침 규칙으로(`learned/asr_fixes.json`), 사용자/TV 시험 세트로 목소리 구별 학습·기준 조정(나빠지면 적용 안 함). 백업은 `learned/backups`. 말로: "지금 학습해", "어젯밤 뭐 고쳤어", "학습한 거 되돌려". 수동: `python self_improve.py --dry-run | --run | --report | --rollback`.
같은 밤에 로컬 9B의 실제 대화에서 고칠 점(되묻기, 합니다체, "찾아보겠습니다", 검색 결과에 없는 숫자, 화씨, 같은 요청 반복 …)을 `new-model/loop/collect.py`로 모아 `failures.jsonl`에 덧붙임 (다음 LoRA 학습 자료. 데이터만 늘리므로 되돌릴 것 없음, `--dry-run`에서는 건너뜀).
**학습할 때가 되면 알림:** 지금 9B 어댑터 이후 학습에 쓸 고칠 점이 **40개** 넘게 모이고 최근 일주일 9B 답의 **15%** 넘게 문제가 있으면,
그날 밤 데스크톱 알림(닫을 때까지 남음)을 띄우고 다음 대화를 시작할 때 인사 대신 한 번 말해 줌. 그 뒤로는 40개가 더 모일 때마다.
새 어댑터로 바꾸면 처음부터 다시 셈. 기준은 `config.json`의 `train_notify_cases`·`train_notify_rate`. 말로: "9B 학습 자료 얼마나 모였어?"
알림이 오면 밤에 `sh <new-model>/conductor_train/run_v4_chain_linux.sh` 한 번(35B가 정답을 쓰고 → 새 LoRA 학습 → v2와 시험 비교, 3~4시간). 자세한 건 new-model README › v4

## 리눅스에서 실행 (Linux 버전)
같은 코드가 리눅스에서도 돈다. 윈도우 전용 부분은 `platform_compat.py`가 바꿔 끼운다 (윈도우에서는 예전과 똑같이 동작).

| 기능 | 윈도우 | 리눅스 |
|---|---|---|
| 음성 인식 | hex 앱 (Qwen3-ASR) | **faster-whisper** (CPU, 앱 안에서 실행). 1차 `small`, 명령어 재확인은 `large-v3-turbo` |
| 영상 재생/일시정지·다음·이전·앞뒤 이동 | 미디어 키 | `playerctl` (MPRIS: 크롬·파이어폭스의 유튜브, mpv, 스포티파이 …) |
| 컴퓨터 볼륨·음소거 | 볼륨 키 | `wpctl` (PipeWire) 또는 `pactl` (PulseAudio) |
| 전체화면 등 유튜브 키 | user32 | `xdotool` (X11) |
| 앱·게임·사이트 열기/닫기 | `pc_helper.ps1` | `hermes_workspace/pc_helper_linux.py` — **같은 `-Mode`/`-Name` 인자**. 앱은 `.desktop` 항목(메모장→텍스트 편집기, 계산기, 파일 탐색기, 터미널 … 한국어 이름 그대로), 게임은 Steam(Proton 포함), 창 닫기는 `wmctrl` |
| 게임 실행 감지 | PowerShell | `/proc`에서 `steamapps/common/…` 프로세스 |
| 한 번만 실행 | 뮤텍스 | Unix 소켓 (`hermes_voice.py --toggle` / `--stop`으로 실행 중인 앱에 명령) |
| 트레이·말풍선 | pystray·tkinter | 그대로 (GNOME은 AppIndicator 확장 필요) |
| Hermes 폴더 | `%LOCALAPPDATA%\hermes` | `~/.hermes` (또는 `HERMES_HOME`) |

**설치**
```bash
bash linux/install.sh
```
시스템 패키지(tk, portaudio, ffmpeg, playerctl, xdotool, wmctrl, AppIndicator) → `.venv` → `requirements-linux.txt` →
`~/Documents/Hermes_Workspace`에 PC 도우미 복사 → 로그인 시 자동 시작(`~/.config/autostart`)까지 해 준다.

**실행**
```bash
.venv/bin/python hermes_voice.py
```
- **F8 / "Hey Hermes"**: X11에서는 그대로. **Wayland**에서는 전역 단축키를 잡을 수 없어서, 데스크톱 설정 › 키보드 단축키에
  `…/.venv/bin/python …/hermes_voice_ctl.py toggle`을 F8로 등록하면 같은 동작 (표준 라이브러리만 써서 누르면 ~50ms에 반응.
  `hermes_voice.py --toggle`도 되지만 앱 전체를 불러오느라 ~0.5초)
- **화면 없이 (SSH·서버)**: 자동으로 헤드리스 모드 — 트레이·말풍선 없이 대화 내용이 터미널에 찍히고, **Enter = F8**.
  `--headless`로 강제할 수도 있음
- 마이크는 시스템 기본 입력 장치 (폰 마이크를 쓰려면 PipeWire/PulseAudio에서 기본 입력으로 지정). 로그인 직후 소리 서버가
  아직 안 떠서 마이크를 못 열면 최대 10초 간격으로 다시 시도함
- **휴대폰 마이크**: 윈도우의 VB-Cable 대신 Five Ways 수신기(`~/Applications/five-ways/mic_receiver.py --bar`, 사용자 서비스
  `fiveways-mic.service`)가 휴대폰 소리를 PipeWire 가상 마이크 '휴대폰 마이크'(`fiveways_phone_mic`)로 넣고, 그게 기본 입력.
  자세한 건 five-ways README › 실행 (Linux) › 참고
- 처음 실행할 때 Whisper·Supertonic·Silero 모델을 내려받음 (Hugging Face·GitHub 접속 필요)

**`config.json`의 리눅스 전용 설정 (선택)**
```json
{"linux_asr_model": "small", "linux_asr_model_second": "large-v3-turbo",
 "linux_asr_device": "auto", "linux_asr_compute_type": "int8", "linux_asr_compute_type_gpu": "int8_float16"}
```
- `linux_asr_model`: 1차 인식 (빠름 `base`/`small`, 정확 `medium`/`large-v3-turbo`), `linux_asr_model_second`: 명령어 재확인용
- **자주 하는 말 힌트 + beam 5 (2026-11-22, 기본값):** `linux_asr_hotwords`(미국 증시, 앤트로픽, 위폴, 림월드, 수영구, 스트라타 …),
  `linux_asr_beam` 5. `asr_eval.py`(앱 목소리로 만든 정답 있는 문장 + 휴대폰 마이크로 녹음된 실제 TV 소리, 10·5 dB, 48개 /
  `--real`이면 저장된 실제 요청 21개도 나란히): 자주 하는 말 오류 2.8% → 1.1%('리몰드' → '림월드'), 다른 문장은 그대로(2.0%,
  '일곱 시'→'7시'뿐), 0.24 → 0.26초. 실제 녹음: '무엇을 도와드릴까요? 오늘의 소식을' → '미국 증시 오늘 소식을', '미 증시 불편하러'
  → '브리핑하라고'. 나빠진 것 하나('네가 대답하는' → '뭐가 대답하는'). 시험 문장·소음은 처음 한 번 만들어 `logs/asr_eval_clips`·`logs/asr_eval_noise.npy`에
  두고 다시 씀(TTS 목소리가 매번 조금 달라서 점수가 흔들렸음). 고정한 판: 힌트 없이 5.3% → 힌트 2.6% / 힌트+beam5 3.0% — 효과는
  힌트에서 나오고 beam 5는 차이가 잡음 수준(앞선 판들에선 3번 중 2번 더 좋았음, 0.02초 더 걸림) 'TV'를 '티비'로 적게 되는데 앱의 TV 말 처리는 둘 다 됨.
  잘못 듣는 말이 생기면 그 낱말을 힌트에 넣고 `asr_eval.py`로 다시 확인. 밤샘 개선이 배운 고침 규칙(`learned/asr_fixes.json`, 주로
  "…가 아니라 …" 정정, 윈도우와 공유)의 바른 말도 자동으로 힌트에 붙는다(최대 60낱말) (예전 15초짜리 인식은 GPU 경쟁이 아니라 큰 모델을 GPU로
  옮기기 전 작은 모델이 소음에서 같은 말을 되풀이한 것 — 옮긴 뒤로는 0.1~0.5초)
- `linux_asr_device`: 기본 `auto` = NVIDIA GPU가 있으면 GPU, 안 되면 CPU (`cpu`로 고정 가능). RTX 3060에서 재확인(large-v3-turbo)
  5초 → 0.3초, 1차(small) 1.3초 → 0.15초. Arch는 CUDA 13이라 faster-whisper가 찾는 CUDA 12 라이브러리를 venv에 pip로 둠
  (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`, requirements-linux.txt에 있음). 앱이 미리 불러 와서 LD_LIBRARY_PATH는 필요 없음
- `wake_model`: Hermes가 `~/.hermes`가 아닌 곳에 있을 때 `hey_hermes.tflite` 경로
- `strata_control_cmd`: 예 `["/path/strata_ctl.sh"]` — 마지막 인자로 `on|off|status|auto`를 받고, 상태면 `running=yes`를 출력하는 스크립트
- 깨우기 단어 모델(`hey_hermes.tflite`)을 못 찾으면 깨우기 단어만 꺼지고 F8 / Enter / `--toggle`로는 쓸 수 있음
- **Strata(35B)도 리눅스에서 (2026-11-22):** `bash linux/strata_setup.sh` — 공식 배포에서 리눅스용 Strata Control·CUDA 13 엔진만
  받고(약 675MB, SHA-256 확인) **모델은 윈도우에 받아 둔 `Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf`(22.8GB)를 그대로 씀**. 포트 8080(윈도우와 같음),
  문맥 49152(음성 인식이 GPU 1.2GB를 써서 윈도우의 53248은 안 들어감). 켜고 끄기: `bash linux/strata_ctl.sh on|off|status` —
  35B와 9B는 12GB에 같이 못 올라가서 켤 때 9B를 끄고 끌 때 다시 켬. `config.json`의 `strata_control_cmd`에 이 스크립트를 넣으면
  "스트라타 켜 줘/꺼 줘/켜져 있어?"도 됨. new-model의 선생(35B) 스크립트가 쓰는 주소도 같음. 켜는 데 약 1분, 답 쓰기 초당 약 35토큰
- `live_test.py`, `degenerate_check.py`, `close_check.py`, `approval_check.py` 같은 윈도우 실기 점검 스크립트는 윈도우용 그대로

- **로컬 지휘자 9B · Ollama (윈도우와 공유)**: `bash linux/conductor_setup.sh` — llama.cpp b11370(윈도우와 같은 빌드)을 CUDA로 빌드하고
  사용자 서비스 `conductor-9b.service`(8082)·`ollama.service`(11434)를 켬. 복사본은 만들지 않음:
  - `new-model`(학습 데이터·LoRA 어댑터·행동 메모·가이드 초안·시험 결과)은 윈도우 파티션 그대로 씀. 실행기 `serve_conductor.py`도 공용이라
    어댑터를 어느 쪽에서 바꾸든 둘 다 따라감. 기본 모델은 LM Studio의 `Qwen3.5-9B-Q6_K.gguf`
  - `loop/collect.py`는 두 OS의 Hermes 대화 기록(`state.db`)을 다 읽어 같은 `failures.jsonl`에 모음(각 줄 `"os"`, 겹치는 대화는 한 번만)
  - PC 가이드는 `skills/guides`(= `D:\HermesShared\skills`)에 같이 저장되고, `platforms:`가 다른 OS뿐인 가이드는 목록에서 뺌
  - Ollama 모델은 `C:\Users\incho\.ollama\models`를 그대로 씀(`OLLAMA_MODELS`) — 한쪽에서 받은 모델이 다른 쪽에도 보임
  - `config.json`의 `C:\Users\incho\…` 경로(`note_file` 등)는 리눅스에서 `/mnt/windows/Users/incho/…`로 읽음
  - 목소리 인식(TV 거르기)·밤새 개선 자료: `bash linux/share_with_windows.sh` — `speaker_profile.json`(등록한 목소리, 학습한
    TV·배경 소리), `learned/`, `~/.cache/speaker-id`(모델)를 윈도우 설치본에 링크. 이게 없으면 리눅스에서는 화자 확인이 꺼져
    TV 소리에 그대로 답함
  - new-model 스크립트용 리눅스 파이썬: `~/.local/share/new-model-venv` (윈도우 `.venv`는 리눅스에서 못 씀)
  - LoRA 학습용 파이썬: `~/.local/share/unsloth-venv` (윈도우 Unsloth Studio와 같은 판). 학습은
    `sh <new-model>/conductor_train/train_linux.sh …` — 그동안 9B 서버와 음성 앱을 끄고 끝나면 다시 켬

### Omarchy (Arch + Hyprland)
`bash linux/install.sh`가 Omarchy를 알아보고 알아서 맞춰 준다 (`linux/omarchy_setup.sh`, 다시 실행해도 안전).
- **패키지**: `tk portaudio ffmpeg libayatana-appindicator` (나머지 — python-gobject, playerctl, wireplumber, grim, uwsm,
  noto-fonts-cjk — 는 Omarchy에 이미 있음). 파이썬은 시스템 파이썬(3.14) 그대로, 모든 패키지에 휠이 있음
- **F8 = 말하기 시작/끊기**: Hyprland 단축키로 등록 (`hermes_voice_ctl.py toggle`). Omarchy 기본 설정에서 F8은 비어 있음
  (F9는 voxtype 받아쓰기). 이미 다른 데 쓰고 있으면 `unbind`를 넣고 알려 줌. 다른 키: `HERMES_VOICE_KEY=F7 bash linux/omarchy_setup.sh`
- **자동 시작**: `exec-once = uwsm-app -- …` (Omarchy 방식). Walker에서 "Hermes Voice"로도 실행됨
- **설정은 전부 `~/.config/hypr/hermes-voice.conf` 한 파일** (`~/.config/hypr/hyprland.conf`에 `source` 한 줄 추가).
  지우려면 그 파일과 `source` 줄만 지우면 됨. `omarchy refresh`에도 안 지워짐
- **트레이 아이콘**: Waybar 트레이 (오른쪽 위 펼치기 화살표 안). Wayland 바는 StatusNotifier만 보여서 AppIndicator 백엔드를 자동 선택
- **말풍선**: XWayland 창이라 Hyprland가 타일링하지 않고 그대로 뜸. Omarchy의 `force_zero_scaling` 때문에 HiDPI 화면에서
  작게 나오던 것을 모니터 배율만큼 키우고, 포커스된 모니터의 Waybar 아래 영역 모서리에 놓음 (`config.json`의 `"ui_scale"`로 직접 지정 가능).
  글꼴은 Noto Sans CJK KR. 설정 창은 떠 있는 창(float)으로 뜸
- **창 조작**: 앱 열기는 `uwsm-app`으로, 창 찾기·앞으로 가져오기·닫기·유튜브 키(전체화면, 앞뒤 이동)·탭 닫기(Ctrl+W)는 `hyprctl`로.
  Omarchy 웹앱(크로미움 `--app` 창, 예: YouTube)도 브라우저 창으로 인식
- **Omarchy 앱 이름**: "터미널" → `xdg-terminal-exec`, "작업관리자" → btop, "설정" → Omarchy 메뉴, "스크린샷/캡처도구" →
  `omarchy-capture-screenshot`, "메모장" → 텍스트 편집기가 없으면 `omarchy-launch-editor`
- **마이크**: Omarchy 오디오 설정(wiremix)에서 기본 입력을 고르면 그걸 씀. 휴대폰 마이크는 바 위젯 `dan.phonemic`
  (`~/.config/omarchy/plugins/dan.phonemic`, 휴대폰 아이콘 — 받는 중이면 빨간 마이크): 클릭하면 상태·입력 레벨·소리 크기·끊기. 휴대폰은 연결 번호 없이 바로 붙음
- **윈도우와 듀얼부팅 (Hermes 스킬·메모리 공유)**: `~/Hermes_Workspace`가 있으면(윈도우와 같이 쓰는 폴더) 그걸 작업 폴더로 씀.
  스킬·메모리는 두 OS가 같이 읽으므로 윈도우 명령은 그대로 두고 리눅스 명령을 옆에 적음 —
  `pc_helper.ps1` → `python3 ~/Hermes_Workspace/pc_helper_linux.py` (같은 인자), `ask_guide.ps1` → `ask_guide_linux.py`
  (윈도우 파티션 `/mnt/windows`의 `guide_server.py`를 그대로 쓰고 리눅스 규칙으로 가이드를 받음). Hermes `config.yaml`의
  `command_allowlist`에 이 리눅스 명령을 넣어야 승인 없이 돈다. Hermes 게이트웨이는 systemd 서비스라 Hyprland/Wayland 환경
  변수가 없는데, `pc_helper_linux.py`가 실행 중인 Hyprland 세션을 스스로 찾아 붙음
