"""Hermes Voice settings panel — edit config.json (and the shared error hand-over preset) with a GUI.

The running app watches config.json and applies changes within ~2 s; only the hotkey needs a restart
(the "앱 다시 시작" button does it). Open from the tray menu "설정…" or "Hermes Voice 설정.vbs".
"""
import json
import subprocess
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import sounddevice as sd

import hermes_voice as hv

FONT = hv.pc.ui_font()                  # Malgun Gothic on Windows, a Hangul font (Noto Sans CJK KR) on Linux

CONFIG_PATH = hv.APP_DIR / "config.json"
MEMORY_OPTIONS = [("매번 새 대화", 0), ("30분", 30), ("1시간", 60), ("3시간", 180), ("하루", 1440),
                  ("일주일", 10080), ("계속 (새 대화 하라고 할 때까지)", -1)]
# the model that answers the VOICE conversation (Discord etc. keep Hermes' own model)
VOICE_MODELS = [
    ("헤르메스 기본 (로컬 스트라타 큐웬)", None),
    ("로컬 본사이 2.5 27B (무료, 어려우면 클로드로)",
     {"provider": "bonsai", "model": "bonsai", "spoken": "로컬 본사이 27B", "tag": "bonsai", "guides": True}),
    ("로컬 지휘자 9B (직접 학습한 모델, 어려우면 클로드로)",
     {"provider": "conductor-9b", "model": "conductor-9b", "spoken": "로컬 지휘자 9B", "tag": "9b", "guides": True,
      "note_file": r"C:\Users\incho\Documents\claude code\new-model\conductor_train\coach_live.md"}),
    ("클로드 구독 · 하이쿠 5.5 (빠름, 어려우면 상위 모델로)",
     {"provider": "claude-subscription-directsdk-experimental", "model": "claude-haiku-5-5[1m]", "spoken": "클로드 하이쿠 5.5",
      "tag": "haiku"}),
    ("클로드 구독 · 소네트 5.5", {"provider": "claude-subscription-directsdk-experimental", "model": "claude-sonnet-5-5[1m]",
                               "spoken": "클로드 소네트 5.5", "tag": "sonnet"}),
    ("클로드 구독 · 오퍼스 5.5 (가장 똑똑함)", {"provider": "claude-subscription-directsdk-experimental",
                                       "model": "claude-opus-5-5[1m]", "spoken": "클로드 오퍼스 5.5", "tag": "opus"}),
    ("클로드 하이쿠 5.5 (클라우드, 빠름)", {"provider": "anthropic", "model": "claude-haiku-5-5", "spoken": "클로드의 하이쿠 5.5"}),
    ("클로드 소네트 5.5 (클라우드)", {"provider": "anthropic", "model": "claude-sonnet-5-5", "spoken": "클로드의 소네트 5.5"}),
    ("클로드 오퍼스 5.5 (클라우드, 가장 똑똑함)", {"provider": "anthropic", "model": "claude-opus-5-5", "spoken": "클로드의 오퍼스 5.5"}),
    ("제미나이 3.8 플래시 (클라우드, 빠름)", {"provider": "gemini", "model": "gemini-3.8-flash", "spoken": "구글 제미나이 3.8 플래시"}),
    ("제미나이 3.1 프로 (클라우드)", {"provider": "gemini", "model": "gemini-3.1-pro-preview", "spoken": "구글 제미나이 3.1 프로"}),
]


def _voice_model_label(vm) -> str:
    for label, v in VOICE_MODELS:
        if (v is None and not vm) or (v and vm and v["provider"] == vm.get("provider") and v["model"] == vm.get("model")):
            return label
    return f"{vm.get('spoken') or vm.get('model')} (음성으로 고른 모델)" if vm else VOICE_MODELS[0][0]


ESCALATION_PRESETS = [("매번 묻기", None)] + [
    (f"{hv.BACKEND_KO[b]} · {hv.MODEL_KO[m]}", (b, m)) for b, m in
    [("claude", "fable"), ("claude", "opus"), ("claude", "sonnet"), ("claude", "haiku"),
     ("opencode", "fable"), ("opencode", "opus"), ("opencode", "sonnet"), ("opencode", "haiku"),
     ("opencode", "argon"), ("opencode", "carbon"), ("opencode", "gemini-pro"), ("opencode", "flash")]]
PERMISSIONS = [("확인 후 실행", "ask"), ("분석만", "plan"), ("알아서", "auto")]


