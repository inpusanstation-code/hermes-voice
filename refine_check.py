"""refine.py against Typeless-onboarding-style utterances (needs Strata running).

Each case lists words that must survive and words that must be gone; the exact wording is up to the model.
"""
import sys
import time

import refine

CASES = [
    # (said, must contain, must not contain)
    ("음 저기 스탠드업 아홉시로 옮길 수 있나 어 아니다 아홉시는 안 되겠다 그냥 아홉시 반으로 하자",
     ["스탠드업", "반"], ["아니다", "음 ", "저기"]),
    ("지수한테 문자 보내 줘 오늘 회의 오후 세시로 바뀌었어 고마워 민호가 아 아니다 지수 말고 수진이한테",
     ["수진", "3시", "민호"], ["지수", "아니다"]),
    ("엄마한테 카톡으로 오늘 늦는다고 보내 줘 한 아홉시 반쯤 아 열시쯤 도착한다고",
     ["엄마", "시쯤 도착"], ["9시", "아홉"]),
    ("내 독서 목록에 위대한 개츠비 음 이름이 기억 안 나는데 해리포터 첫 번째 책 그리고 사피엔스 추가해 줘",
     ["개츠비", "해리", "사피엔스", "1."], ["음 "]),
    ("금요일 전에 할 거 메모장에 적어 줘 온라인 체크인 큰 캐리어 싸기 공항 주차 예약 아 아니다 주차 먼저 "
     "싼 자리는 금방 없어지거든 아 그리고 캐리어는 이박이니까 기내용이면 충분해",
     ["1.", "주차", "체크인", "기내용"], ["아니다", "큰 캐리어"]),
    ("어 뭐야 뉴스 정리해 달라고 몇 번을 말하냐고", ["뉴스"], ["몇 번", "달라고"]),
    ("유튜브 닫으라고 유튜브 닫으라니까", ["유튜브", "닫아"], ["라니까"]),
]

fails = 0
for said, must, never in CASES:
    t = time.time()
    out = refine.refine(said)
    dt = time.time() - t
    ok = out is not None and all(w in out for w in must) and not any(w in out for w in never)
    fails += not ok
    print(f"{'OK ' if ok else 'BAD'} {dt:4.1f}s  {said}\n          -> {out!r}")
for short in ("응", "그만", "네네"):
    if refine.refine(short) is not None:
        fails += 1
        print("BAD short word went to the model:", short)
print("all ok" if not fails else f"{fails} failed")
sys.exit(1 if fails else 0)
