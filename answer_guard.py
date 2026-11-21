"""Check each sentence of an answer before it is spoken (2026-11-22).

The nightly collector (new-model loop/collect.py) only records these mistakes for the next LoRA; the user still
heard them. This fixes or drops them on the way to the speaker, sentence by sentence:

  narration    '미국 증시 관련 최신 뉴스를 찾아보겠습니다.' said before a tool call -> dropped (the app already says
               its own '찾아볼게요' when the tool starts)
  formal       '~했습니다', '~입니다', '~합니다' -> 해요체 ('~했어요', '~이에요', '~해요'); only endings whose
               conjugation is certain, the rest is left as it is
  fahrenheit   '42℉(약 5.5°C)' -> '6도' (Celsius)
  unseen number  after a web search, a sentence with a number that is in no tool result of this conversation
               (5% tolerance, units 억/만/billion… converted) is dropped - '8130억 달러' for the source's
               '$81.3 billion'. Same rule as collect.py's unseen_numbers (keep the two in step).
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

# ── narration before a tool call ──────────────────────────────────────────────────────────────────
_NARRATE = re.compile(
    r"^[^.!?\d]{0,40}?(찾아|알아|살펴|확인해|검색해|조회해|들여다)\s?(보겠습니다|볼게요|볼께요|보겠어요|봐\s?드릴게요|"
    r"드릴게요|드리겠습니다)[.!…~]*$"
    r"|^[^.!?\d]{0,40}?(확인|검색|조회)\s?(하겠습니다|할게요|해\s?볼게요|해\s?보겠습니다|해\s?드릴게요)[.!…~]*$")


def is_narration(s: str) -> bool:
    """Only a bare 'I'll look it up' line: a condition ('원하시면 확인해 보겠습니다', '알려 주시면 찾아볼게요') or a
    comma means the sentence says something else too, so it stays."""
    s = s.strip()
    return bool(_NARRATE.match(s)) and "," not in s and not re.search(r"(면|시면|으면)\s", s)


# ── 합니다체 -> 해요체 ──────────────────────────────────────────────────────────────────────────────
_END = r"(?=[.!?…~,\s]|$)"
_HANGUL0 = 0xAC00
# ㅂ니다 verbs whose 해요 form is certain
_B_NIDA = {"합": "해", "됩": "돼", "갑": "가", "납": "나", "봅": "봐", "줍": "줘", "옵": "와", "냅": "내", "씁": "써",
           "랍": "라", "팝": "팔"}
_SAFE_JONG = {1, 2, 6, 9, 10, 16, 18, 20, 22, 23, 25, 26, 27}   # ㄱ ㄲ ㄶ ㄺ ㄻ ㅁ ㅄ ㅆ ㅈ ㅊ ㅌ ㅍ ㅎ (no ㄷ/ㅂ/ㅅ irregulars)
_BRIGHT = {0, 2, 8}                                                 # ㅏ ㅑ ㅗ -> 아요


def _parts(ch: str) -> tuple[int, int] | None:
    c = ord(ch) - _HANGUL0
    return (c // 28 % 21, c % 28) if 0 <= c < 11172 else None


def polite(s: str) -> str:
    def seumnida(m: re.Match) -> str:
        stem, q = m.group(1), m.group(2) == "까"
        p = _parts(stem)
        if not p or p[1] not in _SAFE_JONG:
            return m.group(0)
        tail = "어요" if p[1] == 20 or p[0] not in _BRIGHT else "아요"   # 있/했/겠 (ㅆ) -> 어요
        return stem + tail + ("?" if q or m.group(3) else "")

    s = re.sub(r"([가-힣])습니(다|까)(\?)?" + _END, seumnida, s)

    def ipnida(m: re.Match) -> str:
        prev = m.group(1)
        p = _parts(prev)
        return prev + ("이에요" if p is None or p[1] else "예요")
    s = re.sub(r"(\S)입니다" + _END, ipnida, s)
    s = re.sub(r"([가-힣])니다" + _END, lambda m: _B_NIDA[m.group(1)] + "요" if m.group(1) in _B_NIDA else m.group(0), s)
    return s


# ── Fahrenheit -> Celsius ───────────────────────────────────────────────────────────────────────────
_F = re.compile(r"(?:화씨\s?)?(-?\d+(?:\.\d+)?)\s?(?:℉|°\s?F\b|도\s?\(화씨\))")
_C_AFTER = re.compile(r"\s*\(\s*(?:약|섭씨)?\s*-?\d+(?:\.\d+)?\s?(?:°\s?C|℃|도)\s*\)")


def celsius(s: str) -> str:
    if not _F.search(s):
        return s
    s = _F.sub(lambda m: f"{round((float(m.group(1)) - 32) * 5 / 9)}도", s)
    return _C_AFTER.sub("", s)


# ── numbers that no tool result backs ───────────────────────────────────────────────────────────────
NUM = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(조|억|만|천|trillion|billion|million|thousand|[TBMK]\b)?", re.I)
SCALE = {"조": 1e12, "억": 1e8, "만": 1e4, "천": 1e3, "trillion": 1e12, "billion": 1e9, "million": 1e6,
         "thousand": 1e3, "t": 1e12, "b": 1e9, "m": 1e6, "k": 1e3}


_KCHAIN = re.compile(r"(?:\d+(?:\.\d+)?\s?(?:조|억|만|천)\s?)+(?:\d+(?:\.\d+)?(?![\d.]))?")
_KUNIT = re.compile(r"(\d+(?:\.\d+)?)\s?(조|억|만|천)?")
_DATE_TIME = re.compile(r"\s?(월|일|시|분|초)")


def _numbers(text: str, answer: bool = False) -> list[tuple[str, float, float]]:
    """(as written, the number, the number times its unit). '4만 5천' is one number (45000)."""
    out = []

    def chain(m: re.Match) -> str:
        total = sum(float(a) * SCALE.get(u, 1) for a, u in _KUNIT.findall(m.group(0)))
        out.append((m.group(0).strip(), total, total))
        return " "
    text = _KCHAIN.sub(chain, text)
    for m in NUM.finditer(text):
        if _DATE_TIME.match(text, m.end()) and not m.group(2):   # 11월, 9시 30분: dates and times, not facts
            continue
        if answer and re.search(r"[A-Za-z]\s?$", text[:m.start()]):   # Windows 11, RTX 3060: part of a name
            continue
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        out.append((m.group(0).strip(), v, v * SCALE.get((m.group(2) or "").lower(), 1)))
    return out


def unseen_numbers(answer: str, sources: str) -> list[str]:
    have = {x for _, a, b in _numbers(sources) for x in (a, b) if x}
    bad = []
    for text, raw, scaled in _numbers(answer, answer=True):
        whole = "." not in text.split()[0]
        if raw == scaled and (raw <= 10 and whole or 1900 <= raw <= 2100 and whole):
            continue                                   # 첫째·세 가지 같은 작은 수와 연도는 빼고
        if not any(abs(x - v) <= 0.05 * max(abs(x), 1e-9) for v in (raw, scaled) for x in have):
            bad.append(text)
    return bad


def session_sources(state_db: Path, session_id: str) -> str:
    """Tool results of this conversation (Hermes writes a tool result before the answer that uses it starts
    streaming). Not earlier answers: a wrong number said once would then pass every time after. Read-only;
    '' when the conversation isn't there (yet)."""
    try:
        db = sqlite3.connect(f"file:{state_db.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            rows = db.execute("select content from messages where session_id=? and role='tool' "
                              "and content is not null order by id desc limit 60", (session_id,)).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return ""
    return " ".join(r[0] for r in rows)