def load_file() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class Panel:
    def __init__(self) -> None:
        self.file = load_file()
        self.cfg = {**hv.DEFAULTS, **self.file}
        self.root = tk.Tk(className="HermesVoiceSettings")    # Hyprland window rule: float (install_omarchy.sh)
        self.root.title("Hermes Voice 설정")
        k = hv.pc.apply_tk_scale(self.root, hv.CONFIG)
        self.root.geometry(f"{int(560 * k)}x{int(760 * k)}")
        self.root.resizable(False, False)
        style = ttk.Style()
        style.configure(".", font=(FONT, 10))
        style.configure("Title.TLabel", font=(FONT, 11, "bold"))
        self.vars: dict[str, tk.Variable] = {}
        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        self.tab_voice(nb)
        self.tab_listen(nb)
        self.tab_conversation(nb)
        self.tab_fillers(nb)
        self.tab_escalation(nb)
        bar = ttk.Frame(self.root)
        bar.pack(fill="x", padx=10, pady=8)
        ttk.Button(bar, text="저장", command=self.save).pack(side="left")
        ttk.Button(bar, text="기본값으로", command=self.reset_defaults).pack(side="left", padx=6)
        ttk.Button(bar, text="앱 다시 시작", command=self.restart_app).pack(side="left")
        ttk.Button(bar, text="닫기", command=self.root.destroy).pack(side="right")
        self.status = ttk.Label(self.root, text="", foreground="#2a7a2a")
        self.status.pack(fill="x", padx=12, pady=(0, 8))

    # ── widgets ──
    def row(self, parent, label: str, widget_fn, hint: str = "") -> None:
        f = ttk.Frame(parent)
        f.pack(fill="x", pady=5)
        ttk.Label(f, text=label, width=16).pack(side="left")
        widget_fn(f).pack(side="left", fill="x", expand=True)
        if hint:
            ttk.Label(parent, text=hint, foreground="#777", font=(FONT, 8)).pack(anchor="w", padx=118)

    def scale(self, key: str, lo: float, hi: float, step: float, fmt: str = "{:.1f}", factor: float = 1.0):
        var = tk.DoubleVar(value=float(self.cfg[key]) * factor)
        self.vars[key] = var
        var.factor = factor

        def make(parent):
            f = ttk.Frame(parent)
            lbl = ttk.Label(f, width=6)
            s = ttk.Scale(f, from_=lo, to=hi, variable=var,
                          command=lambda v: (var.set(round(float(v) / step) * step), lbl.config(text=fmt.format(var.get()))))
            s.pack(side="left", fill="x", expand=True)
            lbl.pack(side="left", padx=6)
            lbl.config(text=fmt.format(var.get()))
            return f
        return make

    def combo(self, var: tk.StringVar, values: list[str], width: int = 28):
        return lambda parent: ttk.Combobox(parent, textvariable=var, values=values, state="readonly", width=width)

    def tab(self, nb, title: str) -> ttk.Frame:
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text=title)
        return f

    # ── tabs ──
    def tab_voice(self, nb) -> None:
        f = self.tab(nb, "목소리")
        names = [f"{n} ({'여' if hv.VOICE_GENDER[n] == 'female' else '남'}{', Edge' if hv.VOICES[n][0] == 'edge' else ''})"
                 for n in hv.VOICES]
        current = hv.voice_name(self.cfg["tts_engine"], self.cfg["supertonic_voice"] if self.cfg["tts_engine"] ==
                                "supertonic" else self.cfg["tts_voice"])
        self.voice_var = tk.StringVar(value=next((x for x in names if x.startswith(current)), names[0]))

        def voice_row(parent):
            fr = ttk.Frame(parent)
            ttk.Combobox(fr, textvariable=self.voice_var, values=names, state="readonly", width=20).pack(side="left")
            ttk.Button(fr, text="▶ 미리 듣기", command=self.preview).pack(side="left", padx=6)
            return fr
        self.row(f, "목소리", voice_row)
        self.row(f, "목소리 볼륨 (%)", self.scale("tts_volume", 10, 200, 5, "{:.0f}%", factor=100),
                 "컴퓨터 볼륨과 별개로 헤르메스 목소리만")
        self.row(f, "말하기 속도", self.scale("supertonic_speed", 0.8, 1.4, 0.05, "{:.2f}x"))
        self.row(f, "음질 (단계)", self.scale("supertonic_steps", 5, 12, 1, "{:.0f}"), "높을수록 부드럽지만 조금 느려짐")

    def tab_listen(self, nb) -> None:
        f = self.tab(nb, "듣기")
        self.hotkey_var = tk.StringVar(value=self.cfg["hotkey"].upper())
        self.row(f, "단축키", self.combo(self.hotkey_var, [f"F{i}" for i in range(1, 13)], 8),
                 "변경하면 '앱 다시 시작'을 눌러야 적용돼요")
        self.row(f, "호출어 민감도", self.scale("wake_threshold", 0.3, 0.9, 0.05, "{:.2f}"),
                 "\"Hey Hermes\" — 높을수록 엄격 (잘못 반응하면 올리고, 못 알아들으면 내리기)")
        self.row(f, "말 끝 감지 (초)", self.scale("silence_sec", 0.6, 3.0, 0.1, "{:.1f}s"), "말을 멈춘 뒤 이만큼 조용하면 전송")
        self.row(f, "처음 대기 (초)", self.scale("first_listen_sec", 3, 20, 1, "{:.0f}s"), "부른 뒤 말을 기다리는 시간")
        self.row(f, "이어서 대기 (초)", self.scale("followup_sec", 3, 30, 1, "{:.0f}s"), "답변 후 다음 말을 기다리는 시간")
        self.row(f, "질문 후 대기 (초)", self.scale("question_followup_sec", 5, 40, 1, "{:.0f}s"),
                 "헤르메스가 질문으로 끝냈을 때 (모델 선택·승인 등)")
        self.row(f, "끼어들기 기준", self.scale("barge_echo_margin", 1.5, 4.0, 0.1, "{:.1f}"),
                 "낮을수록 말하는 중에 끼어들기 쉬움 (스스로 끊기면 올리기)")
        vb = tk.BooleanVar(value=bool(self.cfg["voice_barge"]))
        self.vars["voice_barge"] = vb
        ttk.Checkbutton(f, text="말하는 중에도 내 말로 끊기 (내 목소리·내용을 확인한 뒤에만)", variable=vb).pack(
            anchor="w", pady=(8, 0))
        ttk.Label(f, text="끄면 헤르메스가 말하는 동안 한 말은 끊지 않고, 답이 끝난 뒤 바로 처리해요",
                  foreground="#777", font=(FONT, 8)).pack(anchor="w", padx=22)
        smart = tk.BooleanVar(value=bool(self.cfg["smart_barge"]))
        self.vars["smart_barge"] = smart
        ttk.Checkbutton(f, text="끼어들면 상황 판단 ('응'→계속, '잠깐'→멈춤, 질문→멈추고 답)",
                        variable=smart).pack(anchor="w", pady=(8, 0))
        ttk.Label(f, text="끄면 무슨 말이든 끼어들면 바로 멈춰요", foreground="#777",
                  font=(FONT, 8)).pack(anchor="w", padx=22)
        spk = tk.BooleanVar(value=bool(self.cfg["speaker_id_enabled"]))
        self.vars["speaker_id_enabled"] = spk
        enrolled = (hv.APP_DIR / "speaker_profile.json").exists()
        ttk.Checkbutton(f, text="내 목소리만 듣기 (TV·다른 사람 무시)" + ("" if enrolled else " — 먼저 '내 목소리 등록해줘'"),
                        variable=spk).pack(anchor="w", pady=(8, 0))
        self.row(f, "목소리 구별 기준", self.scale("speaker_accept_sim", 0.6, 0.9, 0.01, "{:.2f}"),
                 "높을수록 엄격 (내 말을 무시하면 내리고, 남의 말에 반응하면 올리기)")
        ttk.Button(f, text="등록된 목소리 지우기", command=self.reset_speaker).pack(anchor="w", pady=4)
        vad = tk.BooleanVar(value=bool(self.cfg.get("vad_enabled", True)))
        self.vars["vad_enabled"] = vad
        ttk.Checkbutton(f, text="말소리만 듣기 (VAD: TV 음악·효과음·웃음소리 무시)", variable=vad).pack(anchor="w", pady=(8, 0))
        ttk.Label(f, text="사람 말소리가 아닌 큰 소리는 말 시작·끝으로 치지 않아요. TV 속 대사는 위의 목소리 구별이 걸러요",
                  foreground="#777", font=(FONT, 8)).pack(anchor="w", padx=22)

    def tab_conversation(self, nb) -> None:
        f = self.tab(nb, "대화")
        cur = next((label for label, v in MEMORY_OPTIONS if v == self.cfg["conversation_memory_min"]), "1시간")
        self.memory_var = tk.StringVar(value=cur)
        self.row(f, "대화 이어가기", self.combo(self.memory_var, [label for label, _ in MEMORY_OPTIONS]),
                 "마지막 대화 후 이 시간 안에 다시 부르면 앞의 대화를 기억해요")
        self.voice_model_orig = self.cfg.get("voice_model")
        self.voice_model_var = tk.StringVar(value=_voice_model_label(self.voice_model_orig))
        labels = [label for label, _ in VOICE_MODELS]
        if self.voice_model_var.get() not in labels:
            labels.append(self.voice_model_var.get())
        self.row(f, "음성 대화 모델", self.combo(self.voice_model_var, labels, 34),
                 "음성 대화에만 적용 (디스코드는 그대로). 클라우드는 빠르지만 대화가 그 회사 서버로 가고 요금이 나와요")
        step = tk.BooleanVar(value=bool(self.cfg.get("step_up_enabled", True)))
        self.vars["step_up_enabled"] = step
        ttk.Checkbutton(f, text="어려운 일은 상위 모델로 넘기기 (하이쿠 → 소네트 → 오퍼스)", variable=step).pack(anchor="w", pady=(6, 0))
        ttk.Label(f, text="코드·여러 단계 문제·깊은 분석, 실패했을 때, '아니 그게 아니라' 하고 되물을 때 한 단계 위 모델이 처리해요",
                  foreground="#777", font=(FONT, 8)).pack(anchor="w", padx=22)
        ttk.Button(f, text="지금 새 대화로 시작 (이전 대화 잊기)", command=self.new_conversation).pack(anchor="w", pady=10)
        ttk.Label(f, text="이름·취향 같은 중요한 사실은 헤르메스 장기 메모리에 따로 남아서, 새 대화에서도 기억해요.\n"
                          "대화가 아주 길어지면 앞부분은 요약돼서 이어져요.",
                  foreground="#777", font=(FONT, 8), justify="left").pack(anchor="w")

    def tab_fillers(self, nb) -> None:
        f = self.tab(nb, "진행 멘트")
        var = tk.BooleanVar(value=bool(self.cfg["fillers_enabled"]))
        self.vars["fillers_enabled"] = var
        ttk.Checkbutton(f, text="오래 걸릴 때 '잠깐만요', '지도에서 찾아볼게요' 같은 멘트 하기", variable=var).pack(anchor="w", pady=4)
        self.row(f, "첫 멘트 (초)", self.scale("filler_first_sec", 2, 15, 1, "{:.0f}s"), "요청 후 이만큼 조용하면 첫 멘트")
        self.row(f, "반복 간격 (초)", self.scale("filler_every_sec", 6, 40, 1, "{:.0f}s"), "그 뒤로 조용할 때마다")

    def tab_escalation(self, nb) -> None:
        f = self.tab(nb, "에러 해결")
        d = hv.escalation_defaults()
        cur = next((label for label, v in ESCALATION_PRESETS if v and d and v == (d["backend"], d["model"])),
                   "매번 묻기")
        self.esc_var = tk.StringVar(value=cur)
        self.perm_var = tk.StringVar(value=next((label for label, v in PERMISSIONS
                                                 if d and v == d.get("permission")), "확인 후 실행"))
        self.row(f, "기본 공급자·모델", self.combo(self.esc_var, [label for label, _ in ESCALATION_PRESETS]),
                 "정해 두면 오류가 날 때 묻지 않고 바로 이 모델에게 수정을 맡겨요")
        self.row(f, "권한", self.combo(self.perm_var, [label for label, _ in PERMISSIONS], 16),
                 "확인 후 실행: 바꾸기 전에 물어봄 / 알아서: 묻지 않고 수정·실행")
        ttk.Label(f, text="디스코드의 헤르메스도 같은 기본값을 써요.", foreground="#777",
                  font=(FONT, 8)).pack(anchor="w", pady=8)

    # ── actions ──
    def chosen_voice(self) -> tuple[str, str, str]:
        name = self.voice_var.get().split(" ")[0]
        engine, voice_id = hv.VOICES[name]
        return name, engine, voice_id

    def preview(self) -> None:
        name, engine, voice_id = self.chosen_voice()
        vol = self.vars["tts_volume"].get() / 100
        hv.CONFIG.update(supertonic_speed=self.vars["supertonic_speed"].get(),
                         supertonic_steps=int(self.vars["supertonic_steps"].get()))
        self.status.config(text=f"{name} 목소리 생성 중…")

        def run():
            try:
                text = f"안녕하세요, 저는 {name}{'이에요' if hv.has_batchim(name) else '예요'}. 평점은 4.5점이고, 오늘 오후 3시에 일정이 있어요."
                pcm = hv.apply_volume(hv.synthesize(text, (engine, voice_id)), vol)
                sd.play(pcm, hv.TTS_RATE, blocking=True)
                self.root.after(0, lambda: self.status.config(text=""))
            except Exception as exc:
                self.root.after(0, lambda e=exc: self.status.config(text=f"미리 듣기 실패: {e}", foreground="#a33"))
        threading.Thread(target=run, daemon=True).start()

    def values(self) -> dict:
        out = {}
        for key, var in self.vars.items():
            if isinstance(var, tk.BooleanVar):
                out[key] = bool(var.get())
            else:
                v = var.get() / getattr(var, "factor", 1.0)
                out[key] = int(round(v)) if isinstance(hv.DEFAULTS[key], int) and not isinstance(hv.DEFAULTS[key], bool) \
                    else round(v, 2)
        _name, engine, voice_id = self.chosen_voice()
        out["tts_engine"] = engine
        out["supertonic_voice" if engine == "supertonic" else "tts_voice"] = voice_id
        out["hotkey"] = self.hotkey_var.get().lower()
        out["conversation_memory_min"] = dict(MEMORY_OPTIONS)[self.memory_var.get()]
        chosen = dict(VOICE_MODELS).get(self.voice_model_var.get(), "keep")
        out["voice_model"] = self.voice_model_orig if chosen == "keep" else chosen
        return out

    def save(self) -> None:
        data = load_file()                                   # keep app-owned keys (echo_gain, last_session_*)
        hotkey_changed = data.get("hotkey", hv.DEFAULTS["hotkey"]) != self.hotkey_var.get().lower()
        data.update(self.values())
        CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        preset = dict(ESCALATION_PRESETS)[self.esc_var.get()]
        perm = dict(PERMISSIONS)[self.perm_var.get()]
        if preset:
            hv.set_escalation_defaults(preset[0], preset[1], perm)
        else:
            hv.set_escalation_defaults(clear=True)
        msg = "저장했어요. 실행 중인 앱에 2초 안에 적용돼요."
        if hotkey_changed:
            msg += " 단축키는 '앱 다시 시작' 후에 적용돼요."
        self.status.config(text=msg, foreground="#2a7a2a")

    def reset_defaults(self) -> None:
        if not messagebox.askyesno("기본값으로", "모든 설정을 처음 값으로 되돌릴까요?\n(저장을 눌러야 적용돼요)"):
            return
        for key, var in self.vars.items():
            var.set(hv.DEFAULTS[key] * getattr(var, "factor", 1.0) if not isinstance(var, tk.BooleanVar)
                    else hv.DEFAULTS[key])
        self.hotkey_var.set(hv.DEFAULTS["hotkey"].upper())
        self.memory_var.set("1시간")
        self.voice_model_var.set(VOICE_MODELS[0][0])
        self.status.config(text="기본값으로 바꿨어요. 저장을 누르면 적용돼요.", foreground="#555")

    def reset_speaker(self) -> None:
        (hv.APP_DIR / "speaker_profile.json").unlink(missing_ok=True)
        self.status.config(text="등록된 목소리를 지웠어요. 앱을 다시 시작하면 모든 목소리를 들어요.", foreground="#2a7a2a")

    def new_conversation(self) -> None:
        data = load_file()
        data.pop("last_session_id", None)
        data.pop("last_session_at", None)
        CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.status.config(text="다음에 부르면 새 대화로 시작해요.", foreground="#2a7a2a")

    def restart_app(self) -> None:
        if not hv.pc.IS_WIN:                        # Linux: ask the running app to quit, then start it again
            hv.pc.send_command("quit")
            time.sleep(1)
            hv.pc.spawn_detached([str(hv.pc.venv_python(gui=True)), str(hv.APP_DIR / "hermes_voice.py")],
                                 cwd=str(hv.APP_DIR))
            self.status.config(text="앱을 다시 시작했어요.", foreground="#2a7a2a")
            return
        ps = (r"Get-CimInstance Win32_Process | ? { $_.CommandLine -match 'hermes_voice.py' -and "
              r"$_.Name -eq 'pythonw.exe' } | % { Stop-Process -Id $_.ProcessId -Force }; Start-Sleep 1; "
              f"Start-Process wscript.exe -ArgumentList '\"{hv.APP_DIR / 'HermesVoice.vbs'}\"'")
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                         creationflags=subprocess.CREATE_NO_WINDOW)
        self.status.config(text="앱을 다시 시작했어요.", foreground="#2a7a2a")


if __name__ == "__main__":
    Panel().root.mainloop()
