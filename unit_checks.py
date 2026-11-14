"""Quick unit checks for local command parsers and echo helpers (no audio)."""
import hermes_voice as hv

print("== echo strip (only our LAST words)")
spoken = "근처 추천 장소를 원하시면 지역을 알려주시면 그 주변에서 더 정확하게 찾아드릴게요."
for heard in ["근처 추천 장소 찾아보라니까.", "찾아드릴게요 수영구로 찾아줘", "드릴게요. 광안리 근처로", "수영구"]:
    print(f"  {heard:26} -> '{hv.strip_echo(heard, spoken)}'")

print("== conversation memory commands")
for s in ["새 대화 시작해", "다 잊어버려", "대화 기억 시간 하루로 해줘", "대화 30분 동안 기억해", "대화 계속 기억해",
          "대화 두 시간 유지해", "대화 기억하지 마", "이거 계속 기억해줘", "내 이름 기억해", "오늘 날씨 어때"]:
    print(f"  {s:20} -> {hv.memory_command(s)}")

print("== session pick")
app = hv.HermesVoice()
hv.CONFIG.update(last_session_id="voice-prev", last_session_at=__import__("time").time() - 600,
                 conversation_memory_min=60)
print("  10 min ago, keep 60  ->", app.pick_session())
hv.CONFIG.update(last_session_at=__import__("time").time() - 7200)
print("  2 h ago,   keep 60  ->", app.pick_session()[:6], "(new)")
hv.CONFIG.update(conversation_memory_min=-1)
print("  2 h ago,   keep -1  ->", app.pick_session())
