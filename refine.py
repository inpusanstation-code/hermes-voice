"""Typeless-style tidy-up of what the user said, before it goes to Hermes.

The rule-based clean_utterance() removes fillers and repeats. This step asks the local model (Strata, the same
Qwen that Hermes runs on) to do what Typeless's server does with a dictation:

- drop fillers, stutters and words said twice
- when the user changes their mind ("9시, 아니 9시 반"), keep only the final version
- apply side notes ("철자는 H 없이") to the text instead of writing them down
- reorder items the user says to move ("주차 먼저"), keep short reasons in parentheses
- write phone numbers, money, times and dates in their usual written form
- turn a spoken run of three or more items into a numbered list

It never answers, never adds a request, never changes the speech level (반말/존댓말). Any failure, timeout or
suspicious output returns None and the caller keeps its rule-based result.
"""
from __future__ import annotations

import json
import re
import urllib.request

STRATA_URL = "http://127.0.0.1:8080/v1/chat/completions"
STRATA_MODEL = "qwen3.6-35b-a3b-ud-q4_k_xl"

SYSTEM_PROMPT = """너는 음성 받아쓰기 교정기다. 입력은 사용자가 음성 비서에게 한 말을 음성 인식한 원문이다.
원문을 사용자가 최종적으로 의도한 깔끔한 글로 옮겨 적어라. 너는 비서가 아니다: 질문에 답하거나 요청을 수행하지 말고, 교정한 문장만 출력해라.

규칙:
1. "음", "어", "저기", "그니까", "막" 같은 군더더기와 더듬은 말, 같은 말을 두 번 한 것은 지운다.
2. 말하다가 바꾼 것("9시로, 아 아니다 9시 반으로")은 마지막에 정한 것만 남긴다. 바꾸기 전 내용과 "아니다" 같은 말은 남기지 않는다.
3. "철자는 ~야", "아까 그거 ~라는 뜻이야" 같은 덧붙인 메모는 앞 내용을 고치는 데만 쓰고, 메모 자체는 적지 않는다.
4. "이거 먼저", "그건 빼" 처럼 순서나 항목을 바꾸라고 하면 그대로 반영한다. 짧은 이유는 괄호 안에 남긴다.
5. 세 개 이상을 나열하면 번호 목록("1. …")으로 줄을 나눈다. 두 개 이하는 문장으로 둔다. 말한 항목은 하나도 빠뜨리지 않는다(취소한 항목만 뺀다).
6. 전화번호(010-1234-5678), 금액(3만 원, $9), 시간(9시 30분), 날짜는 보통 글로 쓰는 형식으로 적는다.
7. "몇 번을 말해", "~하라고", "~해 달라니까" 같은 짜증 섞인 말투와 욕은 빼고 평범한 요청("~해 줘")으로 바꾼다.
8. 반말/존댓말과 말투는 그대로 둔다. 이름, 숫자, 장소, 조건 같은 내용은 하나도 빠뜨리거나 새로 지어내지 않는다.
9. "이름이 기억 안 나는데 ~인 거"처럼 단서로 말한 것은 이름을 짐작해 바꾸지 말고 단서 그대로 적는다(비서가 알아서 찾는다). 그 앞뒤에 말한 항목도 그대로 둔다.
10. 무슨 말인지 알 수 없을 만큼 깨진 원문은 고치지 말고 그대로 출력한다.

교정한 글만 출력하고, 설명·따옴표·머리말은 붙이지 마라."""

# A few worked pairs: the model follows examples more reliably than rules alone.
EXAMPLES = [
    ("음 저기 스탠드업 9시로 옮길 수 있나? 어 아니다 9시는 안 되겠다 그냥 9시 반으로 하자",
     "스탠드업 9시 반으로 옮길 수 있나?"),
    ("민재한테 문자 보내 줘 내 새 번호 공일공 일이삼사 오육칠팔이야 고마워 준호가 아 민재 말고 민지한테",
     "민지한테 문자 보내 줘. 내 새 번호 010-1234-5678이야. 고마워, 준호가."),
    ("금요일 전에 할 거 메모해 줘 온라인 체크인하고 큰 캐리어 싸고 공항 주차 예약 아 아니다 주차 먼저 싼 자리 금방 없어지거든 "
     "그리고 캐리어는 이박이니까 기내용이면 돼",
     "금요일 전에 할 거 메모해 줘.\n1. 공항 주차 예약 (싼 자리 금방 없어짐)\n2. 온라인 체크인\n3. 기내용 캐리어 싸기 (2박이라 충분)"),
    ("영화 목록에 인터스텔라 음 제목이 생각 안 나는데 놀란 감독 배트맨 두 번째 거 그리고 인셉션 추가해 줘",
     "영화 목록에 추가해 줘.\n1. 인터스텔라\n2. 놀란 감독 배트맨 두 번째 영화\n3. 인셉션"),
    ("어 뭐야 뉴스 정리해 달라고 몇 번을 말하냐고", "뉴스 정리해 줘."),
    ("수영구 맛집 좀 알려줘 봐 고기 말고 어 회 회 쪽으로", "수영구 회 맛집 좀 알려 줘."),
    ("내일 오후 세시 반에 치과 예약 있다고 리마인더 좀 해 주세요", "내일 오후 3시 30분에 치과 예약 있다고 리마인더 좀 해 주세요."),
]

_HANGUL_OR_WORD = re.compile(r"[가-힣A-Za-z0-9]")
_ANSWERISH = re.compile(r"^(네[,!.]|알겠습니다|물론|좋아요[,!.]|교정|원문|출력)")


def _norm(s: str) -> str:
    return re.sub(r"[^가-힣A-Za-z0-9]", "", s)


def _looks_valid(raw: str, out: str) -> bool:
    """Reject an answer instead of a transcript, a runaway, or something that lost the content."""
    if not out or not _HANGUL_OR_WORD.search(out):
        return False
    if _ANSWERISH.match(out):
        return False
    n_raw, n_out = len(_norm(raw)), len(_norm(out))
    if n_out > n_raw * 1.6 + 25:          # lists and digits rarely grow a transcript; more means it answered
        return False
    if n_raw >= 12 and n_out < n_raw * 0.25:   # kept almost nothing of a real sentence
        return False
    return True


def refine(text: str, timeout: float = 8.0, url: str = STRATA_URL, model: str = STRATA_MODEL) -> str | None:
    """Return the tidied text, or None (Strata down, slow, or an output that fails the checks)."""
    text = (text or "").strip()
    if len(_norm(text)) < 4:              # '응', '그만' and other short words need no model
        return None
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for said, written in EXAMPLES:
        messages += [{"role": "user", "content": said}, {"role": "assistant", "content": written}]
    messages.append({"role": "user", "content": text})
    body = {"model": model, "messages": messages, "stream": False, "temperature": 0, "top_k": 1,
            "max_tokens": max(64, len(text) * 2), "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer x"})
    try:
        data = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
        out = data["choices"][0]["message"]["content"]
    except Exception:
        return None
    out = re.sub(r"<think>.*?</think>", "", out or "", flags=re.S).strip().strip('"“”').strip()
    return out if _looks_valid(text, out) else None


if __name__ == "__main__":
    import sys
    import time
    for line in sys.argv[1:] or ["음 저기 내일 회의 열시로 잡아 줘 아 아니다 열한시로"]:
        t = time.time()
        out = refine(line)
        print(f"{time.time() - t:5.1f}s  {line!r}\n       -> {out!r}")
