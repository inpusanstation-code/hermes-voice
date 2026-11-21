"""Hand a hard task from the default model (Claude Haiku) to a stronger Claude model: Sonnet, then Opus.

    python step_up.py --level sonnet --task "<self-contained task>" [--context "<paths, errors, the user's words>"]
    python step_up.py --level opus   --task "..."

Hermes' own sub-agents (delegate_task) all share one pinned model, so this goes through Hermes' API server
instead, with an explicit provider+model per request (the same route the voice app's step-up uses). The
stronger model works in its own conversation with the API toolset (terminal, web, skills) and its answer is
printed for the caller to relay. Sonnet may hand on to Opus by answering exactly [STEP_UP].

Only while Hermes is connected to Claude (config.yaml model.provider). Otherwise it exits 3 and the caller
does the task itself. Commands that need approval are denied (nobody can approve them from here) and reported.
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
import uuid
from pathlib import Path

HOME = Path(os.environ.get("HERMES_HOME") or
            (Path(os.environ["LOCALAPPDATA"]) / "hermes" if os.name == "nt" else Path.home() / ".hermes"))
API = "http://127.0.0.1:8642"
MODELS = {   # per provider: level -> model id
    "claude-subscription-directsdk-experimental": {"sonnet": "claude-sonnet-5-5[1m]", "opus": "claude-opus-5-5[1m]"},
    "anthropic": {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"},
}
SPOKEN = {"sonnet": "클로드 소네트 5.5", "opus": "클로드 오퍼스 5.5"}
SYSTEM = ("너는 더 가벼운 기본 모델이 어렵다고 넘긴 작업을 맡은 상위 모델이다. 도구를 써서 작업을 끝까지 실제로 수행하고, "
          "마지막에 한국어로 짧은 결과 보고(무엇을 했는지, 확인한 것, 남은 것)를 써라. 사용자에게 되묻지 말고 합리적으로 판단해 "
          "진행하되, 되돌리기 어려운 일(삭제, 전송, 결제, 설치)은 하지 말고 무엇이 필요한지만 보고하라. 확인하지 않은 것을 "
          "끝났다고 말하지 마라.")
HAND_ON = ("\n\n[넘기기 규칙: 이 작업이 너에게도 확실히 어렵다고 판단되면(아주 깊은 추론·설계가 필요한 경우) 도구를 쓰지 말고 "
           "답 전체를 '[STEP_UP]' 한 단어로만 해라. 그러면 더 강한 모델이 맡는다. 웬만하면 직접 끝까지 해라.]")


def config_provider() -> str:
    try:
        text = (HOME / "config.yaml").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^model:\s*\n((?:[ \t]+.*\n|\s*\n)*)", text, re.M)
    block = m.group(1) if m else ""
    p = re.search(r"^\s+provider:\s*\"?([^\"\n#]+)", block, re.M)
    return p.group(1).strip() if p else ""


def api_key() -> str:
    for line in (HOME / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("API_SERVER_KEY="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("API_SERVER_KEY missing from Hermes .env")


def deny(run_id: str, request_id: str | None, key: str) -> None:
    body = {"choice": "deny", **({"request_id": request_id} if request_id else {})}
    req = urllib.request.Request(f"{API}/v1/runs/{run_id}/approval", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception:
        pass


def ask(provider: str, model: str, prompt: str, key: str, timeout: float) -> tuple[str, list[str]]:
    """Stream one request; returns (answer text, approvals that were denied)."""
    body = {"model": model, "provider": provider, "stream": True,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"{API}/v1/chat/completions", data=json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "X-Hermes-Session-Id": f"stepup-{model.split('-')[1]}-{uuid.uuid4().hex[:10]}"})
    out, denied, event = [], [], None
    deadline = time.time() + timeout
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            if time.time() > deadline:
                out.append("\n[시간 초과로 중단됨]")
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                event = None
                continue
            if line.startswith("event:"):
                event = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                payload = json.loads(data)
            except ValueError:
                continue
            if event == "approval.request":
                what = payload.get("description") or payload.get("command") or "?"
                denied.append(str(what)[:200])
                deny(payload.get("run_id") or payload.get("id"), payload.get("request_id"), key)
            elif event is None and payload.get("choices"):
                piece = payload["choices"][0].get("delta", {}).get("content")
                if piece:
                    out.append(piece)
    return "".join(out).strip(), denied


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", choices=["sonnet", "opus"], default="sonnet")
    ap.add_argument("--task", required=True)
    ap.add_argument("--context", default="")
    ap.add_argument("--timeout", type=float, default=1500)
    a = ap.parse_args()
    provider = config_provider()
    if provider not in MODELS:
        print(f"지금 헤르메스 기본 모델이 Claude 연결이 아니라서({provider or '알 수 없음'}) 상위 모델 넘기기를 쓰지 않아요. "
              "직접 처리하세요.")
        return 3
    key = api_key()
    prompt = a.task + (f"\n\n[배경]\n{a.context}" if a.context else "")
    level = a.level
    t0 = time.time()
    while True:
        model = MODELS[provider][level]
        try:
            answer, denied = ask(provider, model, prompt + (HAND_ON if level == "sonnet" else ""), key,
                                 a.timeout - (time.time() - t0))
        except Exception as exc:
            print(f"{SPOKEN[level]} 호출 실패: {type(exc).__name__}: {exc}")
            return 1
        if level == "sonnet" and re.fullmatch(r"\W*\[?STEP_UP\]?\W*", answer or ""):
            level = "opus"                                  # Sonnet handed it on
            continue
        print(f"[{SPOKEN[level]}가 처리함, {time.time() - t0:.0f}초]")
        print(answer or "(답이 비어 있음)")
        if denied:
            print("\n[승인이 필요해서 실행하지 않은 명령] " + " | ".join(denied))
        return 0


if __name__ == "__main__":
    sys.exit(main())
