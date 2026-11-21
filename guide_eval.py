"""Run requests through the real voice path (the app's model ladder, notes, task guides, sentence check) with the
speaker muted, and print what would be said, the tools used and the time. Sessions are 'voice-test-…', so the
nightly 9B collector skips them.

    .venv/bin/python guide_eval.py "설치된 게임 뭐 있어?" "오늘 뉴스 브리핑해줘"
    .venv/bin/python guide_eval.py --no-guides "…"        # the same without the task guides (to compare)
"""
import json
import logging
import sqlite3
import sys
import time

import hermes_voice as hv

args = [a for a in sys.argv[1:] if not a.startswith("--")]
if "--no-guides" in sys.argv:
    hv.CONFIG["task_guides"] = False
app = hv.HermesVoice()
app.play = lambda pcm: True                                   # muted
spoken, notes = [], []
_remember = app.remember_spoken
app.remember_spoken = lambda t: (spoken.append(t), _remember(t))


class Grab(logging.Handler):
    def emit(self, r):
        m = r.getMessage()
        if m.startswith(("guard", "task guide", "model tier", "step up")):
            notes.append(m)


hv.log.addHandler(Grab())


def tools(sid: str) -> list[str]:
    db = sqlite3.connect(f"file:{(hv.HERMES_HOME / 'state.db').as_posix()}?mode=ro", uri=True)
    out = []
    for (tc,) in db.execute("select tool_calls from messages where session_id like ? and tool_calls is not null "
                            "order by id", (sid + "%",)):
        for c in json.loads(tc):
            f = c.get("function", {})
            a = f.get("arguments")
            a = a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)
            out.append(f"{f.get('name')} {a[:110]}")
    return out


for q in args:
    spoken.clear(), notes.clear()
    sid = f"voice-test-guide{int(time.time() * 1000) % 10**9}"
    t = time.time()
    app.run_tiered(q, sid)
    print(f"\n== {q}  ({time.time() - t:.0f}s{', no guides' if '--no-guides' in sys.argv else ''})")
    for n in notes:
        print("   ·", n[:150])
    for c in tools(sid):
        print("   tool:", c)
    print("   said:", " / ".join(spoken))
