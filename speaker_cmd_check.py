import hermes_voice as hv

cases = {"내 목소리 등록해줘": "enroll", "제 목소리 기억해": "enroll", "목소리 등록 지워줘": "reset", "목소리 구별 꺼줘": "off",
         "목소리 구별 다시 켜줘": "on", "목소리 바꿔줘": None, "유나 목소리로 해": None, "내 이름 기억해": None,
         "대화 기억하지 마": None}
bad = [(t, hv.speaker_command(t), w) for t, w in cases.items() if hv.speaker_command(t) != w]
print(f"speaker_command: {len(cases) - len(bad)}/{len(cases)} ok", *(f"\n  MISS {t!r}: {g} want {w}" for t, g, w in bad))
print("voice_command still sees '목소리 바꿔줘':", hv.voice_command("목소리 바꿔줘") is not None)
print("memory_command('대화 기억하지 마'):", hv.memory_command("대화 기억하지 마"))
