"""answer_guard.py: fixes and drops on real sentences from the 9B (2026-11-21/22 logs). No Hermes needed."""
from answer_guard import celsius, is_narration, polite, unseen_numbers

POLITE = [
    ("코스피가 10개월 만에 4,900선 아래로 떨어졌습니다.", "코스피가 10개월 만에 4,900선 아래로 떨어졌어요."),
    ("반도체 규제 우려와 AI 투자 심리 위축이 주요 원인입니다.", "반도체 규제 우려와 AI 투자 심리 위축이 주요 원인이에요."),
    ("트럼프 대통령은 거부권을 행사할 방침입니다.", "트럼프 대통령은 거부권을 행사할 방침이에요."),
    ("저는 헤르메스입니다.", "저는 헤르메스예요."),
    ("메모리가 충분합니다.", "메모리가 충분해요."),
    ("설치된 게임이 없습니다.", "설치된 게임이 없어요."),
    ("이번 주 글로벌 증시는 큰 조정을 겪었습니다.", "이번 주 글로벌 증시는 큰 조정을 겪었어요."),
    ("가격이 꽤 높습니다.", "가격이 꽤 높아요."),
    ("결과가 좋습니다!", "결과가 좋아요!"),
    ("사람이 많습니다.", "사람이 많아요."),
    ("시간이 오래 걸립니다.", "시간이 오래 걸립니다."),     # 걸리다: not in the certain list -> left alone
    ("날씨가 덥습니다.", "날씨가 덥습니다."),               # ㅂ irregular (더워요): left alone
    ("음악을 듣습니다.", "음악을 듣습니다."),               # ㄷ irregular (들어요): left alone
    ("괜찮으십니까?", "괜찮으십니까?"),
    ("문제가 있습니까?", "문제가 있어요?"),
    ("네, 잘 들었습니다.", "네, 잘 들었어요."),
    ("곧 해결됩니다.", "곧 해결돼요."),
    ("지금 23시 59분이에요.", "지금 23시 59분이에요."),
    ("습니다만 그건 아니에요.", "습니다만 그건 아니에요."),
]
NARR = [("미국 증시 관련 최신 뉴스를 찾아보겠습니다.", True), ("설치된 게임 목록을 확인해 보겠습니다.", True),
        ("현재 시세는 찾아볼게요.", True), ("바로 검색해 드릴게요.", True),
        ("나스닥이 5.3% 떨어졌고 엔비디아를 찾아보겠습니다.", False), ("림월드랑 크림슨 데저트가 있어요.", False),
        ("이 부분은 제가 확인해 봤는데 문제없어요.", False),
        ("길이를 늘리려면 설정 변경 후 새로 생성해야 하는데, 원하시면 확인해 보겠습니다.", False),
        ("이름을 정확히 말씀해 주시거나 철자를 알려 주시면 다시 찾아볼게요.", False)]
CELS = [("부산은 오늘 밤 42℉(약 5.5°C) 정도로 쌀쌀하고 맑아요.", "부산은 오늘 밤 6도 정도로 쌀쌀하고 맑아요."),
        ("최고 48℉까지 오를 거예요.", "최고 9도까지 오를 거예요."), ("기온은 4도 정도예요.", "기온은 4도 정도예요.")]
SRC = "Anthropic raised $81.3 billion in the largest IPO; shares $111.50 on Thursday, $97 Friday. 나스닥 5.28% 하락"
NUMS = [("앤트로픽 IPO는 8130억 달러를 모았어요.", ["8130억"]), ("앤트로픽은 813억 달러를 모았어요.", []),
        ("첫날 111달러로 시작해서 97달러로 떨어졌어요.", []), ("나스닥이 5.3% 떨어졌어요.", []),
        ("세 가지 소식이 있어요. 2026년 11월이에요.", []), ("다우는 4만 5천선이에요.", ["4만 5천"]), ("PC는 Windows 11이고 RTX 3060이에요.", []), ("다우는 4만 5천선이에요. 45,000", None)]

bad = 0
for src, want in POLITE:
    got = polite(src)
    bad += got != want
    print("ok " if got == want else "BAD", src, "->", got)
for s, want in NARR:
    bad += is_narration(s) != want
    print("ok " if is_narration(s) == want else "BAD", "narration" if want else "keep     ", s)
for src, want in CELS:
    got = celsius(src)
    bad += got != want
    print("ok " if got == want else "BAD", src, "->", got)
for s, want in NUMS:
    if want is None:                                  # the source has 45,000: '4만 5천' is backed
        s, want, src = s.split(" 45,000")[0], [], SRC + " Dow 45,000"
    else:
        src = SRC
    got = unseen_numbers(s, src)
    bad += got != want
    print("ok " if got == want else "BAD", s, "->", got)
from pathlib import Path
from answer_guard import Guard
g = Guard(Path("/nonexistent"), "x", "지금 여기 컴에 깔린 게임 뭐가 있니?")
for s, want in [("지금 여기 컴에 깔린 게임 뭐가 있니?", ""), ("설치된 게임은 하나예요.", "설치된 게임은 하나예요.")]:
    got = g.check(s)
    bad += got != want
    print("ok " if got == want else "BAD", "echo" if not want else "keep", s, "->", repr(got))
print("all ok" if not bad else f"{bad} wrong")
