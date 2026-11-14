"""Does Strata reuse a shared prompt prefix across different conversations (--prompt-cache-every)?"""
import json
import time
import urllib.request

prefix = "\n".join(f"규칙 {i}: 이 문장은 캐시 시험용 고정 시스템 프롬프트의 {i}번째 줄이며 항상 똑같다." for i in range(700))


def ask(tail: str) -> tuple[float, dict]:
    body = {"model": "qwen3.6-35b-a3b-ud-q4_k_xl", "max_tokens": 4, "stream": False,
            "messages": [{"role": "system", "content": prefix}, {"role": "user", "content": tail}]}
    req = urllib.request.Request("http://127.0.0.1:8080/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer x"})
    t = time.time()
    r = json.loads(urllib.request.urlopen(req, timeout=600).read())
    return time.time() - t, r.get("usage", {})


for tail in ["첫 번째 대화: 안녕?", "두 번째, 전혀 다른 대화: 오늘 날씨 어때?", "세 번째 대화: 고마워"]:
    dt, usage = ask(tail)
    print(f"{dt:6.1f}s  prompt={usage.get('prompt_tokens')}  cached={usage.get('prompt_tokens_details', {}).get('cached_tokens')}")
