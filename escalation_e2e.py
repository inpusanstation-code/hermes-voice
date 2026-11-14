"""E2E: drive Hermes over the gateway API exactly like the voice app, through escalation round trips.

  .venv\\Scripts\\python.exe escalation_e2e.py          ask flow: choices -> approval -> resolved (3 turns)
  .venv\\Scripts\\python.exe escalation_e2e.py preset   preset flow: no questions, handed over in one turn
"""
import json
import os
import sys
import time
import urllib.request
import uuid

import hermes_voice as hv

PRESET = len(sys.argv) > 1 and sys.argv[1] == "preset"
PROBE = os.path.join(os.environ["TEMP"], "hermes_escalation_e2e.txt")
PROBLEM = f"테스트로 문제 하나를 상위 모델한테 넘겨서 해결해줘. 문제: {PROBE} 파일이 없어서 만들어야 해. 내용은 OK 한 단어."
TURNS = [PROBLEM] if PRESET else [PROBLEM, "클로드 코드로, 모델은 하이쿠, 권한은 확인 후 실행으로 해줘.", "응, 진행해."]
session = f"voice-e2e-{uuid.uuid4().hex[:8]}"
key = hv.api_key()
if os.path.exists(PROBE):
    os.remove(PROBE)
if PRESET:
    hv.set_escalation_defaults("claude", "haiku", "auto")
    print("preset:", hv.escalation_defaults())

try:
    for i, text in enumerate(TURNS, 1):
        body = {"model": "hermes-agent", "stream": False,
                "messages": [{"role": "system", "content": hv.CONFIG["system_prompt"]},
                             {"role": "user", "content": text}],
                "model_options": {"reasoning": {"enabled": False}}}
        req = urllib.request.Request(hv.CONFIG["api_url"], data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json", "X-Hermes-Session-Id": session})
        t = time.time()
        with urllib.request.urlopen(req, timeout=900) as r:
            reply = json.load(r)["choices"][0]["message"]["content"]
        print(f"\n[turn {i}] 나: {text}\n[{time.time() - t:.0f}s] Hermes: {reply}", flush=True)
finally:
    if PRESET:
        hv.set_escalation_defaults(clear=True)
        print("\npreset cleared:", hv.escalation_defaults())
print(f"probe file: {open(PROBE, encoding='utf-8').read().strip() if os.path.exists(PROBE) else '(missing)'}")
