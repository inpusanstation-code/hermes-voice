"""Ask Hermes (API server) a question in a fresh voice-like session; print tools used, answer, timing."""
import json
import sys
import time
import urllib.request
import uuid

import hermes_voice as hv

text = sys.argv[1]
sid = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--sid=")), f"voice-test-{uuid.uuid4().hex[:8]}")
vm = hv.CONFIG.get("voice_model")
system, user = hv.CONFIG["system_prompt"], text
if "--raw" not in sys.argv:          # what the app really sends: fixed rules in the system message, notes in the turn
    fixed = [hv.CONFIG["spoken_style"]] + ([hv.CONFIG["step_up_rule"]] if hv.model_ladder() else [])
    if vm and vm.get("note_file"):
        fixed.append(hv.pc.shared_path(vm["note_file"]).read_text(encoding="utf-8").strip())
    system = "\n\n".join([system] + fixed)
    note = hv.CONFIG["market_hint"].format(cmd=hv.market_cmd()) if hv.us_market_request(text) else ""
    clock = time.strftime("%Y-%m-%d %H:%M")
    user = (f"{text}\n\n{note}" if note else text) + f"\n\n[현재 시각: {clock}]"
body = {"model": "hermes-agent", "stream": True,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "model_options": {"reasoning": {"enabled": False}}}
vm = hv.CONFIG.get("voice_model")                        # same model the voice app talks to (e.g. the local 9B)
if vm and vm.get("provider") and vm.get("model") and "--hermes-default" not in sys.argv:
    body.update(provider=vm["provider"], model=vm["model"])
req = urllib.request.Request(hv.CONFIG["api_url"], data=json.dumps(body).encode(), headers={
    "Authorization": f"Bearer {hv.api_key()}", "Content-Type": "application/json", "X-Hermes-Session-Id": sid})
t0, first, out, event = time.time(), None, [], None
for raw in urllib.request.urlopen(req, timeout=300):
    line = raw.decode("utf-8", "replace").strip()
    if line.startswith("event:"):
        event = line[6:].strip()
        continue
    if not line.startswith("data:") or line[5:].strip() == "[DONE]":
        event = None if not line else event
        continue
    p = json.loads(line[5:])
    if event == "hermes.tool.progress" and p.get("status") == "running":
        print(f"  [{time.time() - t0:5.1f}s] tool: {p.get('tool') or p.get('name')} {str(p.get('preview') or p.get('args') or '')[:140]}")
    elif event is None and p.get("choices"):
        piece = p["choices"][0].get("delta", {}).get("content")
        if piece:
            first = first or time.time() - t0
            out.append(piece)
    event = None
print(f"  first text {first or -1:.1f}s, total {time.time() - t0:.1f}s | {sid}")
print("  answer:", " / ".join("".join(out).strip().splitlines())[:600])
