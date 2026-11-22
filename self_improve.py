"""Nightly self-improvement: learn from the day's conversations, carefully.

    python self_improve.py --run        learn from the last 24 h and apply what passes the checks
    python self_improve.py --dry-run    the same, but change nothing (prints what it would do)
    python self_improve.py --report     what the last run changed
    python self_improve.py --rollback   undo the last run

What it learns
  1. Misheard words. The day's phrases are transcribed again with Whisper (slow, more accurate - fine at night).
     A sound-alike word that Qwen keeps getting wrong the same way (2+ times), or that the user corrected
     ('연암이 아니라 연합'), becomes a fix rule in learned/asr_fixes.json (fix_asr() applies them).
     Guards: Whisper never produced the 'wrong' phrase anywhere; at most 5 new rules a night.
  2. The voice check (user vs TV). A test set of clearly-user / clearly-TV clips is kept in learned/testset
     (copies: utterances rotate after 200). New user samples come only from clips NOT in the test set, and only
     through SpeakerID.learn_user (judged by the enrollment lines). Thresholds move at most +-0.04 and only when
     the test set gets better on one side and no worse on the other.
  3. The local 9B's mistakes. new-model's loop/collect.py reads the 9B's real conversations and appends the bad
     turns (offered instead of doing, formal speech, a number not in the search result, …) to
     new-model/data/loop/failures.jsonl, the material for its next LoRA. Only adds data; nothing to roll back.
     When enough has built up to be worth training (train_readiness), it says so once: a desktop notification
     that night and, at the start of the next conversation, Hermes says it instead of the greeting.
Every applied run backs up what it touches (learned/backups/<stamp>) and is listed in learned/history.json.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

APP_DIR = Path(__file__).resolve().parent
LEARNED = APP_DIR / "learned"
TESTSET_DIR = LEARNED / "testset"
TESTSET = LEARNED / "testset.json"
FIXES = LEARNED / "asr_fixes.json"
HISTORY = LEARNED / "history.json"
STATE = LEARNED / "state.json"
BACKUPS = LEARNED / "backups"
LOG = APP_DIR / "logs" / "hermes-voice.log"
UTTER = APP_DIR / "logs" / "utterances"
CONFIG_PATH = APP_DIR / "config.json"
NOTICE = LEARNED / "pending_notice.json"   # said once at the start of the next conversation, then removed
TRAIN_CASES, TRAIN_RATE = 40, 0.15         # defaults for config.json train_notify_cases / train_notify_rate
PROFILE = APP_DIR / "speaker_profile.json"

MAX_NEW_FIXES = 5
MAX_WHISPER = 80               # phrases re-transcribed per night (~7 s each on the CPU)
TEST_MAX = 80                  # per label
TUNE_KEYS = {"speaker_min_sim": (0.04, 0.01), "speaker_margin": (0.04, 0.02)}   # +-range, step
PROTECT = {"네", "응", "아니", "그거", "이거", "저거", "그래", "뭐", "왜", "어", "아", "음", "좀", "다", "또", "이제"}

_out: list[str] = []


def say(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    _out.append(line)
    try:
        with (APP_DIR / "logs" / "self_improve.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def norm(s: str) -> str:
    return re.sub(r"[^\w가-힣]", "", s or "").lower()


def _jamo(s: str) -> str:
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out += [chr(0x1100 + c // 588), chr(0x1161 + (c % 588) // 28)] + ([chr(0x11A7 + c % 28)] if c % 28 else [])
        else:
            out.append(ch)
    return "".join(out)


def sound_alike(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _jamo(norm(a)), _jamo(norm(b))).ratio()


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def read_wav(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


# ── what happened today ───────────────────────────────────────────────────────────────────────────────
_TS = r"(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)"
_ASR = re.compile(_TS + r",\d+ INFO ASR [\d.]+s \((?P<dur>[\d.]+)s audio\)(?: \[[^\]]+\])?: (?P<text>.*)$")
_TERMFIX = re.compile(_TS + r",\d+ INFO term fix of the last request: '(?P<a>.*)' -> '(?P<b>.*)'$")
_PUSHBACK = re.compile(_TS + r",\d+ INFO pushback on the last answer")


def _epoch(ts: str) -> float:
    return time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S"))


def collect(since: float) -> dict:
    asr, termfix, pushback = [], [], []
    try:
        size = LOG.stat().st_size
        with LOG.open("rb") as f:
            f.seek(max(0, size - 30_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        for rx, bucket in ((_ASR, asr), (_TERMFIX, termfix), (_PUSHBACK, pushback)):
            m = rx.match(line)
            if m and _epoch(m.group("ts")) >= since:
                bucket.append(m)
                break
    files = []
    for p in UTTER.glob("*.wav"):
        t = p.stat().st_mtime
        if t < since:
            continue
        name = p.name
        kind = "tv" if "other-voice" in name else "over" if "-over-" in name else "enroll" if "enroll" in name else "user"
        best = min(asr, key=lambda m: abs(_epoch(m.group("ts")) - t), default=None)
        text = best.group("text") if best and abs(_epoch(best.group("ts")) - t) <= 4 else ""
        files.append({"path": p, "t": t, "kind": kind, "text": text})
    files.sort(key=lambda f: f["t"])
    push_times = [_epoch(m.group("ts")) for m in pushback]
    for f in files:                                   # pushed back on within a minute: the request was probably misheard
        f["pushed"] = any(0 < pt - f["t"] < 60 for pt in push_times)
    return {"files": files, "termfix": [(m.group("a"), m.group("b")) for m in termfix]}


# ── 1. misheard words ─────────────────────────────────────────────────────────────────────────────────
def whisper(path: Path, hv) -> str:
    try:
        return hv._hex_transcribe(str(path), hv.CONFIG.get("asr_model_second") or "whisper_large_v3_turbo")
    except Exception:
        return ""


def _tokens(s: str) -> list[str]:
    return [t for t in re.split(r"[\s,.?!…~]+", s or "") if t]


def learn_fixes(data: dict, hv, dry: bool) -> tuple[list[dict], dict]:
    pairs: dict[str, Counter] = defaultdict(Counter)
    examples: dict[str, list] = defaultdict(list)
    whisper_texts: list[str] = []
    stats = {"compared": 0, "agree": 0}
    cands = [f for f in data["files"] if f["kind"] in ("user", "over") and f["text"]][-MAX_WHISPER:]
    for f in cands:
        dur = len(read_wav(f["path"])) / 16000
        if not 1.0 <= dur <= 15:
            continue
        w = whisper(f["path"], hv)
        f["whisper"] = w
        if not w or re.search(r"[A-Za-z]{5,}", w):         # Whisper's own garbage on noise
            continue
        whisper_texts.append(norm(w))
        stats["compared"] += 1
        q_tok, w_tok = _tokens(f["text"]), _tokens(w)
        if difflib.SequenceMatcher(None, norm(f["text"]), norm(w)).ratio() >= 0.9:
            stats["agree"] += 1
        sm = difflib.SequenceMatcher(None, q_tok, w_tok, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op != "replace" or i2 - i1 > 3 or j2 - j1 > 3:
                continue
            qa, wa = " ".join(q_tok[i1:i2]), " ".join(w_tok[j1:j2])
            if not (re.search(r"[가-힣]", qa) and re.search(r"[가-힣]", wa)) or norm(qa) == norm(wa):
                continue
            if len(norm(qa)) < 2 or norm(qa) in PROTECT or sound_alike(qa, wa) < 0.45:
                continue
            pairs[norm(qa)][wa] += 1
            examples[norm(qa)].append(f"{f['text']} || {w}")
    for a, b in data["termfix"]:                          # the user's own corrections weigh double
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, _tokens(a), _tokens(b)).get_opcodes():
            if op == "replace" and i2 - i1 <= 3:
                qa, wa = " ".join(_tokens(a)[i1:i2]), " ".join(_tokens(b)[j1:j2])
                if len(norm(qa)) >= 2 and norm(qa) not in PROTECT:
                    pairs[norm(qa)][wa] += 2
                    examples[norm(qa)].append(f"(사용자 정정) {a} -> {b}")
    existing = {r["wrong_key"] for r in load_json(FIXES, [])}
    new = []
    for key, cnt in sorted(pairs.items(), key=lambda kv: -sum(kv[1].values())):
        total = sum(cnt.values())
        right, n = cnt.most_common(1)[0]
        if total < 2 or n < 0.7 * total or key in existing:
            continue
        if any(key in wt for wt in whisper_texts):        # Whisper also says it somewhere: a real word
            continue
        wrong_surface = next((e.split(" || ")[0] for e in examples[key] if " || " in e), key)
        new.append({"wrong_key": key, "right": right, "count": total, "added": time.strftime("%Y-%m-%d %H:%M"),
                    "example": examples[key][0][:160]})
        if len(new) >= MAX_NEW_FIXES:
            break
    return new, stats


# ── 2. the voice check ────────────────────────────────────────────────────────────────────────────────
def evaluate(sp, items: list[dict], hv, overrides: dict | None = None) -> tuple[float, float, int, int]:
    """(user accepted %, TV rejected %, n user, n tv) on the test set with the current profile."""
    saved = {k: hv.CONFIG[k] for k in (overrides or {})}
    hv.CONFIG.update(overrides or {})
    try:
        u_ok = u_n = t_ok = t_n = 0
        for it in items:
            p = LEARNED / it["file"]
            if not p.exists():
                p = Path(it.get("_src") or "")          # dry run: the clip was not copied, read the original
                if not p.is_file():
                    continue
            ok, _, _ = sp.check(read_wav(p))
            if it["label"] == "user":
                u_n += 1
                u_ok += ok
            else:
                t_n += 1
                t_ok += not ok
        return (u_ok / u_n if u_n else 1.0), (t_ok / t_n if t_n else 1.0), u_n, t_n
    finally:
        hv.CONFIG.update(saved)


def grow_testset(data: dict, sp, hv, dry: bool) -> tuple[list[dict], list[dict]]:
    """Add today's clearly-labelled clips; returns (test items, training candidates for the user voice).
    Alternating clips go to test / training so the test set never grades what was learned from it."""
    items = load_json(TESTSET, [])
    have = {it.get("src") for it in items}
    train, add_u, add_t = [], [], []
    for f in data["files"]:
        if f["path"].name in have:
            continue
        audio = read_wav(f["path"])
        dur = len(audio) / 16000
        if f["kind"] == "user" and not f["pushed"] and 2 <= dur <= 12 and f.get("whisper") and \
                difflib.SequenceMatcher(None, norm(f["text"]), norm(f["whisper"])).ratio() >= 0.75:
            (add_u if len(add_u) <= len(train) else train).append(f)       # clean, agreed, not pushed back on
        elif f["kind"] == "tv" and 2 <= dur <= 15:
            e = sp.embed(audio)
            if e is not None and sp._sim(e, sp.user) < 0.55:
                add_t.append(f)
    for label, group in (("user", add_u[:10]), ("tv", add_t[:10])):
        for f in group:
            name = time.strftime("%m%d", time.localtime(f["t"])) + "-" + f["path"].name
            if not dry:
                TESTSET_DIR.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f["path"], TESTSET_DIR / name)
            items.append({"file": f"testset/{name}", "label": label, "src": f["path"].name,
                          "text": f.get("whisper") or f["text"], "added": time.strftime("%Y-%m-%d"),
                          **({"_src": str(f["path"])} if dry else {})})
    for label in ("user", "tv"):                          # keep the newest TEST_MAX of each
        mine = [it for it in items if it["label"] == label]
        for old in mine[:-TEST_MAX]:
            items.remove(old)
            if not dry:
                (LEARNED / old["file"]).unlink(missing_ok=True)
    return items, train


def tune(sp, items, hv, base: tuple) -> dict:
    """The best small threshold move: better on one side, no worse on the other (needs 10+ of each)."""
    u0, t0, nu, nt = base
    if nu < 10 or nt < 10:
        return {}
    best, best_gain = {}, 0
    grids = {k: [round(hv.CONFIG[k] + d * step, 3) for d in range(-int(rng / step), int(rng / step) + 1)]
             for k, (rng, step) in TUNE_KEYS.items()}
    for a in grids["speaker_min_sim"]:
        for b in grids["speaker_margin"]:
            ov = {"speaker_min_sim": a, "speaker_margin": b}
            u, t, _, _ = evaluate(sp, items, hv, ov)
            gain = round((u - u0) * nu) + round((t - t0) * nt)
            if u >= u0 and t >= t0 and gain >= 2 and gain > best_gain:
                best, best_gain = ov, gain
    return best


def collect_9b_failures(pc, dry: bool) -> dict:
    """Run new-model's collector; {'turns': n, 'failures': n} or {'skipped': why}."""
    script = pc.NEW_MODEL / "loop" / "collect.py"
    if not (script.exists() and Path(pc.NEW_MODEL_PY).exists()):
        say("9B failures: new-model or its python not found, skipped")
        return {"skipped": "new-model not found"}
    if dry:
        say(f"9B failures: would run {script}")
        return {"skipped": "dry run"}
    try:
        r = subprocess.run([str(pc.NEW_MODEL_PY), "-B", str(script)], cwd=str(pc.NEW_MODEL), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        say(f"9B failures: collect.py did not run: {e}")
        return {"skipped": str(e)[:200]}
    for line in (r.stdout or "").splitlines()[:12]:
        say("  " + line)
    m = re.search(r"turns checked (\d+), failures (\d+)", r.stdout or "")
    if r.returncode or not m:
        say(f"9B failures: collect.py failed (exit {r.returncode}): {(r.stderr or '')[-300:]}")
        return {"skipped": f"exit {r.returncode}"}
    return {"turns": int(m.group(1)), "failures": int(m.group(2))}


def timing_summary(since: float) -> dict:
    """Where the day's turns spent their time (logs/turns.jsonl, one line per turn). Medians in seconds; the three
    slowest with their stages. The wait for the real answer is first_answer_audio (first_audio is the filler)."""
    rows = []
    try:
        with (APP_DIR / "logs" / "turns.jsonl").open(encoding="utf-8") as f:
            for l in f:
                try:
                    r = json.loads(l)
                except ValueError:
                    continue
                if time.mktime(time.strptime(r["at"], "%Y-%m-%d %H:%M:%S")) >= since and not r.get("interrupted"):
                    rows.append(r)
    except OSError:
        return {"turns": 0}
    if not rows:
        return {"turns": 0}

    def med(key):
        v = sorted(r[key] for r in rows if isinstance(r.get(key), (int, float)))
        return round(v[len(v) // 2], 1) if v else None
    slow = sorted(rows, key=lambda r: -(r.get("first_answer_audio") or r.get("total") or 0))[:3]
    return {"turns": len(rows), "first_answer_audio": med("first_answer_audio"), "total": med("total"),
            "asr": med("asr"), "tool_sec": med("tool_sec"), "tts": med("tts"),
            "slowest": [{"request": r["request"][:60], "model": r.get("model"), "wait": r.get("first_answer_audio"),
                         "total": r.get("total"), "before_first_tool": (r["tools"][0]["at"] if r.get("tools") else None),
                         "tools": [f"{t['tool']} {t['sec']}s" for t in r.get("tools", [])]} for r in slow]}


def current_adapter(pc) -> str:
    """The adapter the 9B server loads (ADAPTER in new-model's serve_conductor.py), e.g. 'conductor_v2'."""
    try:
        text = (pc.NEW_MODEL / "conductor_train" / "serve_conductor.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'^ADAPTER\s*=.*?"lora"\s*/\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else ""


def train_readiness(pc, update: bool = True) -> dict:
    """Is it worth training the 9B's next LoRA? Counts trainable 'habit' cases collected since the adapter in
    use was set (a new adapter starts the count again) and the 9B's failure rate over the last 7 nights.
    ready = enough cases AND the rate says the 9B still gets things wrong often enough to matter."""
    cfg = load_json(CONFIG_PATH, {})
    need, min_rate = int(cfg.get("train_notify_cases", TRAIN_CASES)), float(cfg.get("train_notify_rate", TRAIN_RATE))
    rows = []
    try:
        with (pc.NEW_MODEL / "data" / "loop" / "failures.jsonl").open(encoding="utf-8") as f:
            rows = [json.loads(l) for l in f if l.strip()]
    except (OSError, json.JSONDecodeError):
        pass
    st, adapter = load_json(STATE, {}), current_adapter(pc)
    if st.get("train_adapter") != adapter:                # a new adapter: only what it gets wrong counts
        first = "train_adapter" not in st                  # (the first time, everything so far is the current one's)
        st.update(train_adapter=adapter, train_rows_at_adapter=0 if first else len(rows), train_notified_cases=0)
        if update:
            save_json(STATE, st)
    new = [r for r in rows[st.get("train_rows_at_adapter", 0):] if r.get("train_ok") and r.get("kind") == "habit"]
    week = time.time() - 7 * 86400
    nights = [h["nine_b"] for h in load_json(HISTORY, [])
              if isinstance(h.get("nine_b"), dict) and "turns" in h["nine_b"] and time.mktime(time.strptime(h["at"], "%Y-%m-%d %H:%M")) >= week]
    turns, fails = sum(n["turns"] for n in nights), sum(n["failures"] for n in nights)
    rate = fails / turns if turns else 0.0
    kinds = Counter(w for r in new for w in r.get("why", []))
    return {"adapter": adapter, "cases": len(new), "need": need, "rate": rate, "min_rate": min_rate, "turns": turns,
            "kinds": kinds.most_common(4), "ready": len(new) >= need and rate >= min_rate,
            "notified": st.get("train_notified_cases", 0)}


KIND_KO = {"formal": "합니다체", "listy": "목록처럼 말하기", "narrate": "'찾아보겠습니다' 말하기", "offer": "할 일을 되묻기",
           "promise": "말만 하고 안 하기", "no_search": "검색 안 하기", "no_local": "PC 확인 안 하기",
           "ask_user": "확인을 떠넘기기", "cjk": "한자 섞기", "fahrenheit": "화씨", "unseen_number": "없는 숫자 말하기"}


def readiness_text(r: dict) -> str:
    top = ", ".join(KIND_KO.get(k, k) for k, _ in r["kinds"][:3])
    return (f"로컬 9B가 고칠 점이 {r['cases']}개 모였어요. 최근 일주일 답의 {round(r['rate'] * 100)}퍼센트에 문제가 있었고, "
            f"많은 건 {top} 순이에요. 이제 새로 학습할 만해요. 학습은 서너 시간 걸리고 그동안 9B는 쉬어요.")


def notify_if_ready(pc) -> dict:
    """Says 'time to train' once per {need} new cases: a desktop notification now, a spoken line next conversation."""
    r = train_readiness(pc)
    say(f"9B training: {r['cases']}/{r['need']} new cases since {r['adapter'] or '?'}, failure rate "
        f"{r['rate']:.0%} over {r['turns']} turns this week (needs {r['min_rate']:.0%})")
    if not r["ready"] or r["cases"] < r["notified"] + r["need"]:
        return r
    text = readiness_text(r)
    save_json(NOTICE, {"at": time.strftime("%Y-%m-%d %H:%M"), "text": text})
    st = load_json(STATE, {})
    st["train_notified_cases"] = r["cases"]
    save_json(STATE, st)
    if not pc.IS_WIN:
        try:
            subprocess.run(["notify-send", "-a", "Hermes Voice", "-u", "critical", "-t", "0",
                            "로컬 9B 학습할 때가 됐어요",
                            text + "\n\n밤에 터미널에서: cd \"" + str(pc.NEW_MODEL) + "\" && sh conductor_train/run_v4_chain_linux.sh"
                            "\n(정답 쓰기 → 학습 → v2와 비교, 3~4시간. 어댑터는 점수를 보고 직접 바꿈)"],
                           timeout=10, check=False)
        except OSError as e:
            say(f"  notify-send failed: {e}")
    say("  told the user: " + text)
    return {**r, "notified_now": True}


# ── run / report / rollback ───────────────────────────────────────────────────────────────────────────
def run(dry: bool) -> dict:
    sys.path.insert(0, str(APP_DIR))
    import hermes_voice as hv                             # the app's own ASR, speaker check and settings
    if dry:
        hv.SpeakerID.save = lambda self: None
    LEARNED.mkdir(exist_ok=True)
    since = time.time() - 86400
    say(f"self-improve {'(dry run) ' if dry else ''}start")
    data = collect(since)
    say(f"phrases: {sum(f['kind'] in ('user', 'over') for f in data['files'])} user, "
        f"{sum(f['kind'] == 'tv' for f in data['files'])} rejected (TV), {len(data['termfix'])} corrections")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = BACKUPS / stamp
    if not dry:
        backup.mkdir(parents=True, exist_ok=True)
        for p in (PROFILE, FIXES, TESTSET):
            if p.exists():
                shutil.copy2(p, backup / p.name)
        cfg = load_json(CONFIG_PATH, {})
        save_json(backup / "config_keys.json", {k: cfg.get(k) for k in TUNE_KEYS})
    changes, summary = [], []

    # 1. misheard words
    new_fixes, st = learn_fixes(data, hv, dry)
    say(f"Whisper re-check: {st['compared']} phrases, {st['agree']} agreed with Qwen")
    for r in new_fixes:
        say(f"  new fix: '{r['wrong_key']}' -> '{r['right']}' (x{r['count']}) e.g. {r['example']}")
        changes.append({"type": "asr_fix", **r})
        summary.append(f"'{r['wrong_key']}'를 '{r['right']}'로 고치는 규칙")
    if new_fixes and not dry:
        save_json(FIXES, load_json(FIXES, []) + new_fixes)

    # 2. the voice check
    sp = hv.SpeakerID()
    if sp.enrolled:
        items, train = grow_testset(data, sp, hv, dry)
        base = evaluate(sp, items, hv)
        say(f"test set: {base[2]} user / {base[3]} TV clips; user accepted {base[0]:.0%}, TV rejected {base[1]:.0%}")
        profile_mtime = PROFILE.stat().st_mtime if PROFILE.exists() else 0
        user_auto_before = list(sp.user_auto)
        learned = sum(sp.learn_user(read_wav(f["path"])) for f in train[:8])
        if learned:
            after = evaluate(sp, items, hv)
            if after[0] + 1e-9 < base[0] or after[1] < base[1] - (1 / max(1, base[3])):
                sp.user_auto = user_auto_before            # it got worse: keep the old profile
                if not dry:
                    sp.save()
                say(f"  learned {learned} user samples but the test set got worse "
                    f"({after[0]:.0%}/{after[1]:.0%}): reverted")
            else:
                say(f"  learned {learned} user samples (test {after[0]:.0%}/{after[1]:.0%})")
                changes.append({"type": "user_samples", "count": learned})
                summary.append(f"내 목소리 샘플 {learned}개")
                base = after
        if PROFILE.exists() and PROFILE.stat().st_mtime != profile_mtime and not learned:
            say("  (the app changed the voice profile meanwhile; left as is)")
        if not dry:
            save_json(TESTSET, items)
        best = tune(sp, items, hv, base)
        if best:
            cfg = load_json(CONFIG_PATH, {})
            old = {k: cfg.get(k, hv.CONFIG[k]) for k in best}
            u, t, _, _ = evaluate(sp, items, hv, best)
            say(f"  threshold tune {old} -> {best}: user {base[0]:.0%}->{u:.0%}, TV {base[1]:.0%}->{t:.0%}")
            changes.append({"type": "thresholds", "old": old, "new": best})
            summary.append("목소리 구별 기준 " + ", ".join(f"{old[k]}→{best[k]}" for k in best))
            if not dry:
                cfg.update(best)
                save_json(CONFIG_PATH, cfg)
    else:
        say("voice not enrolled: skipping the voice check")

    # 3. the local 9B's mistakes -> new-model's training material (appends only, so a dry run skips it)
    collected = collect_9b_failures(hv.pc, dry)
    # 4. where the day's turns spent their time (read only)
    timing = timing_summary(since)
    if timing.get("turns"):
        say(f"timing: {timing['turns']} turns, answer heard after {timing['first_answer_audio']}s (median), "
            f"total {timing['total']}s; ASR {timing['asr']}s, tools {timing['tool_sec']}s, TTS {timing['tts']}s")
        for r in timing["slowest"]:
            say(f"  slow: {r['wait']}s / {r['total']}s [{r['model']}] before 1st tool {r['before_first_tool']}s, "
                f"tools {r['tools']} | {r['request']}")
    entry = {"at": time.strftime("%Y-%m-%d %H:%M"), "dry": dry, "changes": changes, "nine_b": collected, "timing": timing,
             "summary": ("어젯밤 학습으로 " + ", ".join(summary) + "을(를) 추가하거나 고쳤어요.") if summary
             else "어젯밤 학습에서는 바꿀 만한 게 없었어요.",
             "backup": f"backups/{stamp}" if not dry else None}
    if collected.get("failures"):
        entry["summary"] += f" 로컬 9B 답 {collected['turns']}개 중에 고칠 점이 있는 {collected['failures']}개를 학습 자료로 모았어요."
    if timing.get("turns") and timing.get("first_answer_audio") is not None:
        entry["summary"] += (f" 어제 대화 {timing['turns']}번은 대답이 들리기 시작할 때까지 보통 "
                             f"{round(timing['first_answer_audio'])}초 걸렸어요.")
    if not dry:
        if not changes:
            shutil.rmtree(backup, ignore_errors=True)
            entry["backup"] = None
        hist = load_json(HISTORY, [])
        save_json(HISTORY, (hist + [entry])[-60:])
        st_ = load_json(STATE, {})
        st_["last_run_day"] = time.strftime("%Y-%m-%d")
        save_json(STATE, st_)
        try:                                              # after the history: the weekly rate counts tonight too
            notify_if_ready(hv.pc)
        except Exception as e:                            # the notice must never break the nightly run
            say(f"9B training notice failed: {e}")
    say("self-improve done: " + entry["summary"])
    return entry


def report() -> str:
    hist = [h for h in load_json(HISTORY, []) if not h.get("dry")]
    if not hist:
        return "아직 학습한 기록이 없어요."
    h = hist[-1]
    return f"{h['at']} 학습: " + h["summary"] + (" (되돌렸어요)" if h.get("rolled_back") else "")


def rollback() -> str:
    hist = load_json(HISTORY, [])
    for h in reversed(hist):
        if h.get("dry") or h.get("rolled_back") or not h.get("backup"):
            continue
        b = LEARNED / h["backup"]
        if not b.exists():
            return "되돌릴 백업을 찾지 못했어요."
        for name, dest in (("speaker_profile.json", PROFILE), ("asr_fixes.json", FIXES), ("testset.json", TESTSET)):
            src = b / name
            if src.exists():
                shutil.copy2(src, dest)
            elif dest == FIXES and dest.exists():
                dest.unlink()                             # there were no fixes before that run
        keys = load_json(b / "config_keys.json", {})
        if keys:
            cfg = load_json(CONFIG_PATH, {})
            for k, v in keys.items():
                if v is None:
                    cfg.pop(k, None)
                else:
                    cfg[k] = v
            save_json(CONFIG_PATH, cfg)
        h["rolled_back"] = time.strftime("%Y-%m-%d %H:%M")
        save_json(HISTORY, hist)
        return f"{h['at']}에 학습한 내용을 되돌렸어요."
    return "되돌릴 학습 기록이 없어요."


def due(now: float | None = None) -> bool:
    """03:00-06:00, not yet today."""
    lt = time.localtime(now or time.time())
    return 3 <= lt.tm_hour < 6 and load_json(STATE, {}).get("last_run_day") != time.strftime("%Y-%m-%d", lt)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", action="store_true")
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--report", action="store_true")
    g.add_argument("--rollback", action="store_true")
    a = ap.parse_args()
    if a.report:
        print(report())
    elif a.rollback:
        print(rollback())
    else:
        run(dry=a.dry_run)
