"""Soft barge-in: classifier cases + end-to-end judge flow over real frames (ASR faked)."""
import time

import numpy as np

import hermes_voice as hv
hv.CONFIG.update(voice_barge=True, duplex_input=False)   # these sims exercise the legacy barge-in path

cases = {
    "응": "continue", "네네": "continue", "오 좋다": "continue", "아 그렇구나": "continue", "좋네요": "continue",
    "와 대박": "continue", "알겠어": "continue", "진짜?": "interrupt",
    "잠깐": "stop", "잠깐만요": "stop", "그만": "stop", "그만해": "stop", "됐어": "stop", "조용히 해": "stop",
    "아니 그거 말고 광안리 쪽으로": "interrupt", "잠깐 거기 주소 알려줘": "interrupt", "거기 몇 시까지 해": "interrupt",
    "두 번째 거 다시 말해줘": "interrupt", "근데 주차는 돼?": "interrupt", "볼륨 좀 줄여": "interrupt",
    "유나": "interrupt", "": "ignore", "...": "ignore",
    "그만해, 멈추라고": "stop", "그만해 멈추라고 했잖아": "stop", "야 좀 멈춰 봐": "stop", "취소해": "stop",
    "그만 그만": "stop", "잠깐만 그거 말고 해운대로": "interrupt", "멈춰 그리고 날씨 알려줘": "interrupt",
}
bad = [(t, hv.barge_intent(t), want) for t, want in cases.items() if hv.barge_intent(t) != want]
print(f"classifier: {len(cases) - len(bad)}/{len(cases)} ok", *(f"\n  MISS {t!r}: got {g}, want {w}" for t, g, w in bad))

app = hv.HermesVoice()
app.noise_floor = 120.0
rng = np.random.default_rng(2)


def scenario(heard: str, voiced_frames: int, turn_running: bool = True) -> dict:
    hv.transcribe = lambda audio: heard
    app.interrupt.clear()
    app.barge_text, app.barge_note, app.hold = None, "", hv.threading.Event()
    app.state, app.barge_ok = hv.SPEAKING, True
    app.turn_ctx = {"request": "수영구 돼지국밥 맛집 찾아줘", "said": ["첫 번째는 식복돼지국밥이에요.", "평점은 4.5점이에요."]}
    app.last_spoken = "첫 번째는 식복돼지국밥이에요. 평점은 4.5점이에요."
    app.play_lock.acquire()                              # "we are speaking"
    seen = {"duck": None, "hold": False}
    try:
        for _ in range(voiced_frames):
            app.on_frame((rng.standard_normal(hv.FRAME) * 1500).astype(np.int16))
            seen["duck"] = seen["duck"] or (app.duck if app.duck < 1 else None)
            seen["hold"] |= app.hold.is_set()
        if not turn_running:
            app.barge_ok = False
        for _ in range(25):
            app.on_frame((rng.standard_normal(hv.FRAME) * 50).astype(np.int16))
        t = time.time()
        while app.barge_judging and time.time() - t < 5:
            time.sleep(0.02)
    finally:
        app.play_lock.release()
    return {"ducked": seen["duck"], "paused": seen["hold"], "stopped": app.interrupt.is_set(),
            "next_msg": app.barge_text, "note": bool(app.barge_note), "duck_after": app.duck}


for heard, frames, running in [("응", 5, True), ("오 좋다", 8, True), ("잠깐", 6, True),
                               ("아니 그거 말고 광안리 쪽으로 찾아줘", 30, True),
                               ("평점은 4.5점이에요", 10, True),              # our own echo leaking through
                               ("응", 5, False)]:                            # turn ended while user spoke
    print(f"{heard!r:28} running={running!s:5} ->", scenario(heard, frames, running))
print("== '그만해' while thinking, a dip between syllables (loud, quiet, loud, loud, quiet, loud)")
hv.transcribe = lambda audio: "그만해 멈추라고"
app.interrupt.clear(); app.barge_text = None; app.state, app.barge_ok = hv.THINKING, True
for level in [1500, 1500, 500, 1500, 1500, 500, 1500, 1500]:
    app.on_frame((rng.standard_normal(hv.FRAME) * level).astype(np.int16))
for _ in range(25):
    app.on_frame((rng.standard_normal(hv.FRAME) * 50).astype(np.int16))
t = time.time()
while app.barge_judging and time.time() - t < 5:
    time.sleep(0.02)
print("  stopped:", app.interrupt.is_set(), "| sent to Hermes:", app.barge_text)
scenario("아니 그거 말고 광안리 쪽으로 찾아줘", 30)
print("note sample:", app.barge_note[:160])
