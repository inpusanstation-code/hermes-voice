"""Live: '유튜브 켜줄 수 있어' must actually open YouTube (promise guard included). Nothing is played."""
import sys
import uuid

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
cases = {"크롬을 켜드릴게요.": True, "유튜브 찾아볼게요.": True, "유튜브를 열었어요.": False,
         "킥볼이요? 야구 말씀하시는 건가요?": False}
print("is_promise:", all(hv.is_promise(t) == w for t, w in cases.items()), {t: hv.is_promise(t) for t in cases})
app = hv.HermesVoice()
app.play = lambda pcm: True
spoken = []
hv.cached_speech = lambda s: (spoken.append(s), b"")[1]
sid = f"voice-{uuid.uuid4().hex[:16]}"
text = "너 그럼 유튜브 지금 좀 켜줄 수 있어"
ans = app.run_turn(text, sid)
print("reply:", repr(ans), "| promised_only:", app.promised_only)
if app.promised_only:                                   # what the session loop does
    app.promised_only = False
    ans = app.run_turn(f"방금 '{ans[:80]}'라고만 하고 실제로는 아무것도 실행하지 않았어. 원래 요청 '{text}'을 지금 도구로 "
                       "실제로 실행하고, 결과만 짧게 말해 줘.", sid)
    print("after nudge:", repr(ans))
fillers = set(hv.CONFIG["fillers_first"] + hv.CONFIG["fillers_more"] + hv.CONFIG["fillers_long"])
print("spoken:", [s for s in spoken if s not in fillers])
