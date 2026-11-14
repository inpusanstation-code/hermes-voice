import hermes_voice as hv

cases = {"꺼져": True, "아 그냥 꺼져": True, "꺼져요": True, "그만해": True, "이제 됐어 종료해": True, "대화 종료": True,
         "닥쳐": True, "끝": True, "잘자": True, "그만 꺼져라": True,
         "파일 꺼내줘": False, "끝났어?": False, "그만 찾고 메모장 열어": False, "컴퓨터 꺼줘": False,
         "메모장 열어봐": False, "됐어 이제 날씨 알려줘": False}
bad = [(t, hv.is_end_command(t), w) for t, w in cases.items() if hv.is_end_command(t) != w]
print(f"is_end_command: {len(cases) - len(bad)}/{len(cases)} ok", *(f"\n  MISS {t!r}: {g} want {w}" for t, g, w in bad))