def _plain(s: str) -> str:
    return re.sub(r"[\s.,!?~…'\"]", "", s or "")


class Guard:
    """One turn's sentence check. web_used() when a web tool starts; check(s) -> the sentence to speak or ''."""

    def __init__(self, state_db: Path, session_id: str, request: str, log=None):
        self.db, self.sid, self.request, self.log = state_db, session_id, request, log
        self.web = False
        self.dropped: list[tuple[str, str]] = []       # (why, sentence)

    def web_used(self) -> None:
        self.web = True

    def _drop(self, why: str, s: str) -> str:
        self.dropped.append((why, s))
        if self.log:
            self.log.info("guard: not spoken (%s): %s", why, s[:160])
        return ""

    def check(self, s: str) -> str:
        if is_narration(s):
            return self._drop("narration", s)
        if _plain(s) and _plain(s) == _plain(self.request.split("[")[0]):   # the 9B reading the question back
            return self._drop("the user's own question", s)
        out = celsius(polite(s))
        if self.web and NUM.search(out):
            src = session_sources(self.db, self.sid)
            if src:
                bad = unseen_numbers(out, src + " " + self.request)
                if bad:
                    return self._drop(f"number not in the search result: {', '.join(bad)}", out)
        if out != s and self.log:
            self.log.info("guard: %s -> %s", s[:120], out[:120])
        return out
