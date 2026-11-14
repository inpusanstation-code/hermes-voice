"""Voice model-switch commands: parser cases + the spoken list from Hermes' real catalog + a dry-run set."""
import hermes_voice as hv

cases = {
    "모델 뭐 있어?": ("list", None), "어떤 모델 쓸 수 있어": ("list", None), "모델 바꾸고 싶어": ("list", None),
    "지금 무슨 모델이야?": ("report", None), "지금 어떤 모델 써?": ("report", None),
    "클로드 오퍼스로 바꿔줘": "set", "제미나이 플래시로 해": "set", "모델 젬마로 바꿔": "set",
    "원래 모델로 바꿔": "set", "올라마 큐웬으로 바꿔줘": "set",
    "클로드한테 넘겨": None, "클로드 코드에 맡겨서 고쳐": None, "목소리 바꿔줘": None, "볼륨 줄여": None,
    "오늘 날씨 어때": None, "구글에서 맛집 찾아줘": None,
}
bad = []
for text, want in cases.items():
    got = hv.model_command(text)
    ok = (got is None) if want is None else (got is not None and (got[0] == want if isinstance(want, str) else got == want))
    if not ok:
        bad.append((text, got, want))
print(f"parser: {len(cases) - len(bad)}/{len(cases)} ok", *(f"\n  MISS {t!r}: got {g}, want {w}" for t, g, w in bad))
print("awaiting + bare name '오퍼스' ->", hv.model_command("오퍼스", awaiting=True))

data = hv.run_switch_model("list", "--json")
print("current:", data["current"]["spoken"])
print("spoken list:", hv.describe_models(data))
print("dry-run '소네트로 바꿔' ->", hv.run_switch_model("set", "소네트로 바꿔", "--json", "--dry-run"))
print("dry-run '클로드로 바꿔' ->", hv.run_switch_model("set", "클로드로 바꿔", "--json", "--dry-run"))
