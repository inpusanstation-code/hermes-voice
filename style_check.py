"""(1) What the cleanup makes of the report-style answer the user heard; (2) live Hermes with the new rules."""
import sqlite3
import sys
import uuid

import hermes_voice as hv

sys.stdout.reconfigure(encoding="utf-8")
db = sqlite3.connect(r"file:C:\Users\incho\AppData\Local\hermes\state.db?mode=ro", uri=True)
old = db.execute("select content from messages where session_id='voice-18c29888785a4a8c' and role='assistant' "
                 "order by id limit 1").fetchone()[0]
print("== (1) old report answer, after cleanup (first 8 sentences of", len(hv.pop_sentences(old, final=True)[0]), "):")
for s in hv.pop_sentences(old, final=True)[0][:8]:
    print("   ·", s)

print("\n== (2) live: '네가 할 수 있는 일이 뭐니' through run_turn (nothing played)")
app = hv.HermesVoice()
spoken = []
app.play = lambda pcm: True
hv.cached_speech = lambda s: (spoken.append(s), b"")[1]
app.run_turn("네가 할 수 있는 일이 뭐니", f"voice-{uuid.uuid4().hex[:16]}")
fillers = set(hv.CONFIG["fillers_first"] + hv.CONFIG["fillers_more"] + hv.CONFIG["fillers_long"])
for s in spoken:
    print("   ", "(진행)" if s in fillers else "·", s)
print("   held for '계속':", len(app.more), "sentences")
for q in ["계속", "응 계속해", "더 말해줘", "나머지도 알려줘", "계속 찾아봐", "더 싼 거 없어?"]:
    print(f"   is_more_command({q!r}) = {hv.is_more_command(q)}")
