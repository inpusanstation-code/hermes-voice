"""Hermes Voice — a tray app that turns the local Hermes agent into a hands-free voice assistant.

Flow:  mic (phone via VB-Cable) -> "Hey Hermes" / F8 -> record until silence -> hex (local ASR)
       -> Hermes gateway API (Qwen on Strata, full local tools) -> Edge TTS -> speakers
       -> listen again for a follow-up; idle after silence or "그만".

The parts live in hv_config / hv_state / hv_audio / hv_asr / hv_tts / hv_understand / hv_actions / hv_ui
(split 2026-11-22); this file keeps the assistant itself (HermesVoice) and main(). Every name is re-exported here.

States: IDLE (wake word armed) -> LISTENING -> THINKING -> SPEAKING -> LISTENING ... -> IDLE
"""
from __future__ import annotations

from hv_config import *  # noqa: F401,F403
from hv_config import (  # noqa: F401  (hermes_voice.X keeps working for every name)
    _LIVE)
from hv_state import *  # noqa: F401,F403
from hv_audio import *  # noqa: F401,F403
from hv_asr import *  # noqa: F401,F403
from hv_asr import (  # noqa: F401  (hermes_voice.X keeps working for every name)
    _ACTION_WORD, _ASR_FIXES, _KEO, _LEARNED_FIXES, _PENDING_NOTICE, _SUSPECT,
    _TARGET_WORD, _VOCAB, _VOCAB_LIST, _VOCAB_ONLY, _hex_transcribe, _learned_cache)
from hv_tts import *  # noqa: F401,F403
from hv_tts import (  # noqa: F401  (hermes_voice.X keeps working for every name)
    _CJK, _FILE_EXT, _MD, _NAME_FIXES, _NATIVE_BEFORE_UNIT, _NATIVE_NUM,
    _NATIVE_TO_SINO, _SENT_END, _SENT_END_FINAL, _TOOL_MARKUP, _edge_synthesize, _sino_unit,
    _speech_cache, _supertonic, _supertonic_engine)
from hv_understand import *  # noqa: F401,F403
import hv_localmodels
from hv_understand import (  # noqa: F401  (hermes_voice.X keeps working for every name)
    _ACTION_REQ, _ACTION_REQUEST, _AFFIRMATIVE, _API_IN, _APPROVAL_KIND_KO, _APPROVE_NO,
    _APPROVE_WHY, _APPROVE_YES, _APPROVE_YES_CLEAR, _BACKCHANNEL, _COMMAND_ENDINGS, _COMPLAINT,
    _CONTINUE, _CORRECTION, _CORRECTION_ACTION, _CORRECTION_WORDS, _DANGLING, _DEICTIC,
    _DETAIL, _END_FILLER, _END_WORD, _FILLER_LEAD, _FILLER_MID, _FIX_TERM,
    _GAMES_ASK, _HERMES_PY, _INSIST, _KO_NUM, _KO_SMALL, _LOCAL_PROVIDERS,
    _MODEL_FAMILY, _MODEL_PROVIDER, _MODIFIER, _NAG, _NAG_MID, _NEGATIVE,
    _NOT_A_NAME, _NOT_CALLED, _OOPS, _OOPS_STRONG, _OOPS_UNIT, _PHRASE_REPEAT,
    _PLAN_TALK, _PLAYPAUSE, _POLITE_CLAUSE_END, _POLITE_END, _PROMISE, _PROMISE_END,
    _PROVIDER_WORDS, _PUSHBACK, _QUESTION, _QUESTIONISH, _QUICK, _QUICK_NOT,
    _QUICK_VERB_CLOSE, _QUICK_VERB_OPEN, _REPLY_START, _REQUEST, _RESTATE_STOP, _SIZE_ASK,
    _SPOKEN_MODEL_WORDS, _STATEMENT_TO_US, _STOP, _STOP_FILLER, _STOP_WORD, _STORE_KO,
    _STRONG_STOP, _SWEAR, _SYSTEM_VOL, _TAIL_STOP, _TO_US, _TV_ASIDE,
    _VOICE_WORD, _VOLUME_HINT, _VOL_WORD, _WORD_REPEAT, _YT_CHANNEL, _YT_LATEST,
    _YT_NAMED, _YT_PREFIX, _YT_VERB, _apply_correction, _drop_doubled, _drop_junk_clauses)
from hv_actions import *  # noqa: F401,F403
from hv_actions import (  # noqa: F401  (hermes_voice.X keeps working for every name)
    _BACKEND_WORDS, _ERRORISH, _ERROR_EXPLANATIONS, _GEMINI_ONLY, _MODEL_WORDS, _PERM_WORDS,
    _echo_like, _guide_files)
from hv_ui import *  # noqa: F401,F403
from hv_ui import (  # noqa: F401  (hermes_voice.X keeps working for every name)
    _STRATA_WORD)


# ── the assistant ────────────────────────────────────────────────────────────────────────────
class HermesVoice:
    def __init__(self) -> None:
        self.state = IDLE
        self.ui_q: queue.Queue = queue.Queue()
        self.audio_q: queue.Queue = queue.Queue(maxsize=200)
        self.interrupt = threading.Event()
        self.session_thread: threading.Thread | None = None
        self.capture: dict | None = None          # active listen_once() request
        self.noise_floor = 120.0
        self.vad = SileroVAD() if CONFIG.get("vad_enabled", True) else None
        self.vad_p = 1.0
        self.http_resp = None
        self.key = api_key()
        self.features = OpenWakeWordFeatures.from_builtin()
        # Hermes ships hey_hermes.tflite; without it (Hermes installed elsewhere, set 'wake_model') only the hotkey,
        # Enter (headless) or `--toggle` start a conversation
        self.wake = OpenWakeWord.from_model(str(WAKE_MODEL)) if WAKE_MODEL.exists() else None
        if self.wake is None:
            log.warning("wake word model not found (%s): wake word off, use the hotkey / --toggle", WAKE_MODEL)
        self.wake_streak = 0
        self.lock = threading.Lock()
        self.play_lock = threading.Lock()
        self.last_play_end = 0.0
        self.awaiting_voice = False     # after a voice tour, a bare name ("유나") picks that voice
        self.awaiting_model = False     # after the model list, a bare name ("오퍼스") picks that model
        self.last_volume_at = 0.0       # recent volume command -> numeric follow-ups count as volume
        self.turn_note = ""             # one-shot note appended to the next Hermes message
        self.last_answer = ""           # Hermes' previous answer: '계속해' continues from it instead of restarting
        self.last_request = ""          # the user's previous request (carried into a fresh conversation)
        # step-up (Haiku -> Sonnet -> Opus): which model this turn uses, and what the last answer needed
        self.model_override: dict | None = None
        self.rung_system = ""           # the current rung's fixed rules: sent as a system message, never stored
        self.can_step_up = False
        self.step_up_requested = False
        self.turn_failed = False
        self.last_tier = 0
        # media keys, timers/alarms/reminders, voice notes: answered by the app itself (extras.py)
        self.extras = extras.Extras(self, log)
        # local model servers only while needed: stopped after local_idle_min minutes unused (Bonsai held 11 GB
        # VRAM + 9 GB RAM idle); started again on the next request that goes to them
        self.local_stop = threading.Event()
        threading.Thread(target=hv_localmodels.idle_watch, args=(self.local_stop,), daemon=True).start()
        self.session_turns = 0          # turns in the current Hermes conversation (capped: conversation_max_turns)
        self.last_reject_t = 0.0        # when a phrase was last ignored as 'not the user'
        self.auto_escalate = False      # an error happened and an escalation preset exists
        self.more: list[str] = []       # rest of a long answer, read on '계속'
        self.promised_only = False      # last answer announced an action ('켜드릴게요') but ran no tool
        self.degenerate = False         # Hermes answered with a lone '네'/'메': retry in a fresh conversation
        self.stalled = False            # Hermes sent nothing for turn_stall_sec: retry in a fresh conversation
        self.keep_rule_line = False     # this request's chat line came from a '아니/말고' fix: keep it
        self.awaiting_approval = False  # '실행할까요?' asked: an answer buried in TV sound is read by its words
        self.wake_checking = False      # a 'Hey Hermes' is being checked against the user's voice
        self.last_wake_reject = 0.0     # when a wake was ignored as the TV (a second call soon after always starts)
        self.last_channel = ""          # last YouTube channel opened ('여기서 최신 동영상 틀어줘' means this one)
        self.jobs: list[Job] = []       # Hermes requests in flight (foreground and background), newest last
        self.job_q: queue.Queue = queue.Queue()   # background job finished / needs approval -> the session loop
        self.detach_request = False     # the user started a new request while we were thinking: background it
        self.detached = False           # the last run_turn handed its request to the background
        self.side_session: str | None = None      # foreground conversation while the main one is busy
        self.recent: collections.deque = collections.deque(maxlen=4)   # (request, answer): carried into a new
                                                                         # conversation when we roll over
        self.end_after_turn = False     # a game started (Strata stopped): close the conversation after this turn
        self.speaker = SpeakerID()      # '내 목소리 등록해줘' -> only the enrolled voice is listened to
        self.enrolling = False
        # barge-in: hear the user while we speak/think, telling them apart from our own echo
        self.ring: list[np.ndarray] = []         # last ~6 s of mic frames (pre-roll for interruptions)
        self.ring_meta: list[tuple[float, float]] = []   # (time, detector rms) of each ring frame
        self.consumed_until = 0.0                # mic audio up to this time was already captured and handled
        self.played: list[tuple[float, float]] = []   # (time, rms) of what we sent to the speaker
        self.echo_gain = min(MAX_ECHO_GAIN, float(CONFIG.get("echo_gain", 0.15)))   # learned echo level
        self.echo_delay = CONFIG.get("echo_delay")    # measured TV -> phone mic delay (s), None = unknown
        self.mic_env = collections.deque(maxlen=400)  # (time, rms) of the last ~32 s of mic frames
        self.aec: EchoCanceller | None = None
        if CONFIG["aec_enabled"]:
            try:
                self.aec = EchoCanceller(int((self.echo_delay or 0.3) * 1000))
                # with AEC the mic only carries a small residual of our voice: its own (much lower) level
                self.echo_gain = min(MAX_ECHO_GAIN, float(CONFIG.get("echo_gain_aec", 0.05)))
                log.info("echo cancellation on (WebRTC AEC3, stream delay %d ms)", int((self.echo_delay or 0.3) * 1000))
            except Exception:
                log.exception("echo cancellation unavailable; using echo estimate only")
        self.barge_ok = False            # True while a Hermes turn / prompt is playing or thinking
        self.barge_streak = 0
        self.last_spoken = ""            # what we said most recently (echo check on barge-in text)
        # soft barge-in: duck/pause our voice while judging what the user said over it
        self.duck = 1.0                  # playback gain while a barge-in is being judged
        self.hold = threading.Event()    # set -> playback pauses mid-sentence (resumes on clear)
        self.barge_judging = False       # a barge-in capture / transcription / decision is in progress
        # separate input channel (duplex_input): phrase being recorded -> analysis queue -> user texts
        self.seg: dict | None = None
        self.seg_q: queue.Queue = queue.Queue()
        self.text_q: queue.Queue = queue.Queue()
        self.worker_busy = False
        threading.Thread(target=self.input_worker, daemon=True, name="input").start()
        self.barge_text: str | None = None   # judged as a real interruption: the user's next message
        self.barge_note = ""             # context for Hermes about where it was cut off
        self.turn_ctx: dict | None = None    # current Hermes turn: request + sentences actually spoken

    # ── plumbing ──
    def set_state(self, state: str, text: str | None = None) -> None:
        self.state = state
        self.ui_q.put(("state", state, text))

    def show(self, who: str, text: str) -> None:
        self.ui_q.put(("line", who, text))

    def heard_so_far(self, ctx: dict) -> tuple[str, str]:
        """(what the user has heard of this answer, the not-yet-heard rest of the sentence playing now). The
        sentence being played (or paused while the user talks) counts only up to where playback had got to."""
        said = list(ctx.get("said") or [])
        rest = ctx.get("unheard", "")
        if said and self.play_lock.locked() and not rest:   # mid-sentence right now
            heard, rest = cut_heard(said[-1], getattr(self, "play_frac", 1.0))
            said[-1:] = [heard] if heard else []
        return " ".join(said)[-300:], rest

    def play(self, pcm: np.ndarray) -> bool:
        """Blocking playback at the assistant's own volume (system volume untouched); stops on interrupt."""
        pcm = apply_volume(pcm, CONFIG["tts_volume"])
        step = TTS_RATE // 10
        try:
            with self.play_lock, sd.OutputStream(samplerate=TTS_RATE, channels=1, dtype="int16") as out:
                self.play_frac = 1.0
                lag = int(CONFIG.get("heard_lag_sec", 0.3) * TTS_RATE)
                for i in range(0, len(pcm), step):
                    if self.hold.is_set() or self.interrupt.is_set():   # where the user stopped listening
                        self.play_frac = max(0, i - lag) / max(1, len(pcm))
                    while self.hold.is_set() and not self.interrupt.is_set():
                        time.sleep(0.02)                     # paused while the user talks over us
                    if self.interrupt.is_set():
                        return False
                    chunk = pcm[i:i + step]
                    if self.duck < 1.0:
                        chunk = (chunk.astype(np.float32) * self.duck).astype(np.int16)
                    out.write(chunk)
                    if self.aec is not None:
                        self.aec.feed_playback(chunk)        # reference for echo cancellation
                    # remember what went to the speaker: the echo estimate for barge-in
                    self.played.append((time.time(), float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))))
            return True
        finally:
            self.last_play_end = time.time()

    def echo_estimate(self) -> tuple[float, float]:
        """(expected echo rms at the mic now, playback rms it comes from). With a measured echo delay the
        estimate follows our speech envelope shifted by that delay (so it drops right after we stop and
        between words); before that is known, the loudest playback within 1.6 s is assumed."""
        now = time.time()
        self.played = [p for p in self.played if now - p[0] < 30.0]
        if self.echo_delay is not None:
            lo, hi = now - self.echo_delay - 0.25, now - self.echo_delay + 0.15
        else:
            lo, hi = now - 1.6, now
        recent = [r for t, r in self.played if lo <= t <= hi]
        ref = max(recent) if recent else 0.0
        return self.echo_gain * ref, ref

    def measure_echo_path(self) -> None:
        """Cross-correlate what we played with what the mic heard over the last 30 s to find the TV ->
        phone delay and level. Called after each turn; needs enough playback to be meaningful."""
        played = [p for p in self.played if p[1] > 0]
        mic = list(self.mic_env)
        if len(played) < 40 or len(mic) < 100:
            return
        t_start, t_end = played[0][0], played[-1][0] + 1.5
        grid = np.arange(t_start, t_end, 0.04)
        pt, pr = np.array([p[0] for p in played]), np.array([p[1] for p in played])
        mt, mr = np.array([m[0] for m in mic]), np.array([m[1] for m in mic])
        ref_at = lambda t: np.where(np.abs(pt[np.clip(np.searchsorted(pt, t) - 1, 0, len(pt) - 1)] - t) < 0.15,
                                    pr[np.clip(np.searchsorted(pt, t) - 1, 0, len(pt) - 1)], 0.0)
        mic_g = np.interp(grid, mt, mr)
        best = (0.0, None)
        for d in np.arange(0.0, 1.6, 0.04):
            ref_g = ref_at(grid - d)
            mask = ref_g > 0
            if mask.sum() < 40:
                continue
            c = np.corrcoef(ref_g[mask], mic_g[mask])[0, 1]
            if np.isfinite(c) and c > best[0]:
                best = (c, d)
        corr, delay = best
        if delay is None or corr < 0.35:
            if self.aec is not None:                 # AEC removed it: barely any echo left to guard against
                self.echo_gain = max(0.02, self.echo_gain * 0.7)
            log.info("echo path: no clear echo (best corr %.2f), gain %.3f", corr, self.echo_gain)
            return
        ref_g = ref_at(grid - delay)
        mask = ref_g > 800
        if mask.sum() >= 20:
            ratios = mic_g[mask] / ref_g[mask]
            self.echo_gain = float(np.clip(np.percentile(ratios, 60), 0.01, MAX_ECHO_GAIN))
        self.echo_delay = float(delay)
        if self.aec is not None:
            self.aec.set_delay(self.echo_delay)
        log.info("echo path: delay %.2f s, gain %.3f (corr %.2f)", self.echo_delay, self.echo_gain, corr)

    def learn_echo(self, rms: float, ref: float) -> None:
        """Track how loud our own playback comes back (quick to rise, slow to fall)."""
        if ref < 800 or rms < self.noise_floor * 1.2:
            return
        ratio = min(rms / ref, MAX_ECHO_GAIN)
        # slow both ways and capped: the user's quieter words during playback must not inflate the
        # estimate (a high gain makes every reply look like echo and nothing gets heard)
        rate = 0.05 if ratio > self.echo_gain else 0.03
        self.echo_gain = min(MAX_ECHO_GAIN, max(0.01, self.echo_gain + rate * (ratio - self.echo_gain)))

    # ── audio input thread: one stream, routed by state ──
    def audio_callback(self, indata, frames, time_info, status) -> None:
        try:
            self.audio_q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def audio_loop(self) -> None:
        # Started at login the sound server may not be up yet ("host API not found"): retry instead of
        # losing the mic for the whole session. PortAudio is re-initialized so it sees the new devices.
        delay = 1.0
        while True:
            try:
                return self._audio_stream()
            except sd.PortAudioError as e:
                log.warning("mic open failed (%s); retrying in %.0f s", e, delay)
                time.sleep(delay)
                delay = min(delay * 2, 10.0)
                try:
                    sd._terminate()
                    sd._initialize()
                except Exception:  # noqa: BLE001
                    pass

    def _audio_stream(self) -> None:
        dev = sd.query_devices(kind="input")
        rate = int(dev["default_samplerate"])
        block = round(FRAME * rate / ENGINE_RATE)
        log.info("mic: %s @ %d Hz", dev["name"], rate)
        resampler = Resampler(rate, ENGINE_RATE, FRAME)
        with sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=block,
                            callback=self.audio_callback):
            while True:
                raw = self.audio_q.get()
                for frame in resampler.process(raw):
                    asr = frame
                    if self.aec is not None:
                        try:
                            frame, asr = self.aec.process(frame)   # our own voice removed from the mic
                        except Exception:
                            log.exception("AEC failed; continuing without it")
                            self.aec = None
                    self.on_frame(frame, asr)

    def on_frame(self, frame: np.ndarray, asr: np.ndarray | None = None) -> None:
        """frame: denoised (levels, wake word); asr: what gets recorded for ASR / speaker ID."""
        asr = frame if asr is None else asr
        rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
        vad = self.vad
        self.vad_p = vad.feed(asr) if vad is not None and vad.ok and CONFIG.get("vad_enabled", True) else 1.0
        now = time.time()
        # ~6 s of history = pre-roll for interruptions and for replies that began before listening did
        self.ring, self.ring_meta = (self.ring + [asr])[-RING_FRAMES:], (self.ring_meta + [(now, rms)])[-RING_FRAMES:]
        self.mic_env.append((now, rms))               # envelope history for echo-path measurement
        cap = self.capture
        if cap is not None:                           # enrollment (or the legacy path) records on its own
            self.seg = None
            self.feed_capture(cap, asr, rms)
            return
        if self.state != IDLE:
            if CONFIG["duplex_input"]:
                if not self.enrolling:
                    self.feed_input(asr, rms)         # the user's own channel, whatever we are doing
            elif CONFIG["voice_barge"] and self.barge_ok and not self.barge_judging and not self.enrolling:
                self.check_barge(rms)                 # the user may talk over us
            return
        self.seg = None
        self.noise_floor = 0.98 * self.noise_floor + 0.02 * min(rms, 3 * self.noise_floor + 50)
        # The wake model gets the echo-cancelled audio WITHOUT noise suppression: WebRTC NS took a clear
        # 'Hey Hermes' from 0.95 down to 0.26, so it almost never fired ('10번은 불러야 반응').
        over, peak = False, 0.0
        for emb in (self.features.process_streaming(asr.tobytes()) if self.wake is not None else ()):
            for score in self.wake.process_streaming(emb):
                over |= score >= CONFIG["wake_threshold"]
                peak = max(peak, float(score))
        self.wake_streak = self.wake_streak + 1 if over else 0
        self.wake_peak = max(getattr(self, "wake_peak", 0.0), peak)
        if self.wake_streak >= CONFIG["wake_confirm_frames"]:
            peak_now = self.wake_peak
            self.wake_streak, self.wake_peak = 0, 0.0
            if self.session_thread and self.session_thread.is_alive() or self.wake_checking:
                return                                    # already starting / talking
            log.info("wake word detected (peak %.2f)", peak_now)
            self.wake_checking = True
            clip = np.concatenate(self.ring[-20:]) if self.ring else None       # the last ~1.6 s
            threading.Thread(target=self.verify_wake, args=(clip,), daemon=True).start()
        elif peak < 0.1 and self.wake_peak >= 0.3:          # a call that didn't quite make it: log for tuning
            log.info("wake word near miss (peak %.2f, threshold %.2f)", self.wake_peak, CONFIG["wake_threshold"])
            self.wake_peak = 0.0

    def verify_wake(self, clip: np.ndarray | None) -> None:
        """'Hey Hermes' heard: is it the user, or the TV? 19:16-19:38 the TV woke us 9 times in 22 minutes (every
        phrase afterwards scored user 0.45-0.50 vs TV 0.98). A wake that sounds clearly like the TV is ignored;
        calling twice within wake_retry_sec always starts (so a real call is never locked out), as does F8."""
        try:
            start = True
            if clip is not None and self.speaker.active and len(clip) >= int(0.8 * ENGINE_RATE):
                e = self.speaker.embed(clip.astype(np.float32))
                if e is not None:
                    su, sb = self.speaker._sim(e, self.speaker.ubank), self.speaker._sim(e, self.speaker.bg)
                    tv = sb >= su + CONFIG["wake_tv_margin"]
                    retry = time.time() - self.last_wake_reject < CONFIG["wake_retry_sec"]
                    log.info("wake check: user %.2f, background %.2f -> %s", su, sb,
                             "TV (ignored)" if tv and not retry else ("called again: start" if tv else "user"))
                    save_utterance(clip, "", "wake-tv" if tv else "wake-user")
                    if tv and not retry:
                        self.last_wake_reject = time.time()
                        start = False
            if start:
                self.start_session()
        except Exception:
            log.exception("wake check failed - starting anyway")
            self.start_session()
        finally:
            self.wake_checking = False

    def check_barge(self, rms: float) -> None:
        """While Hermes speaks or thinks: start a capture as soon as the user clearly talks over the echo."""
        echo, ref = self.echo_estimate()
        threshold = max(CONFIG["min_speech_rms"] * 1.2, self.noise_floor * CONFIG["speech_over_noise"],
                        echo * CONFIG["barge_echo_margin"])
        if rms < threshold:
            # leaky count: the dip between two syllables ("그만-해") must not reset it
            self.barge_streak = max(0, self.barge_streak - 1) if rms >= threshold * 0.5 else 0
            self.learn_echo(rms, ref)
            return
        self.barge_streak += 1
        if self.barge_streak < CONFIG["barge_frames"]:
            return
        sec = FRAME / ENGINE_RATE
        pre = list(self.ring[-(self.barge_streak + 8):])           # the words so far + ~0.6 s before
        cap = {"started": True, "pre": [], "frames": pre, "t0": time.time(), "timeout": 0, "waited": 0.0,
               "silence": 0.0, "voiced": self.barge_streak * sec, "done": threading.Event(), "result": None,
               "barge": True, "start_t": time.time(),
               "during": "speaking" if self.play_lock.locked() else "thinking"}
        log.info("barge-in: user speech over %s (rms %.0f, echo est %.0f, gain %.3f)", cap["during"], rms, echo,
                 self.echo_gain)
        self.barge_streak = 0
        self.barge_judging = True
        self.capture = cap
        self.watch_speaker(cap)
        self.ui_q.put(("state", LISTENING, "🎤 듣는 중…"))
        if CONFIG["smart_barge"]:
            self.duck = CONFIG["barge_duck"]                        # keep talking softly while we listen
        else:
            self.barge_in()                                         # old behaviour: stop at once
        threading.Thread(target=self.judge_barge, args=(cap,), daemon=True).start()

    def judge_barge(self, cap: dict) -> None:
        """Transcribe what the user said over us and decide: keep talking, stop, or stop and answer it."""
        decision, text = "ignore", ""
        try:
            cap["done"].wait(CONFIG["max_utterance_sec"] + 3)
            self.capture = None
            audio = cap["result"]
            if audio is not None:
                # judged audio is used up; a dropped (too short) capture stays in the ring for the next listen
                self.consumed_until = time.time()
                ok, su, sb = self.speaker.check(audio)
                if not ok:
                    log.info("barge-in: not the user's voice (user %.2f, background %.2f) - ignored", su, sb)
                    save_utterance(audio, "", "barge-other-voice")
                    audio = None
                else:
                    audio = self.speaker.trim_to_user(audio)
            if audio is not None:
                t = time.time()
                text = transcribe(audio)
                log.info("ASR %.1fs (%.1fs audio) [barge-in]: %s", time.time() - t, len(audio) / ENGINE_RATE, text)
                save_utterance(audio, text, "barge")
                if cap.get("too_long") and len(norm(text)) > 60:
                    log.warning("barge-in: runaway capture (%d chars) - ignored", len(norm(text)))
                    text = ""
                elif text and same_as_spoken(text, self.last_spoken):
                    log.info("barge-in was our own echo: %s", text)
                    text = ""
                elif text:
                    stripped = strip_echo(text, self.last_spoken)
                    if stripped != text:
                        log.info("stripped echo prefix: %s -> %s", text, stripped)
                    text = stripped if norm(stripped) else ""
            decision = barge_intent(text)
            still_talking = self.barge_ok            # False once the turn ended while the user was speaking
            if not still_talking and decision != "ignore":
                decision = "interrupt"               # we already finished: whatever they said is the reply
            if not CONFIG["smart_barge"] and decision != "ignore":
                decision = "interrupt"
            log.info("barge-in judged: %s (%s) | %s", decision, cap["during"], text)
            if decision == "interrupt":
                ctx = self.turn_ctx
                if ctx and still_talking:
                    said, unheard = self.heard_so_far(ctx)
                    self.barge_note = (
                        f"[음성 앱 메모: 사용자가 직전 요청 '{ctx['request'][:200]}'에 대한 답을 "
                        + (f"듣다가 '{said}'까지 들은 시점에 끼어들었다. " if said else "기다리던 중(아직 답 전) 끼어들었다. ")
                + (f"그 문장의 뒷부분 '{unheard[:120]}'은 못 들었다. " if unheard else "")
                        + "이번 말이 정정·추가 조건이면 반영해서 다시 답하고, 새 질문이면 그것에 답해라. "
                          "이미 말한 내용은 반복하지 마라.]")
                self.show("나", text)
                self.barge_text = text
                if still_talking:
                    self.barge_in()
            elif decision == "stop":
                self.show("나", text)
                self.stopped_by_user()
                self.barge_in()                      # go quiet and keep listening (no new request)
        except Exception:
            log.exception("barge-in judgement failed")
        finally:
            self.capture = None if self.capture is cap else self.capture
            self.hold.clear()
            self.duck = 1.0
            self.barge_judging = False
            if decision in ("ignore", "continue") and self.state != IDLE:
                self.ui_q.put(("state", SPEAKING if self.play_lock.locked() else THINKING, None))

    def speech_threshold(self) -> float:
        """RMS a frame needs to count as speech. 2.5 x the noise floor, but with the TV on all the time the floor
        learns the TV itself (~900) and 2.5 x that (~2250) is above the user's own voice (1400-2200 in the 04:17 /
        04:36 recordings): a command right after the last one opened no phrase at all (04:39:30-48, nothing logged).
        So past a loud floor only a margin over it is asked; TV-only phrases are then dropped by the speaker check."""
        nf = self.noise_floor
        return max(CONFIG["min_speech_rms"], min(nf * CONFIG["speech_over_noise"], nf * 1.2 + 200))

    def feed_capture(self, cap: dict, frame: np.ndarray, rms: float) -> None:
        """Endpointing in audio time (frame counts), not wall-clock time. No echo gate here: a reply that
        starts the instant we stop talking must be heard; an echo tail is stripped from the transcript."""
        _echo, ref = self.echo_estimate()
        threshold = self.speech_threshold()
        sec = FRAME / ENGINE_RATE
        cap["max_rms"], cap["thr"] = max(cap.get("max_rms", 0.0), rms), threshold   # diagnostics
        duplex = cap.get("duplex")
        if not cap["started"]:
            cap["waited"] += sec
            # input channel: while we play, our own residual echo must not open a phrase
            start_thr = max(threshold, _echo * CONFIG["duplex_echo_margin"]) if duplex else threshold
            if rms >= start_thr and self.vad_p < CONFIG["vad_start_p"]:      # loud but not speech: diagnostics
                self.vad_blocked = getattr(self, "vad_blocked", 0.0) + sec
                self.vad_blocked_p = max(getattr(self, "vad_blocked_p", 0.0), self.vad_p)
            if rms >= start_thr and self.vad_p >= CONFIG["vad_start_p"]:     # loud AND speech
                cap["started"], cap["silence"] = True, 0.0
                cap.setdefault("start_t", time.time())
                cap["frames"] = list(self.ring[-12:])               # ~1 s pre-roll from the ring
                if not duplex:
                    self.ui_q.put(("state", LISTENING, "🎤 듣는 중… (말씀하세요)"))
            elif cap["waited"] > cap["timeout"]:
                cap["done"].set()                                   # result stays None
            elif ref < 800:                                         # learn the room, not our echo
                self.noise_floor = 0.95 * self.noise_floor + 0.05 * rms
            return
        cap["frames"].append(frame)
        sustain = max(threshold * CONFIG["sustain_ratio"], self.noise_floor * 1.5)   # hysteresis
        if cap.get("barge"):                       # we may still be talking (softly): don't count our echo
            sustain = max(sustain, _echo * CONFIG["barge_echo_margin"])
        elif duplex:
            sustain = max(sustain, _echo * CONFIG["duplex_echo_margin"])
        if rms >= sustain and self.vad_p >= CONFIG["vad_keep_p"]:   # TV music alone no longer holds it open
            cap["silence"] = 0.0
            cap["voiced"] = cap.get("voiced", 0.0) + sec
            if cap.get("barge") and cap["voiced"] >= CONFIG["barge_hold_sec"] and not self.hold.is_set():
                self.hold.set()                    # a long remark is rarely just '응': pause until judged
                log.info("barge-in: user still talking, pausing playback")
        else:
            cap["silence"] += sec
        too_long = len(cap["frames"]) * sec > cap.get("max_sec", CONFIG["max_utterance_sec"])
        cap["too_long"] = too_long                 # ended by the length cap: usually the TV kept it open
        if cap["silence"] >= CONFIG["silence_sec"] or too_long or cap.get("user_gone"):
            if cap.get("voiced", 0.0) < CONFIG["min_voiced_sec"]:      # a click or cough: keep waiting
                if cap.get("barge"):                                   # a false barge-in: nothing to keep
                    cap["done"].set()
                    return
                cap["waited"] += len(cap["frames"]) * sec              # that time still counts as waiting
                cap["noise_resets"] = cap.get("noise_resets", 0) + 1
                cap.update(started=False, frames=[], pre=[], voiced=0.0, silence=0.0)
                cap.pop("start_t", None)
                cap.pop("user_gone", None)
                if not duplex:
                    self.ui_q.put(("state", LISTENING, None))
                return
            cap["result"] = np.concatenate(cap["frames"])
            cap["done"].set()

    # ── the user's own input channel (duplex_input) ──
    def input_status(self, text: str) -> None:
        self.ui_q.put(("input", text, None))

    def new_segment(self) -> dict:
        seg = {"started": False, "pre": [], "frames": [], "t0": time.time(), "timeout": float("inf"),
               "waited": 0.0, "silence": 0.0, "done": threading.Event(), "result": None, "duplex": True,
               "max_sec": CONFIG["max_utterance_sec"]}
        self.watch_speaker(seg)                       # ends the phrase when the user stops but the TV doesn't
        self.watch_stop(seg)                          # '그만 그만 그만해…' over us: stop before the phrase ends
        return seg

    def watch_stop(self, seg: dict) -> None:
        """While we speak or think, peek at a phrase that is still going on. 19:59 '그건 TV 소리야 … 그만해 그만해
        그만하라고' ran 12.7 s and only then stopped us: the user kept repeating it because nothing happened. Every
        ~1.5 s of new audio (from 2 s on) the phrase so far is written down; a stop / 'that's wrong' / 'not called'
        stops us right away. The finished phrase is still handled as usual (a new request in it is not lost)."""
        sec = FRAME / ENGINE_RATE
        first, step = int(CONFIG.get("early_stop_after_sec", 2.0) / sec), int(1.5 / sec)

        def run() -> None:
            nxt = first
            while not seg["done"].wait(0.3):
                frames = seg.get("frames") or []
                if not seg.get("started") or not self.barge_ok or len(frames) < nxt:
                    if not seg.get("started"):
                        nxt = first
                    continue
                nxt = len(frames) + step
                audio = np.concatenate(frames)
                if self.speaker.active:
                    ok, _su, _sb = self.speaker.check(audio, strict=True)
                    if not ok:
                        continue
                try:
                    text = transcribe(audio, second_pass=False)
                except RuntimeError:
                    continue
                if not self.barge_ok or seg["done"].is_set() and seg.get("result") is None:
                    return
                seg["peek"] = (text, len(audio))          # the untrimmed phrase so far, written down
                t = re.sub(r"[.,!?~…]+", " ", text)
                if barge_intent(t) == "stop" or is_oops_reaction(t) or is_not_called(t) or tail_stop(t):
                    log.info("early stop while the phrase goes on (%.1fs): %s", len(frames) * sec, text)
                    seg["early_stopped"] = text
                    self.input_status("✋ 멈췄어요")
                    self.stopped_by_user()
                    self.barge_in()
                    return

        threading.Thread(target=run, daemon=True).start()

    def feed_input(self, asr: np.ndarray, rms: float) -> None:
        """Audio thread: cut the mic into phrases continuously; each finished phrase goes to input_worker."""
        seg = self.seg
        if seg is None:
            seg = self.seg = self.new_segment()
        was_started = seg["started"]
        self.feed_capture(seg, asr, rms)
        if seg["started"] and not was_started:
            seg["busy_at_start"] = self.barge_ok
            self.input_status("🗣 말씀 듣는 중…")
        elif was_started and not seg["started"]:
            self.input_status("👂 듣고 있어요")               # a click or cough, not a phrase
        if seg["done"].is_set():
            self.seg = None
            if seg["result"] is not None:
                self.input_status("✍️ 받아 적는 중…")
                self.seg_q.put(seg)

    def input_worker(self) -> None:
        while True:
            seg = self.seg_q.get()
            self.worker_busy = True
            try:
                self.handle_segment(seg)
            except Exception:
                log.exception("input phrase failed")
            finally:
                self.worker_busy = False

    def handle_segment(self, seg: dict) -> None:
        """One phrase from the input channel: is it the user? what did they say? and what should happen now."""
        audio = seg["result"]
        if self.state == IDLE:                            # the conversation ended meanwhile
            self.input_status("💤 F8 또는 \"Hey Hermes\"로 불러 주세요")   # not left at '받아 적는 중…'
            return
        # strict only while we are still talking NOW: a reply that began on our last word but is judged after we
        # stopped is an answer, not an interruption (16:55 '계속' x2 dropped as 'not the user' under the strict rule)
        ok, su, sb = self.speaker.check(audio, lenient=not self.barge_ok, strict=bool(self.barge_ok))
        pre_text = None
        if not ok and self.awaiting_approval:
            # waiting for 응/아니 to '실행할까요?': read it by its words even inside TV sound (18:02 '어 실행해, 그래 실행'
            # was in a 30-s TV stretch with no clearly-user window, and the request was denied by timeout)
            try:
                heard = transcribe(self.speaker.trim_to_user(audio))
            except RuntimeError:
                heard = ""
            if approval_intent(heard, clear_only=True):
                log.info("input: approval answer kept on its words (user %.2f, background %.2f): %s", su, sb, heard)
                ok, pre_text = True, heard
        if not ok and not self.barge_ok and len(audio) < 7 * ENGINE_RATE and self.speaker.maybe_user(audio):
            # A short phrase that sounds a bit like the user while we wait for their answer: 1.5-s windows mix the
            # TV into a 0.8-s '계속' (0.70 vs 0.69). Write it down and keep it only if it is an answer or a command.
            try:
                pre_text = transcribe(self.speaker.trim_to_user(audio))
            except RuntimeError:
                pre_text = ""
            if is_reply_like(pre_text):
                log.info("input: short reply kept on its words (user %.2f, background %.2f): %s", su, sb, pre_text)
                ok = True
            else:
                log.info("input: sounded a bit like the user but is not a reply (%s) - ignored", pre_text[:60])
        if not ok:
            self.last_reject_t = time.time()
            log.info("input: not the user (user %.2f, background %.2f) - ignored %.1fs", su, sb,
                     len(audio) / ENGINE_RATE)
            save_utterance(audio, "", "other-voice")
            self.input_status("🚫 다른 목소리(TV) — 무시했어요")
            return
        raw = audio
        # the window-by-window trim costs 0.5-2 s: not when the whole phrase is clearly the user (no TV around it)
        # or when it was already written down above
        clear = su >= CONFIG["speaker_strong_sim"] and su - sb >= CONFIG["speaker_strong_margin"]
        if not pre_text and not clear:
            audio = self.speaker.trim_to_user(audio)
        t = time.time()
        try:
            # no Whisper re-check over the app: it took 39.5 s on TV sound while the news played (19:33)
            text = pre_text if pre_text else transcribe(audio, second_pass=not (self.barge_ok or seg.get("busy_at_start")))
        except RuntimeError as exc:                      # 'no speech was heard': a noise, not words
            log.info("input: no words in %.1fs (%s)", len(audio) / ENGINE_RATE, exc)
            self.input_status("👂 듣고 있어요")
            return
        peek = seg.get("peek")
        if pre_text is None and peek and peek[1] >= 0.7 * len(raw) and \
                len(norm(text)) < 0.7 * len(norm(peek[0])) and looks_like_request(peek[0]):
            # 00:18:57 the peek heard '너 무슨 모델이야 지금'; the trimmed final audio (3.0 s) gave '너 뭐냐고 분들이'
            log.info("final transcript lost words - using the earlier one: %r -> %r", text, peek[0])
            text = peek[0]
        if pre_text is None and text and looks_like_request(text) and not is_not_called(text) \
                and len(audio) >= 2 * ENGINE_RATE:
            # passed the plain voice check (no rescue) and is a real request: one more sample of the user's voice
            threading.Thread(target=self.speaker.learn_user, args=(audio,), daemon=True).start()
        busy = self.barge_ok                             # we are speaking / thinking right now
        if seg.get("early_stopped") and (barge_intent(text) == "stop" or tail_stop(text)) and not is_not_called(text):
            log.info("ASR (already stopped early): %s", text)
            return
        self.last_asr = (round(time.time() - t, 2), round(len(audio) / ENGINE_RATE, 1))
        log.info("ASR %.1fs (%.1fs audio)%s: %s", time.time() - t, len(audio) / ENGINE_RATE,
                 " [over the app]" if busy or seg.get("busy_at_start") else "", text)
        save_utterance(raw, text, "over" if busy else "")
        start_t = seg.get("start_t", time.time())
        near_play = busy or seg.get("busy_at_start") or \
            start_t - self.last_play_end < self.playback_tail() + 1.0
        if text and near_play and same_as_spoken(text, self.last_spoken):
            log.info("input: our own voice echoed back: %s", text)
            threading.Thread(target=self.speaker.learn_app, args=(raw,), daemon=True).start()
            self.input_status("🔁 제 목소리가 들어왔어요 — 무시")
            return
        if text and near_play:
            stripped = remove_echo(strip_echo(text, self.last_spoken), self.recent_spoken())
            if stripped != text:
                log.info("removed our own echo: %s -> %s", text, stripped)
            if norm(text) and len(norm(stripped)) <= 1:          # it was all our own voice
                threading.Thread(target=self.speaker.learn_app, args=(raw,), daemon=True).start()
                self.input_status("🔁 제 목소리가 들어왔어요 — 무시")
                return
            text = stripped
        if not norm(text):
            self.input_status("👂 듣고 있어요")
            return
        if is_vocab_noise(text, busy=self.barge_ok or bool(seg.get("busy_at_start"))):
            # the recognizer printed its own hint words on TV sound: '메모장, 헤르메스' cut off the news (19:33)
            log.info("input: only the recognizer's hint words (noise) - ignored: %s", text)
            self.input_status("📺 잡음이라서 무시했어요")
            return
        if seg.get("too_long") and len(norm(text)) > 60:
            # The TV kept the phrase open for 30 s. Before dropping it, cut down to the clearly-user windows only:
            # 17:32 '아니 아니 그거는 내가 한 소리가냐, 티비 소리야 무시하라고' was dropped whole (76 chars with TV).
            core = self.speaker.trim_strict(raw)
            short = ""
            if core is not None and len(core) < len(audio):
                try:
                    short = transcribe(core)
                except RuntimeError:
                    short = ""
            if short and len(norm(short)) > 60:
                # still long (the user spoke before AND after a TV stretch): the opening sentences are theirs
                lead, n = [], 0
                for s in re.split(r"(?<=[.?!])\s+", short.strip()):
                    if lead and n + len(norm(s)) > 45:
                        break
                    lead.append(s)
                    n += len(norm(s))
                short = " ".join(lead)
            if short and len(norm(short)) <= 60:
                log.info("runaway phrase cut to the user's part: %r -> %r", text[:80], short)
                text = short
            else:
                log.warning("runaway phrase (%.0fs, %d chars) ignored", len(audio) / ENGINE_RATE, len(norm(text)))
                self.input_status("🚫 주변 소리가 섞인 긴 소리 — 무시")
                return
        if not busy:                                     # we are listening: that's the next request
            self.show("나", clean_utterance(text))               # the chat shows what will actually be sent
            self.input_status("✅ 들었어요")
            self.text_q.put(text)
            return
        if is_oops_reaction(text) and not self.awaiting_approval:
            # '아니아니아니' / '그만그만' while we talk or think: we got something wrong - stop and listen again
            log.info("input over the app: the user says we got it wrong - stopping to listen: %s", text)
            self.show("나", clean_utterance(text))
            self.input_status("🙇 잘못했네요 — 다시 들을게요")
            self.resume, self.resume_ok = None, False
            self.text_q.put(text)
            self.barge_in()
            return
        decision = barge_intent(text)
        if decision == "interrupt" and su < CONFIG["speaker_accept_sim"] and not is_directed_at_us(text) \
                and not (self.awaiting_model and voice_model_choice(text, awaiting=True)):
            # 18:33-18:34: four TV lines in a voice close to the user's ('가축이라서 그렇다고요', '군대 모습이 있길래…')
            # each cut off '에너지 섹터 뉴스 정리해 줘'. While we work, only a command, a correction, a stop or words
            # said to us interrupt; TV chatter is dropped and the work goes on.
            log.info("input over the app: not said to us (user %.2f) - ignored: %s", su, text[:80])
            self.input_status("📺 TV 소리 같아서 무시했어요")
            return
        if not CONFIG["voice_barge"]:                    # no interrupting: answer it after this reply
            self.show("나", clean_utterance(text))
            log.info("input over the app, queued: %s", text)
            self.input_status("⏸ 지금 답이 끝나면 처리할게요")
            self.text_q.put(text)
            return
        log.info("input over the app judged: %s | %s", decision, text)
        if decision in ("continue", "ignore"):
            self.input_status("👍 맞장구 — 계속 말할게요")
            return
        self.show("나", clean_utterance(text))
        if decision == "stop":
            self.input_status("✋ 멈췄어요")
            self.stopped_by_user()
            self.barge_in()
            return
        ctx = self.turn_ctx                              # a question / correction: stop and answer that
        if is_not_called(text):                          # '안 불렀다고': stop what we're doing, the loop ends it
            self.input_status("🙇 잘못 들었네요 — 들어갈게요")
            self.text_q.put(text)
            self.barge_in()
            return
        if ctx and not ctx["said"] and not self.awaiting_approval and is_restatement(ctx["request"], text):
            # 20:20 '응급증 시 브리핑 좀 해줘봐' (misheard) then '미국 증시 브리핑을 하니까': the same request said again,
            # not a new one. The misheard one went to the background, ran 216 s and read a KOSPI briefing afterwards.
            log.info("input over the app: the last request said again - replacing it: %s -> %s",
                     ctx["request"][:60], text[:60])
            self.cancel_jobs("restated")
            self.barge_note = (f"[음성 앱 메모: 직전 요청 '{ctx['request'][:120]}'은 잘못 알아들은 것이다. 그 내용은 버리고 "
                               "이번 말만 기준으로 답해라.]")
            self.input_status("↪ 다시 말씀하신 걸로 할게요")
            self.text_q.put(text)
            self.barge_in()
            return
        if ctx and not ctx["said"] and not is_correction(text) and not self.awaiting_approval:
            # A NEW request while we are still working on the last one (nothing answered yet): keep that one
            # running in the background and take this one now, instead of throwing the first away.
            log.info("input over the app: new request while working - previous one goes to the background: %s",
                     text[:80])
            self.input_status("⏩ 하던 작업은 계속 — 이 말 먼저 들을게요")
            self.detach_request = True
            self.text_q.put(text)
            return
        if ctx:
            said, unheard = self.heard_so_far(ctx)
            self.barge_note = (
                f"[음성 앱 메모: 사용자가 직전 요청 '{ctx['request'][:200]}'에 대한 답을 "
                + (f"듣다가 '{said}'까지 들은 시점에 끼어들었다. " if said else "기다리던 중(아직 답 전) 끼어들었다. ")
                + (f"그 문장의 뒷부분 '{unheard[:120]}'은 못 들었다. " if unheard else "")
                + "이번 말이 정정·추가 조건이면 반영해서 다시 답하고, 새 질문이면 그것에 답해라. "
                  "이미 말한 내용은 반복하지 마라.]")
        self.input_status("↪ 끼어들기 — 이 말에 답할게요")
        self.resume_ok = True                            # if this turns out to be the TV, the cut answer comes back
        self.text_q.put(text)
        self.barge_in()

    def drain_input(self) -> None:
        self.seg = None
        for q in (self.seg_q, self.text_q):
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break

    def hear_input(self, timeout: float) -> str | None:
        """Next thing the user said on the input channel (None after `timeout` of silence, or F8). Waiting
        is extended while they are mid-phrase or it is being transcribed (other voices: 30 s at most)."""
        self.set_state(LISTENING)
        if self.text_q.empty() and not (self.seg and self.seg.get("started")) and not self.worker_busy:
            self.input_status("👂 듣고 있어요")
        deadline = time.time() + timeout
        hard_stop = deadline + 30
        self.vad_blocked, self.vad_blocked_p = 0.0, 0.0
        while True:
            try:
                return self.text_q.get(timeout=0.1)
            except queue.Empty:
                pass
            if self.interrupt.is_set():
                return None
            self.reap_jobs()
            if not self.job_q.empty() and not (self.seg and self.seg.get("started")) and not self.worker_busy:
                return self.job_q.get_nowait()           # a background answer is ready (user not mid-sentence)
            now = time.time()
            if (self.seg is not None and self.seg.get("started")) or self.worker_busy or not self.seg_q.empty():
                deadline = min(hard_stop, max(deadline, now + 1.0))
            if now > deadline and self.running_background():
                # don't end the conversation while a request is still being worked on: its answer comes here
                deadline, hard_stop = now + 5, now + 35
                self.input_status("⏳ 작업 진행 중 — 그동안 말씀하셔도 돼요")
                continue
            if now > deadline:
                log.info("no phrase heard in %.0fs (noise floor %.0f, speech threshold %.0f; loud but not speech "
                         "by VAD %.1fs, best %.2f)", timeout, self.noise_floor, self.speech_threshold(),
                         getattr(self, "vad_blocked", 0.0), getattr(self, "vad_blocked_p", 0.0))
                return None

    def playback_tail(self) -> float:
        """How long after the last written sample our voice is still audible (TV / output delay). The measured
        echo delay jumps around (0.32-0.88 s in one session), so it can only make this longer, never shorter."""
        return min(1.5, max(CONFIG["playback_tail_sec"], self.echo_delay or 0.0))

    def resume_early_speech(self, cap: dict) -> None:
        """Replies often start the moment our voice stops, before this listen began: the TV plays our voice
        ~0.8 s late, and wrapping up a turn or a dismissed interruption takes a moment. Those first words are
        already in the ring, so start the capture with them instead of waiting for the next loud frame (which
        only brought back ~1 s and lost the rest, or nothing at all for a short '응 계속해')."""
        meta, ring = self.ring_meta, self.ring
        n = min(len(meta), len(ring))
        if not n:
            return
        meta, ring = meta[-n:], ring[-n:]
        # before this: our own voice still coming back through the TV; and never re-hear consumed audio
        since = max(self.last_play_end + self.playback_tail() - 0.1, self.consumed_until)
        idx = [i for i, (t, _) in enumerate(meta) if t >= since]
        if not idx:
            return
        thr = self.speech_threshold()
        voiced = [i for i in idx if meta[i][1] >= thr]
        sec = FRAME / ENGINE_RATE
        if len(voiced) * sec < CONFIG["min_voiced_sec"]:
            return
        first = max(idx[0], voiced[0] - 4)
        cap.update(started=True, frames=list(ring[first:]), voiced=len(voiced) * sec,
                   silence=(n - 1 - voiced[-1]) * sec, start_t=meta[voiced[0]][0])
        log.info("listen: picked up %.1fs of speech that began %.2fs after playback, before listening started",
                 (n - first) * sec, meta[voiced[0]][0] - self.last_play_end)

    def watch_speaker(self, cap: dict) -> None:
        """With the TV on, the level never drops, so the capture ran on until the 30-s cap. Every ~0.4 s
        check whether the newest 1.5 s still sounds like the enrolled user; once they were heard and then
        haven't been for speaker_gone_sec, end the capture (the TV part is trimmed afterwards)."""
        if not self.speaker.active:
            return
        sec = FRAME / ENGINE_RATE
        need = int(1.5 / sec)
        # a pause mid-sentence over the TV dips to ~0.6 ('그건 내가 | 가 티비를…' got split): only clear drops count
        hi, lo = CONFIG["speaker_trim_sim"], CONFIG["speaker_edge_sim"]

        def run() -> None:
            seen = low_since = None
            checked = 0
            while not cap["done"].wait(0.4):
                frames = cap.get("frames") or []
                if len(frames) < checked:                    # a click was discarded: start over
                    seen = low_since = None
                    checked = 0
                if not cap.get("started") or len(frames) < need or len(frames) == checked:
                    continue
                checked = len(frames)
                s = self.speaker.user_sim(np.concatenate(frames[-need:]))
                if s is None:
                    continue
                if s >= hi:
                    seen, low_since = checked, None
                elif s < lo and seen is not None:
                    low_since = checked if low_since is None else low_since
                    if (checked - low_since) * sec >= CONFIG["speaker_gone_sec"]:
                        log.info("speaker: user stopped talking (now %.2f) while other sound goes on - ending capture", s)
                        cap["user_gone"] = True
                        return
                else:
                    low_since = None

        threading.Thread(target=run, daemon=True).start()

    def listen_once(self, timeout: float, max_sec: float | None = None) -> np.ndarray | None:
        """Record one utterance (None on timeout or user cancel); max_sec caps its length."""
        self.set_state(LISTENING)
        cap = {"started": False, "pre": [], "frames": [], "t0": time.time(), "timeout": timeout,
               "waited": 0.0, "silence": 0.0, "done": threading.Event(), "result": None,
               "max_sec": max_sec or CONFIG["max_utterance_sec"]}
        # Our voice is still coming out of the TV for a moment: don't start a capture on that tail. Frames keep
        # going into the ring meanwhile, so a reply that starts right away is picked up below, not lost.
        wait = self.last_play_end + self.playback_tail() - time.time()
        if 0 < wait <= 2.0:
            time.sleep(wait)
        self.resume_early_speech(cap)
        self.capture = cap
        self.watch_speaker(cap)
        hard_deadline = cap["t0"] + timeout + CONFIG["max_utterance_sec"] + 5
        outcome = "?"
        try:
            while not cap["done"].wait(0.1):
                if self.interrupt.is_set():
                    outcome = "interrupted"
                    return None
                # The frame-driven checks need frames; only if the mic stream really stalls, time out here.
                if time.time() > (cap["t0"] + timeout + 5 if not cap["started"] else hard_deadline):
                    outcome = "wall-clock timeout (mic stalled?)"
                    return None
            outcome = "speech" if cap["result"] is not None else "no speech"
            self.last_capture = cap
            return cap["result"]
        finally:
            self.capture = None
            self.consumed_until = time.time()             # never picked up again as 'early speech'
            since_play = cap.get("start_t", 0) - self.last_play_end if cap.get("start_t") else None
            log.info("listen: %s | waited %.1fs, frames %d, max rms %.0f vs thr %.0f, noise %.0f, resets %d, "
                     "start %.2fs after playback, echo gain %.2f delay %s", outcome, cap.get("waited", 0),
                     len(cap.get("frames", [])), cap.get("max_rms", 0), cap.get("thr", 0), self.noise_floor,
                     cap.get("noise_resets", 0), since_play if since_play is not None else -1, self.echo_gain,
                     self.echo_delay)

    def hear(self, timeout: float) -> str | None:
        """listen_once + transcription; '' when speech was unintelligible."""
        if CONFIG["duplex_input"]:
            return self.hear_input(timeout)
        deadline = time.time() + CONFIG["max_utterance_sec"] + 10
        while self.barge_judging and time.time() < deadline:   # the user is mid-sentence over our last words
            time.sleep(0.05)
        if self.barge_text is not None:                        # judged as a real interruption: that's the reply
            text, self.barge_text = self.barge_text, None
            self.interrupt.clear()
            return text
        deadline = time.time() + timeout
        hard_stop = deadline + 30                          # other voices can extend the wait this much at most
        attempts = 0
        while attempts < 3:
            barged = False
            audio = self.listen_once(timeout)
            if audio is None:
                return None
            ok, su, sb = self.speaker.check(audio)
            if not ok:                                     # TV / other people: not for us, keep listening
                log.info("speaker: not the user (user %.2f, background %.2f) - ignored %.1fs", su, sb,
                         len(audio) / ENGINE_RATE)
                save_utterance(audio, "", "other-voice")
                # time spent hearing the TV is not the user's silence: give that time back (up to 30 s total)
                extra = min(len(audio) / ENGINE_RATE + 1.0, max(0.0, hard_stop - deadline))
                deadline += extra
                timeout = deadline - time.time()
                if timeout < 1.5:
                    return None
                continue
            raw = audio                                    # saved whole: shows what trimming removed
            audio = self.speaker.trim_to_user(audio)       # TV before/after the user's words: cut off
            attempts += 1
            self.set_state(THINKING, "💭 받아 적는 중…")
            t = time.time()
            text = transcribe(audio)
            self.last_asr = (round(time.time() - t, 2), round(len(audio) / ENGINE_RATE, 1))
            log.info("ASR %.1fs (%.1fs audio)%s: %s", time.time() - t, len(audio) / ENGINE_RATE,
                     " [barge-in]" if barged else "", text)
            save_utterance(raw, text)
            if (getattr(self, "last_capture", None) or {}).get("too_long") and len(norm(text)) > 60:
                # 30 s without a pause and a wall of text: the TV/room talked over the request. Sending that
                # to Hermes starts minutes of work on noise (or a model switch picked out of the babble).
                log.warning("runaway capture (%.0fs, %d chars) not sent to Hermes", len(audio) / ENGINE_RATE,
                            len(norm(text)))
                return ""
            if text and same_as_spoken(text, self.last_spoken):
                log.info("discarded as echo of our own speech: %s", text)    # never answer ourselves
                continue
            cap = getattr(self, "last_capture", None) or {}
            near_playback = barged or (cap.get("start_t", 0) - self.last_play_end < 1.5)
            stripped = strip_echo(text, self.last_spoken) if text and near_playback else text
            if stripped != text:
                log.info("stripped echo prefix: %s -> %s", text, stripped)
                if not norm(stripped):
                    continue
                text = stripped
            if text:
                self.show("나", text)
            return text
        return ""

    # ── session control ──
    def start_session(self) -> None:
        with self.lock:
            if self.session_thread and self.session_thread.is_alive():
                return
            self.interrupt.clear()
            self.session_thread = threading.Thread(target=self.session_loop, daemon=True)
            self.session_thread.start()

    def on_hotkey(self) -> None:
        if self.state == IDLE:
            log.info("hotkey: start")
            self.start_session()
        elif self.state in (THINKING, SPEAKING):
            log.info("hotkey: barge-in")
            self.barge_in()
        else:                                        # listening -> end the conversation
            log.info("hotkey: stop listening")
            self.interrupt.set()

    def stopped_by_user(self) -> None:
        """'그만': the answer is not wanted. Never bring it back, and tell Hermes so with the next message -
        20:20 '됐어 됐어. 말해.' after '그만 그만' made Hermes read the whole news briefing again from the start."""
        self.resume, self.resume_ok = None, False
        ctx = self.turn_ctx
        req = f"'{ctx['request'][:120]}'" if ctx else "직전 요청"
        self.barge_note = (f"[음성 앱 메모: 사용자가 {req}에 대한 답을 '그만'이라며 중간에 멈췄다. 그 답을 처음부터 "
                           "다시 하거나 이어서 하지 마라. 이번 말에만 답해라.]")

    def barge_in(self) -> None:
        self.interrupt.set()
        resp = self.http_resp
        if resp is not None:
            try:
                resp.close()                         # disconnect = Hermes interrupts the turn
            except Exception:
                pass

    def pick_session(self) -> str:
        """Continue the previous conversation if it ended within conversation_memory_min, else start fresh."""
        keep = CONFIG["conversation_memory_min"]
        last_id, last_at = CONFIG.get("last_session_id"), float(CONFIG.get("last_session_at") or 0)
        if last_id and keep != 0 and (keep < 0 or time.time() - last_at < keep * 60):
            self.session_turns = int(CONFIG.get("last_session_turns") or 0)
            if self.session_turns >= CONFIG["conversation_max_turns"]:
                return self.fresh_session(f"{self.session_turns} turns")
            tokens = hermes_context_tokens(last_id)        # the turn counter resets with app restarts; this doesn't
            if tokens and tokens >= CONFIG["rollover_tokens"]:
                return self.fresh_session(f"{tokens} tokens - before Hermes has to compact")
            if CONFIG.get("last_session_model", "default") != voice_model_key():
                return self.fresh_session(f"voice model is now {voice_model_key()}")   # a conversation keeps its model
            log.info("continuing conversation %s (%.0f min ago, %d turns)", last_id, (time.time() - last_at) / 60,
                     self.session_turns)
            return last_id
        self.session_turns = 0
        save_settings(last_session_turns=0, last_session_model=voice_model_key())
        return f"voice-{uuid.uuid4().hex[:16]}"

    def fresh_session(self, reason: str) -> str:
        """New Hermes conversation that still knows the last request/answer (one-shot note on the next message)."""
        new_id = f"voice-{uuid.uuid4().hex[:16]}"
        self.session_turns = 0
        save_settings(last_session_id=new_id, last_session_at=time.time(), last_session_turns=0,
                      last_session_model=voice_model_key())
        log.warning("new conversation (%s) -> %s", reason, new_id)
        if len(self.recent) >= 2:                          # several recent exchanges: carry them all over
            lines = " / ".join(f"사용자: '{q[:150]}' → 너: '{a[:200]}'" for q, a in self.recent)
            self.turn_note = (self.turn_note + " " + (
                f"[음성 앱 메모: 대화가 길어져서 새 대화로 이어 간다. 최근 대화(오래된 것부터): {lines}. "
                "이번 말이 이어지는 이야기일 수 있으니 함께 보고 답해라. 이 메모 이야기는 꺼내지 마라.]")).strip()
        elif self.last_request or self.last_answer:
            self.turn_note = (self.turn_note + " " + (
                f"[음성 앱 메모: 이전 대화가 길어지거나 꼬여서 새 대화로 이어 간다. 직전 요청: "
                f"'{self.last_request[:200]}', 직전 너의 답: '{self.last_answer[:300]}'. 이번 말이 그에 대한 정정이나 "
                "이어 말하기일 수 있으니 함께 보고 답해라.]")).strip()
        return new_id

    def session_loop(self) -> None:
        session_id = self.pick_session()
        log.info("session start %s", session_id)
        self.drain_input()                                 # nothing left over from the last conversation
        self.play(BEEP_START)
        if self.job_q.empty():
            # a notice the nightly run left (e.g. 'time to train the 9B') replaces the greeting, once
            self.say(take_pending_notice() or random.choice(CONFIG["greetings"]))  # greet instead of silently waiting
        # (called back to report a finished background job: hear() hands that over first)
        timeout, first, misses = CONFIG["first_listen_sec"], True, 0
        try:
            while True:
                self.interrupt.clear()
                note = ""
                try:
                    text = self.hear(timeout)
                    note, self.barge_note = self.barge_note, ""     # only for the message that interrupted
                except Exception as exc:
                    log.exception("ASR failed")              # details go to the log, never to the user
                    text = ""
                    if misses >= 1:                          # repeated: explain cause + fix once
                        self.say(explain_error(exc))
                        break
                if isinstance(text, JobEvent):               # a background request finished / needs approval
                    self.handle_job_event(text)
                    timeout = CONFIG["followup_sec"]
                    first = False
                    continue
                if text is None or self.interrupt.is_set():
                    if text is None and not self.interrupt.is_set():
                        # never vanish with a bare beep: say that we're going quiet and how to come back
                        self.say(CONFIG["no_speech_prompt"] if first else CONFIG["end_prompt"])
                    break
                if not text:                                  # unintelligible / ASR hiccup: ask again
                    misses += 1
                    if misses > 2:
                        break
                    self.say(CONFIG["not_understood_prompt"])
                    continue
                first, misses = False, 0
                timeout = CONFIG["followup_sec"]
                if is_end_command(text):
                    log.info("end of conversation by voice: %s", text)
                    break
                if is_restart_command(text):
                    self.say("앱을 다시 시작할게요. 잠시 후에 다시 불러 주세요.")
                    save_settings(last_session_id=session_id, last_session_at=time.time())
                    restart_app()
                if self.handle_speaker(text):
                    continue
                sc = strata_command(text)
                if sc:                                    # '스트라타 켜 줘 / 꺼 줘 / 켜져 있어?': by hand, here
                    self.handle_strata(sc)
                    continue
                res = getattr(self, "resume", None)
                if is_not_called(text) and res and time.time() - res["t"] < 90:
                    # the TV cut our answer off and the user says so: go back to it instead of leaving (19:33)
                    log.info("user says the interruption was the TV - resuming %d sentences: %s", len(res["unsaid"]),
                             text)
                    self.resume = None
                    self.cancel_jobs("not called")
                    self.say("아, 티비 소리였네요. 이어서 말할게요.")
                    chunk = res["unsaid"][:spoken_limit()]
                    self.more = res["unsaid"][spoken_limit():]
                    for s in chunk:
                        self.say(s)
                    if self.more:
                        self.say(CONFIG["more_prompt"])
                        timeout = CONFIG["question_followup_sec"]
                    continue
                if is_oops_reaction(text) and not self.awaiting_approval:
                    # '아니아니아니', '그게 아니라': own the mistake, don't send it to Hermes, and listen for the fix.
                    # The next thing the user says is read as the correction of what we got wrong.
                    log.info("user says we got it wrong - listening for the correction: %s", text)
                    self.say(CONFIG["oops_ack"])
                    self.barge_note = ("[음성 앱 메모: 사용자가 방금 앱의 답을 '" + text[:40] + "'라며 끊었다. 직전 요청을 "
                                       "잘못 알아들었거나(주변 소리를 요청으로 착각했을 수도 있다) 답이 틀렸다는 뜻이다. "
                                       "직전 답을 되풀이하지 말고 이번 말을 기준으로 다시 이해해서 답해라.]")
                    timeout = CONFIG["question_followup_sec"]
                    continue
                if is_not_called(text) and request_in_not_called(text):
                    # 'TV 소리 듣지 말고 미국 증시 브리핑 해': drop what the TV started, answer the real request
                    real = request_in_not_called(text)
                    log.info("user says the last one was the TV, real request: %s -> %s", text, real)
                    self.cancel_jobs("not called")
                    self.say("아, 티비 소리였네요.")
                    text = real
                elif is_not_called(text):                 # '안 불렀다고' / '그건 티비 소리라고': our mistake
                    log.info("user says we were not called: %s", text)
                    self.cancel_jobs("not called")
                    self.say("아, 제가 잘못 들었네요. 들어갈게요.")
                    break
                if (is_tv_like(text) or not looks_like_request(text)) and not self.awaiting_model and \
                        not self.awaiting_voice:
                    # 04:30 '내 내가 봉쇄했는데', TV dialogue: not a question, not a command, not said to us
                    log.info("not a request (not sent to Hermes): %s", text)
                    self.input_status("📺 요청이 아닌 것 같아서 넘겼어요")
                    continue
                if self.running_background() and re.search(
                        r"((작업|찾던|아까|그거|백그라운드).*(취소|그만|멈춰|중단|관둬))|((취소|중단)해.*(작업|찾던))", text):
                    self.cancel_jobs(f"by voice: {text[:60]}")
                    self.say("진행 중이던 작업을 취소했어요.")
                    continue
                if is_stop_request(text):                 # '그만해 때려쳐': stop here, never a request to Hermes
                    log.info("stop by voice (not sent to Hermes): %s", text)
                    self.resume = None                        # a stopped answer never comes back
                    self.say(CONFIG["stop_ack"])
                    continue
                follow = followup_kind(text)
                if self.more and (is_more_command(text) or follow):   # '계속' -> the next part of the long answer
                    chunk, self.more = self.more[:spoken_limit()], \
                        self.more[spoken_limit():]
                    for s in chunk:
                        self.say(s)
                    if self.more:
                        self.say(CONFIG["more_prompt"])
                        timeout = CONFIG["question_followup_sec"]
                    continue
                mem = memory_command(text)
                if mem is not None:
                    session_id = self.handle_memory(mem, session_id)
                    continue
                if self.handle_escalation_default(text):
                    continue
                if self.handle_model(text):
                    if self.awaiting_model:                   # list read out: give time to pick one
                        timeout = CONFIG["question_followup_sec"]
                    continue
                if self.handle_voice(text):
                    if self.awaiting_voice:                   # tour finished: give time to pick a name
                        timeout = CONFIG["question_followup_sec"]
                    continue
                if self.extras.handle(text):             # media / timers / notes: instant, no Hermes
                    continue
                if self.handle_volume(text):
                    continue
                if note:                                 # interrupted mid-answer: tell Hermes where it stopped
                    self.turn_note = (self.turn_note + " " + note).strip()
                if follow and self.last_answer:          # '계속해' / '더 자세히': go on, don't start over
                    said = self.last_answer[-400:]
                    self.turn_note = (self.turn_note + " " + (
                        f"[음성 앱 메모: 사용자는 바로 앞 답('{said}')에 이어서 더 듣고 싶어 한다. "
                        + ("이번에는 같은 주제를 더 자세하고 구체적으로 풀어서 말해라. "
                           if follow == "detail" else "아직 말하지 않은 다음 내용을 이어서 말해라. ")
                        + "이미 말한 문장과 항목은 절대 반복하지 말고 처음부터 다시 요약하지 마라. 이미 찾아 둔 결과로 "
                          "충분하면 다시 검색하지 말고 바로 말해라. 이번 답은 6~10문장까지 괜찮다.]")).strip()
                    log.info("follow-up (%s) of the last answer: %s", follow, text)
                if CONFIG.get("last_session_model", "default") != voice_model_key():
                    # the voice model changed (by voice or the settings panel): a Hermes conversation keeps the
                    # model it started with, so continue in a new one that knows the last exchange
                    session_id = self.fresh_session(f"voice model is now {voice_model_key()}")
                request = text
                self.keep_rule_line = False
                raw_note = ""
                if CONFIG["clean_requests"]:
                    request = clean_utterance(text)
                    # '날짜 알려줘 아 아니다 요일 알려줘': Hermes' tidy line tends to merge both; ours keeps the last
                    self.keep_rule_line = request != text and bool(_CORRECTION.search(" " + text))
                    refined = None
                    if CONFIG.get("refine_requests"):
                        t = time.time()
                        self.input_status("✏️ 말한 내용 정리하는 중…")
                        refined = refine.refine(text, timeout=CONFIG["refine_timeout_sec"])
                        self.last_refine = round(time.time() - t, 2)
                        log.info("refine %.1fs: %r -> %r", time.time() - t, text, refined)
                        if refined:
                            request = refined
                    if CONFIG.get("refine_requests"):
                        self.input_status("✅ 정리했어요")
                    if request != text:
                        log.info("cleaned request: %s -> %s", text, request)
                        self.ui_q.put(("edit_line", "나", request))   # the chat shows the tidied sentence itself
                        # the tidy sentence leads; the raw transcript rides along so nothing can be lost by tidying
                        what = ("사용자가 최종적으로 의도한 내용으로 정리한 것이다(말을 바꾼 부분은 마지막 것만 남김)"
                                if refined else "군더더기만 정리한 것이다")
                        # added only when this request really goes to Hermes (below): an app-handled command left it
                        # behind and the NEXT request carried the wrong transcript (05:00 '횟집' got '재미나이 닫아달라고')
                        raw_note = (f"[음성 인식 원문: '{text[:300]}' — 위 문장은 이 원문에서 "
                                    f"{what}. 뜻이 다르게 느껴지면 원문을 기준으로 판단해라.]")
                fixed = apply_term_fix(request, self.last_request)
                if fixed:                                # '연암이 아니라 연합': redo the last request, corrected
                    log.info("term fix of the last request: %r -> %r", self.last_request, fixed)
                    request = fixed
                    self.ui_q.put(("edit_line", "나", request))
                    self.turn_note = (self.turn_note + " " + "[음성 앱 메모: 직전 요청에서 잘못 들은 단어를 사용자가 "
                                      "바로잡아서 고친 요청이다. 직전 요청 대신 이것을 실행해라.]").strip()
                iso = isolate_command(request) if CONFIG.get("quick_pc_commands") else None
                if iso:                                  # the command alone; the rest was the TV / background
                    log.info("kept the command, dropped the rest as background: %r | dropped %r", iso[0], iso[1])
                    request = iso[0]
                    self.ui_q.put(("edit_line", "나", request))
                quick = quick_pc_command(request) if CONFIG.get("quick_pc_commands") else None
                if quick and self.run_quick(quick, request):
                    self.last_request = request          # so '○○이 아니라 △△' can still correct it
                    self.recent.append((request, "앱이 바로 처리함"))
                    continue
                if raw_note:
                    self.turn_note = (self.turn_note + " " + raw_note).strip()
                self.detached = False
                tier = 0                                 # step-up: start higher when the last answer missed
                if model_ladder() and self.last_answer:
                    if follow and getattr(self, "last_tier", 0):
                        tier = self.last_tier            # '계속해' stays with the model that answered
                    elif is_pushback(text):
                        tier = getattr(self, "last_tier", 0) + 1
                        log.info("pushback on the last answer -> one model up: %s", text[:80])
                answer = self.run_tiered(request, self.session_for_request(session_id), tier)
                if self.detached:                        # still running in the background: listen again now
                    self.detached = False
                    self.last_request = request
                    self.recent.append((request, "백그라운드에서 작업 중"))
                    timeout = CONFIG["followup_sec"]
                    continue
                if self.stalled:
                    # Hermes went silent (03:48: 5 min compacting a 45k-token history). Retry once, fresh.
                    self.stalled = False
                    self.interrupt.clear()
                    self.say(CONFIG["stall_retry_notice"])
                    session_id = self.fresh_session("Hermes stalled")
                    answer = self.run_turn(request, session_id)
                    if self.stalled:
                        self.stalled = False
                        self.interrupt.clear()
                        self.say("이번에도 응답이 없어요. 헤르메스나 로컬 모델이 바쁜 것 같으니 잠시 뒤에 다시 말해 주세요.")
                        continue
                if self.degenerate and not self.interrupt.is_set():
                    # The old conversation is broken: start clean, but WITH what was being talked about. Retrying
                    # just '레이가 아니라 R E A' in an empty conversation (01:54) gave an answer to nothing.
                    self.degenerate = False
                    session_id = self.fresh_session("degenerate reply")
                    answer = self.run_turn(request, session_id)
                self.degenerate = False
                if answer:
                    self.last_answer = answer
                if not follow:
                    self.last_request = request
                self.recent.append((request, answer or ""))
                self.session_turns += 1
                save_settings(last_session_turns=self.session_turns)
                tokens = hermes_context_tokens(session_id)
                if tokens and tokens >= CONFIG["rollover_tokens"]:
                    # Hermes compacts at ~45k tokens and that took 329 s on the local model (03:48). Move to a new
                    # conversation now, between turns: the app copies the recent exchanges over, no model call.
                    session_id = self.fresh_session(f"{tokens} tokens - before Hermes has to compact")
                if self.session_turns >= CONFIG["conversation_max_turns"]:
                    # 122 messages / 42k tokens: every interrupted turn made the local model re-read all of it
                    # (78 s of '잠시만요'). Start a new conversation, keeping the last exchange.
                    session_id = self.fresh_session(f"{self.session_turns} turns")
                tries = 0
                while self.promised_only and not self.interrupt.is_set() and tries < 2:
                    # it said it would do it but did nothing (17:22: twice in a row, then the app went quiet)
                    self.promised_only = False
                    tries += 1
                    log.warning("promise without action (%d): %r -> asking to actually do it", tries, answer[:80])
                    answer = self.run_turn(f"방금 '{answer[-160:]}'라고 말해 놓고 도구를 하나도 쓰지 않고 끝냈어. 그 말한 "
                                           f"일을 지금 실제로 도구(웹 검색 등)로 해서 결과를 바로 말해 줘(사용자 말: "
                                           f"'{text[:120]}'). 또 '하겠습니다', '확인 중입니다'라고만 하고 끝내지 마.",
                                           session_id)
                if self.promised_only and not self.interrupt.is_set():
                    log.warning("still only promising after %d nudges", tries)
                    self.say("죄송해요, 말로만 하고 실제로 찾지 못하고 있어요. 상위 모델에게 맡겨서 제대로 해 볼까요?")
                    timeout = CONFIG["question_followup_sec"]
                self.promised_only = False
                self.measure_echo_path()                 # refine TV -> phone delay/level from this answer
                if self.end_after_turn:                  # a game took the GPU: nothing can answer until it ends
                    self.end_after_turn = False
                    break
                if self.auto_escalate and not self.interrupt.is_set():   # preset: hand over without asking
                    self.auto_escalate = False
                    answer = self.run_turn("방금 난 오류를 기본으로 정해 둔 상위 모델에게 맡겨서 해결해줘.", session_id)
                if asks_question(answer) or self.more:   # model choice / approval / '계속?': give time
                    timeout = CONFIG["question_followup_sec"]
        finally:
            self.interrupt.clear()
            self.barge_text, self.barge_note = None, ""
            self.hold.clear()
            self.duck = 1.0
            self.barge_ok = False
            if self.jobs:                                # leaving: nothing keeps running or stays on screen
                self.cancel_jobs("conversation ended")
            self.play(BEEP_END)
            self.set_state(IDLE)
            self.drain_input()
            self.input_status("💤 F8 또는 \"Hey Hermes\"로 불러 주세요")
            save_settings(last_session_id=session_id, last_session_at=time.time())   # resume within N min
            self.measure_echo_path()
            gain_key = "echo_gain_aec" if self.aec is not None else "echo_gain"
            if abs(self.echo_gain - CONFIG.get(gain_key, 0.15)) > 0.02 or \
                    self.echo_delay != CONFIG.get("echo_delay"):
                save_settings(**{gain_key: round(self.echo_gain, 3)},  # keep the measured room echo
                              echo_delay=None if self.echo_delay is None else round(self.echo_delay, 2))
            log.info("session end %s (echo gain %.3f, delay %s, noise floor %.0f, speech threshold %.0f)", session_id,
                     self.echo_gain, self.echo_delay, self.noise_floor, self.speech_threshold())

    def handle_memory(self, cmd: tuple[str, int | None], session_id: str) -> str:
        """'새 대화 시작해' -> fresh session now; '대화 기억 시간 하루로' -> how long a conversation continues."""
        action, minutes = cmd
        if action == "reset":
            new_id = f"voice-{uuid.uuid4().hex[:16]}"
            save_settings(last_session_id=new_id, last_session_at=time.time())
            log.info("new conversation %s (was %s)", new_id, session_id)
            self.say("네, 새 대화로 시작할게요. 방금까지 나눈 이야기는 잊을게요.")
            return new_id
        save_settings(conversation_memory_min=minutes)
        if minutes == 0:
            self.say("알겠어요. 앞으로는 부를 때마다 새 대화로 시작할게요.")
        elif minutes < 0:
            self.say("알겠어요. 새 대화 시작하라고 하실 때까지 계속 이어서 기억할게요.")
        else:
            span = f"{minutes // 1440}일" if minutes % 1440 == 0 else \
                   f"{minutes // 60}시간" if minutes % 60 == 0 else f"{minutes}분"
            self.say(f"알겠어요. 마지막 대화 후 {span} 안에 다시 부르면 이어서 기억할게요.")
        return session_id

    def handle_escalation_default(self, text: str) -> bool:
        """'앞으로 오류 나면 클로드 코드 오퍼스로 처리해' -> preset used on every error without asking."""
        cmd = escalation_default_command(text)
        if cmd is None:
            return False
        action, spec = cmd
        if action == "clear":
            set_escalation_defaults(clear=True)
            self.say("알겠어요. 앞으로 오류가 나면 어디로 맡길지 매번 여쭤볼게요.")
        elif action == "set":
            set_escalation_defaults(spec["backend"], spec["model"], spec["permission"])
            d = escalation_defaults()
            if d:
                self.say(f"앞으로 오류가 나면 묻지 않고 {BACKEND_KO[d['backend']]} {MODEL_KO.get(d['model'], d['model'])}"
                         f"에게 {PERMISSION_KO.get(d.get('permission', 'ask'))} 권한으로 맡길게요.")
            else:
                self.say("기본값을 저장하지 못했어요. 공급자와 모델 이름을 다시 말해 주세요.")
        else:
            d = escalation_defaults()
            self.say(f"지금 기본값은 {BACKEND_KO[d['backend']]} {MODEL_KO.get(d['model'], d['model'])}, "
                     f"{PERMISSION_KO.get(d.get('permission', 'ask'))} 권한이에요." if d
                     else "아직 기본값이 없어서 오류가 나면 매번 여쭤봐요.")
        return True

    def handle_speaker(self, text: str) -> bool:
        cmd = speaker_command(text)
        if cmd is None:
            return False
        if cmd == "status":
            if not self.speaker.enrolled:
                self.say("아직 목소리가 등록돼 있지 않아요. 내 목소리 등록해 줘 라고 말하면 등록할게요.")
            else:
                self.say(f"네, 목소리가 등록돼 있어요. 등록한 문장은 {len(self.speaker.user)}개고, 목소리 구별은 "
                         + ("켜져 있어서 TV나 다른 목소리는 걸러 들어요." if CONFIG["speaker_id_enabled"]
                            else "꺼져 있어서 모든 소리를 들어요. 켜 달라고 하면 다시 걸러 들을게요."))
            return True
        if cmd == "reset":
            self.speaker.reset()
            self.say("등록된 목소리를 지웠어요. 이제 다시 모든 목소리를 들어요.")
        elif cmd in ("off", "on"):
            save_settings(speaker_id_enabled=cmd == "on")
            self.say("목소리 구별을 껐어요. 모든 목소리를 들을게요." if cmd == "off" else
                     ("목소리 구별을 켰어요." if self.speaker.enrolled else
                      "목소리 구별을 켰어요. 먼저 내 목소리 등록해 줘 라고 말해 주세요."))
        else:
            self.enroll_voice()
        return True

    def enroll_voice(self) -> None:
        """Read five short lines after Hermes; their voice prints become the user's profile."""
        old_bg = list(self.speaker.bg)                      # background (TV) samples outlive a re-enrollment
        self.old_user = list(self.speaker.user)             # restored if the new recording turns out noisy
        self.speaker.reset()
        self.speaker.bg = old_bg
        self.enrolling = True
        try:
            self._enroll_lines()
        finally:
            self.enrolling = False

    def _enroll_lines(self) -> None:
        self.say("목소리를 등록할게요. 제가 문장을 하나씩 말하면 똑같이 따라 읽어 주세요. 모두 다섯 문장이에요.")
        got = 0
        for line in ENROLL_LINES:
            if self.interrupt.is_set():
                break
            for _try in range(2):
                self.say(line)
                time.sleep(0.9)                             # let the TV echo of the prompt die out first
                audio = self.listen_once(10, max_sec=ENROLL_MAX_SEC)
                problem = self.enroll_problem(audio, line)
                if problem is None and self.speaker.enroll(audio):
                    got += 1
                    save_utterance(audio, line, "enroll")
                    break
                if audio is not None:
                    save_utterance(audio, line, "enroll-rejected")
                self.say(problem or "잘 안 들렸어요. 한 번 더 읽어 주세요.")
        if got >= 3 and self.enrollment_noisy():
            sp = self.speaker
            sp.user = list(self.old_user)                   # keep the previous (clean) voice profile
            sp.save()
            log.warning("speaker: new enrollment too close to the TV/background voices - kept the previous profile")
            self.say("주변 소리가 섞여서 이번 목소리 등록은 텔레비전 소리와 구별이 잘 안 돼요. 그래서 원래 등록을 그대로 둘게요. "
                     "텔레비전을 끄거나 조용할 때 다시 등록해 주세요." if self.old_user else
                     "주변 소리가 섞여서 등록이 잘 안 됐어요. 텔레비전을 끄거나 조용할 때 다시 해 주세요.")
            if not self.old_user:
                sp.reset()
            return
        if got >= 3:
            sp = self.speaker                               # drop old background samples that sound like the new user
            sp.bg = [e for e in sp.bg if sp._sim(e, sp.user) < CONFIG["speaker_min_sim"]]
            seeded = self.speaker.seed_background(APP_DIR / "logs" / "utterances")
            log.info("speaker: %d background phrases seeded from recent recordings", seeded)
            self.speaker.save()
            save_settings(speaker_id_enabled=True)
            log.info("speaker enrolled with %d phrases", got)
            self.say("등록했어요. 이제 텔레비전 소리나 다른 사람 목소리에는 반응하지 않을게요. "
                     "제 목소리를 못 알아들으면 목소리 구별 꺼 줘 라고 하시면 돼요.")
        else:
            self.speaker.reset()
            self.say("목소리를 충분히 듣지 못해서 등록하지 못했어요. 조용할 때 다시 해 볼까요?")

    def enroll_problem(self, audio: np.ndarray | None, line: str) -> str | None:
        """None when this recording is a clean reading of `line`; otherwise what to tell the user.
        (The 23:44 enrollment kept 17-19 s recordings of 4-s sentences: the TV was in the voice print.)"""
        if audio is None:
            return "잘 안 들렸어요. 한 번 더 읽어 주세요."
        cap = getattr(self, "last_capture", None) or {}
        if cap.get("too_long"):
            log.info("enroll: '%s' ran past %ds - background noise kept it open", line, ENROLL_MAX_SEC)
            return "주변 소리가 계속 섞여 들어와요. 조용하게 한 뒤에 한 번 더 읽어 주세요."
        try:
            heard = transcribe(audio)
        except Exception:
            log.exception("enroll: transcription failed")
            return None                                     # can't check the words: judge by the length cap only
        score = difflib.SequenceMatcher(None, norm(heard), norm(line)).ratio()
        log.info("enroll: '%s' heard as '%s' (match %.2f, %.1fs)", line, heard, score, len(audio) / ENGINE_RATE)
        if score < ENROLL_MIN_MATCH:
            return "문장이 잘 안 들렸어요. 한 번 더 또박또박 읽어 주세요."
        return None

    def enrollment_noisy(self) -> bool:
        """True when recordings already known to be other voices (TV) score as 'the user' against the new
        enrollment — the enrollment caught the TV. (The 23:46 enrollment had TV at 0.74 on average.)"""
        sp = self.speaker
        others = list(sp.bg)
        for f in sorted((APP_DIR / "logs" / "utterances").glob("*other-voice*.wav"), key=lambda p: p.stat().st_mtime)[-40:]:
            try:
                with wave.open(str(f)) as w:
                    e = sp.embed(np.frombuffer(w.readframes(w.getnframes()), np.int16))
            except Exception:
                continue
            if e is not None:
                others.append(e)
        if len(others) < 10:
            return False                                    # nothing to compare against yet
        scores = sorted((sp._sim(e, sp.user) for e in others), reverse=True)
        top = scores[9]                                     # 10th highest: a few mislabelled user phrases can't decide
        log.info("speaker: enrollment check - top background similarity %.2f", top)
        return top >= 0.73                                  # (was accept_sim 0.75 - 0.02; accept_sim is 0.92 now)

    def set_voice_model(self, vm: dict | None) -> None:
        save_settings(voice_model=vm)
        log.info("voice model -> %s", voice_model_key())

    def handle_model(self, text: str) -> bool:
        """'모델 뭐 있어?' -> spoken list; '클로드 하이쿠로 바꿔' / '클라우드로' / '로컬로' -> the model of THIS voice
        conversation (sent with each request; Discord etc. keep theirs). '전체/디스코드도 … 바꿔' -> Hermes'
        own /model --global switch, as before."""
        brain = brain_command(text)
        if brain:
            self.awaiting_model = False
            if brain == "cloud":
                vm = dict(CONFIG["cloud_default"])
                self.set_voice_model(vm)
                self.say(f"이제 음성 대화는 클라우드의 {vm['spoken']} 모델로 대답할게요. 디스코드는 그대로예요.")
            else:
                self.set_voice_model(None)
                self.say("이제 음성 대화는 다시 로컬 모델로 대답할게요.")
            return True
        everywhere = bool(re.search(r"(전체|디스코드|글로벌|모든\s?곳|헤르메스\s?전체|다\s?같이)", text))
        pick = None if everywhere else voice_model_choice(text, awaiting=self.awaiting_model)
        if pick:                                     # a voice model by name: 본사이 / 지휘자 9B / 하이쿠 / 소네트 / 오퍼스
            self.awaiting_model = False
            if voice_model_key() == f"{pick['provider']}/{pick['model']}":
                self.say(f"이미 {pick['spoken']}로 대답하고 있어요.")
                return True
            self.set_voice_model(pick)
            down = pick["provider"] in _LOCAL_PROVIDERS and not local_server_up(pick["provider"])
            self.say(f"이제 음성 대화는 {pick['spoken']}로 대답할게요."
                     + (" 그런데 지금 그 서버가 꺼져 있어서, 켜기 전까지는 클로드 하이쿠가 대신 답해요." if down else ""))
            return True
        cmd = model_command(text, awaiting=self.awaiting_model)
        self.awaiting_model = False
        if cmd is None:
            return False
        action, arg = cmd
        if action in ("list", "report") and not everywhere:
            # the voice models, not every model Hermes knows (00:38 read out Fable 5.1, Gemini, GPT...)
            self.say(f"지금 음성 대화는 {voice_model_spoken()}로 대답하고 있어요.")
            if action == "list":
                self.say("고를 수 있는 건 " + ", ".join(m["spoken"] for _, m in VOICE_CHOICES)
                         + "예요. 바꿀 모델을 말해 주세요.")
                self.awaiting_model = True
            return True
        if action in ("list", "report"):
            data = run_switch_model("list", "--json")
            if not data:
                self.say("모델 목록을 가져오지 못했어요. 헤르메스가 켜져 있는지 확인해 주세요.")
                return True
            self.say(f"지금 음성 대화는 {voice_model_spoken()}로 대답하고 있어요." if CONFIG.get("voice_model")
                     else f"지금은 {spoken_model_name(data['current'])} 모델이에요.")
            if action == "list":
                self.say(describe_models(data) + " 바꿀 모델을 말해 주세요.")
                self.awaiting_model = True
            return True
        data = run_switch_model("set", arg, "--json", "--dry-run")      # resolve + validate, nothing changes yet
        if not data:
            self.say("모델을 바꾸지 못했어요. 헤르메스가 켜져 있는지 확인해 주세요.")
            return True
        if data.get("reason") == "ambiguous":
            self.say("어느 걸로 할까요? " + ", ".join(c["spoken"] for c in data["choices"]) + ".")
            self.awaiting_model = True
            return True
        if data.get("reason") == "not_found":
            self.say("그 모델은 헤르메스에 연결돼 있지 않아요. 모델 뭐 있냐고 물어보시면 목록을 알려 드릴게요.")
            return True
        if not everywhere and data.get("provider") and data.get("model"):
            # this voice conversation only: nothing to load, Discord untouched
            if data.get("unchanged") or (data["provider"] == "strata"):
                self.set_voice_model(None)                         # = Hermes' own (local) model
                self.say(f"이제 음성 대화는 {data.get('spoken') or '로컬 모델'}로 대답할게요.")
            else:
                self.set_voice_model({"provider": data["provider"], "model": data["model"],
                                      "spoken": data.get("spoken") or data["model"]})
                cloud = data["provider"] not in _LOCAL_PROVIDERS
                self.say(f"이제 음성 대화는 {data.get('spoken')} 모델로 대답할게요."
                         + (" 클라우드 모델이라 대화 내용이 그 회사 서버로 가요." if cloud else "")
                         + " 디스코드는 그대로예요.")
            return True
        if data.get("unchanged") or not data.get("ok"):
            self.say(data.get("message") or f"이미 {data.get('spoken')} 모델을 쓰고 있어요.")
            return True
        local = data["provider"] in ("strata", "ollama-local")
        self.say(f"{data['spoken']} 모델로 바꿀게요." + (" 로컬 모델을 불러와야 해서 1~2분쯤 걸려요." if local else ""))
        self.set_state(THINKING, "🔄 모델 바꾸는 중…")
        result = run_switch_model("set", arg, "--json", timeout=400)
        self.say((result or {}).get("message") or "모델을 바꾸지 못했어요. 로그를 확인해 주세요.")
        return True

    def handle_voice(self, text: str) -> bool:
        """Voice selection by name, a self-introduction tour, or 'which voice is this?'."""
        cmd = voice_command(text, awaiting_choice=self.awaiting_voice)
        self.awaiting_voice = False
        if cmd is None:
            return False
        action, arg = cmd
        if action == "report":
            self.say(f"지금은 {voice_name(*current_voice())} 목소리예요.")
        elif action == "set":
            engine, voice_id = VOICES[arg]
            save_settings(tts_engine=engine, **({"supertonic_voice": voice_id} if engine == "supertonic"
                                                else {"tts_voice": voice_id}))
            _speech_cache.clear()                                 # greetings re-render in the new voice
            threading.Thread(target=warm_prompts, daemon=True).start()
            log.info("voice -> %s (%s/%s)", arg, engine, voice_id)
            self.say(f"좋아요. 이제부터 {arg} 목소리로 말할게요.")
        else:                                                     # tour: every voice introduces itself
            names = [n for n in VOICES if arg == "all" or VOICE_GENDER[n] == arg]
            self.say("목소리들이 한 명씩 자기소개를 할게요. 마음에 들면 중간에 이름을 말해도 돼요.")
            self.barge_ok = True                                  # "유나!" mid-tour picks her
            for n in names:
                if self.interrupt.is_set() or self.barge_text is not None or not self.text_q.empty():
                    break
                intro = f"안녕하세요, 저는 {n}{'이에요' if has_batchim(n) else '예요'}."
                self.set_state(SPEAKING)
                self.show(n, intro)
                self.remember_spoken(intro)
                try:
                    self.play(synthesize(intro, VOICES[n]))
                except Exception:
                    log.exception("voice tour: %s failed", n)
                time.sleep(0.25)
            self.barge_ok = False
            self.interrupt.clear()
            self.say("마음에 드는 목소리 이름을 말해 주세요.")   # skipped if the user is already talking
            self.awaiting_voice = True
        return True

    def handle_volume(self, text: str) -> bool:
        """Assistant-voice volume commands are handled here, not by Hermes."""
        cmd = volume_command(text, in_context=time.time() - self.last_volume_at < 60)
        if cmd is None:
            return False
        self.last_volume_at = time.time()
        action, value = cmd
        mixed = len(norm(text)) > 24          # "화면 복구하고 볼륨 60%로…": other requests ride along
        if action == "set":
            new = round(min(VOL_MAX, max(VOL_MIN, value)), 2)
            edge = " 이게 최대예요." if new >= VOL_MAX and value > VOL_MAX else \
                   " 이게 최소예요." if new <= VOL_MIN and value < VOL_MIN else ""
            save_settings(tts_volume=new)
            log.info("tts volume -> %.2f (%s)%s", new, text, " [mixed: forwarded]" if mixed else "")
            if mixed:                         # Hermes still gets the rest, told not to touch the system
                self.turn_note = (f"[음성 앱 메모: 목소리(TTS) 볼륨은 앱이 이미 {round(new * 100)}%로 맞췄다. "
                                  "그 부분은 다시 처리하지 말고, 사용자가 따로 요청한 나머지만 처리하라.]")
                return False
            self.say(f"목소리 볼륨을 {round(new * 100)}퍼센트로 맞췄어요.{edge}")
        else:
            if mixed:
                return False
            self.say(f"지금 목소리 볼륨은 {round(CONFIG['tts_volume'] * 100)}퍼센트예요.")
        return True

    def reload_learning(self) -> None:
        """After the nightly self-improvement (or its rollback): the voice profile it may have changed. Fix rules
        (learned_fixes) and config.json thresholds are picked up on their own when the files change."""
        self.speaker = SpeakerID()
        log.info("voice profile reloaded after self-improve (%d enrolled, %d learned, %d background)",
                 len(self.speaker.user), len(self.speaker.user_auto), len(self.speaker.bg))

    def announce(self, line: str) -> None:
        """A reminder going off: chime + the sentence, whether or not a conversation is running."""
        self.show("Hermes", "⏰ " + line)
        self.remember_spoken(line)
        try:
            self.play(CHIME)
            self.play(cached_speech(line))
        except Exception:
            log.exception("announce failed")

    def say(self, text: str) -> None:
        if self.barge_text is not None or not self.text_q.empty():
            return                                   # the user just interrupted: answer them, don't talk over
        self.set_state(SPEAKING)
        self.show("Hermes", text)
        self.remember_spoken(text)
        prev, self.barge_ok = self.barge_ok, True
        try:
            self.play(cached_speech(text))
        except Exception:
            log.exception("TTS failed")
        finally:
            self.barge_ok = prev

    def remember_spoken(self, text: str) -> None:
        self.last_spoken = (self.last_spoken + " " + text)[-600:]
        now = time.time()
        self.spoken_log = [(t, s) for t, s in getattr(self, "spoken_log", []) if now - t < 90] + [(now, text)]

    def recent_spoken(self) -> str:
        """Everything we said in the last 90 s (fillers included): what an echo can be made of."""
        now = time.time()
        return " ".join(s for t, s in getattr(self, "spoken_log", []) if now - t < 90)

    # ── one turn: stream Hermes' reply and speak it sentence by sentence ──
    def run_tiered(self, request: str, session_id: str, tier: int = 0) -> str:
        """One request through the step-up ladder: the voice model first; on [STEP_UP] or a failure the same
        request goes to the next model (its own conversation '<id>-sonnet' etc., told what happened)."""
        ladder = model_ladder()
        if not ladder:
            return self.run_turn(request, session_id)
        tier = min(tier, len(ladder) - 1)
        base_note, reason = self.turn_note, ""
        window = float(CONFIG.get("guide_pending_minutes", 60)) * 60
        if (any(x.get("guides") for x in ladder) and guide_solved(request)
                and time.time() - getattr(self, "last_pc_trouble_at", 0) < window):   # 최근에 PC 문제를 말했을 때만
            # '됐어' 직후: ask_claude로 받은 가이드가 아직 결과 없이 남아 있으면 앱이 직접 '됐다'로 저장한다
            try:
                p = json.loads(guide_cli("--pending", str(CONFIG.get("guide_pending_minutes", 60))) or "{}")
            except json.JSONDecodeError:
                p = {}
            if p.get("name"):
                out = guide_cli("--result", p["name"], "1", f"사용자: {request.split('[')[0].strip()[:80]}")
                log.info("guide %s marked worked: %s", p["name"], out)
                base_note = (base_note + " " + CONFIG["guide_done_note"].format(name=p["name"])).strip()
        if tier == 0 and ladder[0]["provider"] in _LOCAL_PROVIDERS and CONFIG.get("web_to_cloud", True) \
                and needs_web(request):
            cloud = next((k for k, x in enumerate(ladder) if x["provider"] not in _LOCAL_PROVIDERS), None)
            if cloud is not None:                       # news / search: straight to the first cloud model (Haiku)
                log.info("news/search request - %s instead of %s: %s", ladder[cloud]["model"], ladder[0]["model"],
                         request[:60])
                tier = cloud
        while True:
            m, top = ladder[tier], tier == len(ladder) - 1
            if not top and hv_localmodels.managed(m["provider"]) and not hv_localmodels.healthy(m["provider"]):
                # stopped for being idle (or never started): start it now, tell the user why there's a wait
                self.say(f"{m['spoken']} 모델을 켜고 있어요. 잠깐만요.")
                self.set_state(THINKING, "🔌 로컬 모델 켜는 중…")
                why = hv_localmodels.ensure_up(m["provider"], game=running_game())
                if why:
                    log.warning("local model %s could not start (%s) - %s answers", m["model"], why,
                                ladder[tier + 1]["model"])
                    self.say(f"{why}. {ladder[tier + 1]['spoken']}가 대신 답할게요.")
                    tier += 1
                    continue
            if not top and not local_server_up(m["provider"]):
                # 2026-12-02 00:15-00:20: the 9B server was off and every request waited 120 s for nothing
                log.warning("local model %s not running - skipping to %s: %s", m["model"], ladder[tier + 1]["model"],
                            request[:60])
                if time.time() - getattr(self, "local_down_said_at", 0) > 600:
                    self.local_down_said_at = time.time()
                    self.say(f"{m['spoken']} 서버가 꺼져 있어서 {ladder[tier + 1]['spoken']}가 대신 답할게요.")
                tier += 1
                continue
            self.model_override = m if tier else None          # tier 0 = the voice model itself
            self.can_step_up = not top
            self.step_up_requested = self.turn_failed = False
            note = base_note
            if reason:
                note = (note + " " + f"[음성 앱 메모: 이 요청은 더 가벼운 모델이 {reason}. 지금까지 대화의 마지막 요청은 "
                                     f"'{self.last_request[:150]}', 그 답은 '{self.last_answer[:200]}'였다. 네가 끝까지 "
                                     "처리해라.]").strip()
            # Fixed per-rung rules go in the system message (Hermes layers it on its own prompt at call time and
            # never stores it). In the user turn they were saved into the history on every turn: 4-5 KB per turn
            # that filled the 9B's 32k context and forced a 2-minute compaction (2026-11-21 20:20-20:43).
            fixed = [] if top else [CONFIG["step_up_rule"]]
            if us_market_request(request):
                note = (note + " " + CONFIG["market_hint"].format(cmd=market_cmd())).strip()
                log.info("market hint added for: %s", request[:60])
            recent_pc = time.time() - getattr(self, "last_pc_trouble_at", 0) < window
            if m.get("guides") and recent_pc and guide_failed(request):   # '소리가 아직 안 나와'도 여기(짧은 말만)
                note = (note + " " + CONFIG["guide_retry_note"]).strip()   # 해 본 가이드가 안 통함 → 새 가이드
                log.info("guide retry hint for: %s", request[:60])
            elif m.get("guides") and CONFIG.get("task_guides", True) and (found := task_guides(request)):
                for name, body in found:                   # 미리 써 둔 정답 가이드: 찾을 필요 없이 통째로 붙인다
                    note = (note + "\n" + CONFIG["task_guide_note"].format(name=name, body=body)).strip()
                if pc_trouble(request):
                    self.last_pc_trouble_at = time.time()
                log.info("task guide %s for: %s", ", ".join(n for n, _ in found), request[:60])
            elif m.get("guides") and pc_trouble(request):   # PC 문제: 이 요청에만 '가이드 먼저' + 지금 있는 가이드 목록
                note = (note + " " + CONFIG["guide_hint"].format(guides=guide_list())).strip()
                self.last_pc_trouble_at = time.time()
                log.info("guide hint added for: %s", request[:60])
            if m.get("note_file"):               # a rung's own behaviour note (the local 9B conductor's coach note)
                try:
                    fixed.append(pc.shared_path(m["note_file"]).read_text(encoding="utf-8").strip())
                except OSError as e:
                    log.warning("rung note %s not read: %s", m["note_file"], e)
            if m["provider"] in _LOCAL_PROVIDERS:
                # Bonsai mixed in 'past', 'ubuntu', '_WINDOWS', 'حب', '憋' (2026-12-02 tests): it is read aloud
                fixed.append(CONFIG["local_model_rule"])
            self.turn_note, self.rung_system = note, "\n\n".join(fixed)
            sid = session_id if tier == 0 else f"{session_id}-{m.get('tag') or tier}"
            log.info("model tier %d (%s) for: %s", tier, m["model"], request[:80])
            local = hv_localmodels.managed(m["provider"])
            if local:
                hv_localmodels.mark_use(m["provider"], busy=True)    # never stopped for idleness mid-turn
            try:
                answer = self.run_turn(request, sid)
            finally:
                self.model_override, self.can_step_up, self.rung_system = None, False, ""
                if local:
                    hv_localmodels.mark_use(m["provider"], busy=False)
            stepped = self.step_up_requested or self.turn_failed
            if stepped and not top and not self.interrupt.is_set() and not self.detached:
                reason = "어렵다고 넘겼다" if self.step_up_requested else "처리하다 실패했다"
                tier += 1
                log.warning("step up -> %s (%s): %s", ladder[tier]["model"], reason, request[:80])
                self.say(f"조금 어려운 일이라 {ladder[tier]['spoken']}에게 넘길게요.")
                continue
            self.last_tier = tier
            if tier and answer:                         # the voice model should know what was done above it
                self.turn_note = (f"[음성 앱 메모: 바로 앞 요청 '{request[:150]}'은 {m['spoken']}이(가) 처리했고, 답은 "
                                  f"'{answer[:250]}'였다.]")
            return answer

    def run_turn(self, text: str, session_id: str) -> None:
        self.set_state(THINKING)
        t0 = time.time()
        sentences: queue.Queue = queue.Queue()
        pcm_q: queue.Queue = queue.Queue(maxsize=3)
        first_audio = {"t": None}
        # progress lines: "last" = when something was last spoken/queued; generic fillers fill silences
        stages = {"first_text": None, "first_answer_audio": None, "tools": [], "tts": 0.0}   # -> logs/turns.jsonl
        voice = {"last": t0, "fillers": 0, "answering": False, "tools": set(), "prev": "", "filler_lines": set(),
                 "spoken_n": 0, "tool_calls": 0, "progress": t0, "noticed": False}
        self.stalled = False
        self.turn_ctx = {"request": text, "said": []}      # where we were if the user cuts in
        turn_done = threading.Event()
        # each sentence is checked before it is spoken (answer_guard.py): narration dropped, 해요체, Celsius, and
        # after a web search a sentence with a number no tool result has is dropped
        guard = answer_guard.Guard(HERMES_HOME / "state.db", session_id, text, log) \
            if CONFIG.get("answer_guard", True) else None

        def busy() -> bool:
            return not sentences.empty() or not pcm_q.empty() or self.play_lock.locked()

        self.more = []                       # sentences beyond the spoken limit: '계속' reads them

        def speak_or_hold(s: str) -> None:
            if "STEP_UP" in s:                   # the model hands the job up: not for the user's ears
                self.step_up_requested = True
                return
            if _PLAN_TALK.search(s):             # Hermes thinking out loud: never read to the user
                log.info("not spoken (Hermes' own plan): %s", s[:120])
                return
            if guard is not None:
                s = guard.check(s)
                if not s:
                    return
            if voice["spoken_n"] < spoken_limit() and not self.more:
                voice["spoken_n"] += 1
                if self.turn_ctx is not None:
                    self.turn_ctx.setdefault("queued", []).append(s)   # resume after a cut-in works from this list
                sentences.put(s)
            else:
                self.more.append(s)

        def queue_filler(line: str) -> None:
            voice["filler_lines"].add(line)
            voice.update(last=time.time(), prev=line)
            voice["fillers"] += 1
            log.info("filler: %s", line)
            sentences.put(line)

        def filler_ticker():
            while not turn_done.wait(0.5):
                now = time.time()
                # a running tool (search, escalation wait) may be quiet for minutes: allow it 5x longer
                limit = CONFIG["turn_stall_sec"] * (5 if voice.get("in_tool") else 1)
                if not voice.get("paused") and not self.interrupt.is_set() and now - voice["progress"] > limit:
                    log.warning("Hermes stalled: nothing for %.0fs (turn %.0fs) - giving up on this turn",
                                now - voice["progress"], now - t0)
                    self.stalled = True
                    self.barge_in()                  # drop the stream; the session loop retries fresh
                    return
                if not CONFIG["fillers_enabled"] or self.interrupt.is_set() or busy() or voice.get("paused") \
                        or self.barge_judging or voice["noticed"]:
                    continue
                silence = now - voice["last"]
                due = CONFIG["filler_every_sec"] if (voice["fillers"] or voice["answering"]) \
                    else CONFIG["filler_first_sec"]
                if silence < max(due, CONFIG["filler_min_gap_sec"] if voice["fillers"] else 0):
                    continue
                if voice["fillers"] >= CONFIG["filler_max"]:      # said enough: one notice, then quiet
                    voice["noticed"] = True
                    queue_filler(CONFIG["filler_long_notice"])
                    continue
                if now - t0 > 60 and not any(f in voice["prev"] for f in CONFIG["fillers_long"]):
                    pool = CONFIG["fillers_long"]
                else:
                    pool = CONFIG["fillers_more"] if voice["fillers"] else CONFIG["fillers_first"]
                queue_filler(random.choice([p for p in pool if p != voice["prev"]] or pool))

        def tts_worker():
            while (s := sentences.get()) is not None:
                if self.interrupt.is_set():
                    continue
                self.remember_spoken(s)
                try:
                    tt = time.time()
                    pcm = cached_speech(s)
                    stages["tts"] += time.time() - tt
                    pcm_q.put((s, pcm))
                except Exception:
                    log.exception("TTS failed for: %s", s)
            pcm_q.put(None)

        def player():
            while (item := pcm_q.get()) is not None:
                s, pcm = item
                if self.interrupt.is_set():
                    continue
                if first_audio["t"] is None:
                    first_audio["t"] = time.time() - t0
                if stages["first_answer_audio"] is None and s not in voice["filler_lines"]:
                    stages["first_answer_audio"] = time.time() - t0       # the real answer, not '확인해 볼게요'

                if not self.barge_judging:
                    self.set_state(SPEAKING)
                spoken = s not in voice["filler_lines"]
                if spoken:
                    self.turn_ctx["said"].append(s)
                    self.turn_ctx["started"] = self.turn_ctx.get("started", 0) + 1
                if not self.play(pcm) and spoken and self.turn_ctx:
                    # cut in mid-sentence: it counts as heard only up to where the user stopped listening
                    heard, rest = cut_heard(s, getattr(self, "play_frac", 1.0))
                    if heard:
                        self.turn_ctx["said"][-1] = heard
                        self.turn_ctx["unheard"] = rest
                    else:
                        self.turn_ctx["said"].pop()
                        self.turn_ctx["started"] -= 1
                    log.info("cut in mid-sentence: heard %r | not heard %r", heard[-40:], rest[:40])
                voice["last"] = time.time()
                if sentences.empty() and pcm_q.empty():
                    self.set_state(THINKING)

        workers = [threading.Thread(target=tts_worker, daemon=True),
                   threading.Thread(target=player, daemon=True)]
        for w in workers:
            w.start()
        ticker = threading.Thread(target=filler_ticker, daemon=True)
        ticker.start()
        answer, pending = [], ""
        error_reply = False                  # gateway error text ("❌ …"): explain it instead of reading it
        self.barge_ok = True                 # from here on the user may talk over us (thinking or speaking)
        head = {"buf": "", "done": not CONFIG.get("hermes_tidy_line")}
        tail = {"on": False, "buf": ""}          # the closing '정리: …' line (the rule asks for it LAST)

        def take_tidy(piece: str, final: bool = False) -> str:
            """Peel '정리: …' off the start of the answer: it goes to the chat as the user's line, never spoken.
            Returns the rest of the answer (empty while the first line is still arriving)."""
            if head["done"]:
                return piece
            head["buf"] += piece
            b = head["buf"].lstrip()
            marker = "정리:"
            if not (b.startswith(marker) or marker.startswith(b)):
                head["done"] = True                  # no tidy line this time: it is all answer
                return head["buf"]
            if "\n" not in b and len(b) < 400 and not final:
                return ""                            # first line still coming
            head["done"] = True
            if not b.startswith(marker):              # ended as '정리' / '정' without the colon: that was a (broken)
                return head["buf"]                    # answer - keep it so the degenerate-reply retry still sees it
            line, _, rest = b.partition("\n")
            tidy = line[len(marker):].strip().strip("'\"“”")
            if tidy and not self.keep_rule_line:     # the app's own '아니/말고' fix beats a merged rewrite
                log.info("tidy line from Hermes: %s", tidy)
                self.ui_q.put(("edit_line", "나", tidy))
            return rest.lstrip("\n")

        job = self.start_job(text, session_id)

        def events():
            """The job's stream, plus the moment to hand it to the background (no answer yet after
            background_after_sec, or the user started a new request)."""
            while True:
                try:
                    item = job.q.get(timeout=0.2)
                except queue.Empty:
                    if self.interrupt.is_set() and not job.finished:
                        raise Cancelled
                    # one background job at most: the local model answers one request at a time, and three at once
                    # (04:30: a real '날씨 알려줘' plus two TV lines) all stalled until they were dropped
                    room = not any(j.background and not j.finished for j in self.jobs if j is not job)
                    if room and not job.finished and not voice["answering"] and not voice.get("paused") and \
                            (self.detach_request or time.time() - t0 > CONFIG["background_after_sec"]):
                        raise Detached
                    if self.detach_request and not room:   # no room for another: the new request replaces this
                        self.detach_request = False
                        log.info("new request while working, and a background job is already running: replacing")
                        self.barge_in()
                    continue
                if item is None:
                    if job.cancelled:
                        raise Cancelled
                    if job.error is not None:
                        raise job.error
                    return
                yield item

        try:
            for kind, payload in events():
                voice["progress"] = time.time()
                voice["in_tool"] = kind == "tool"
                if stages["tools"] and stages["tools"][-1]["sec"] is None:     # the last tool ended here
                    stages["tools"][-1]["sec"] = round(time.time() - t0 - stages["tools"][-1]["at"], 1)
                if kind == "tool":
                    stages["tools"].append({"tool": str(payload.get("tool") or payload.get("name") or "?")[:40],
                                            "at": round(time.time() - t0, 1), "sec": None})
                elif kind == "text" and stages["first_text"] is None:
                    stages["first_text"] = time.time() - t0
                if kind == "text":
                    payload = take_tidy(payload)
                    if not payload:
                        continue
                    if tail["on"]:                           # past the closing '정리:' line: chat only
                        tail["buf"] += payload
                        continue
                    k = (pending + payload).find(TIDY_MARK)
                    if k >= 0 and CONFIG.get("hermes_tidy_line"):
                        combined = pending + payload
                        tail.update(on=True, buf=combined[k + len(TIDY_MARK):])
                        answer.append(combined[:k][len(pending):] if k >= len(pending) else "")
                        done, pending = pop_sentences(combined[:k])
                        for s in done:
                            voice["answering"] = True
                            voice["last"] = time.time()
                            speak_or_hold(s)
                        continue
                    answer.append(payload)
                    if len(answer) == 1 and _ERRORISH.match(payload):
                        error_reply = True
                    if error_reply:
                        continue
                    done, pending = pop_sentences(pending + payload)
                    for s in done:
                        voice["answering"] = True
                        voice["last"] = time.time()
                        speak_or_hold(s)
                elif kind == "tool":                                  # "지도에서 찾아볼게요." once per kind
                    voice["tool_calls"] += 1
                    # A model stuck in a loop: Bonsai ran the same terminal command 100+ times (2026-12-02 00:58-01:05)
                    # and Hermes' guard only counts failures. Same call again and again, or far too many: stop the turn
                    # (closing the stream interrupts Hermes) and hand it to the next model.
                    sig = str(payload)[:300]
                    voice["same"] = voice.get("same", 0) + 1 if sig == voice.get("last_sig") else 1
                    voice["last_sig"] = sig
                    if voice["same"] >= CONFIG["tool_loop_same"] or voice["tool_calls"] > CONFIG["tool_loop_max"]:
                        log.warning("tool loop (%d calls, %d the same in a row): stopping this turn: %s",
                                    voice["tool_calls"], voice["same"], sig[:120])
                        self.turn_failed = True                       # -> the next model gets the request
                        resp = self.http_resp
                        if resp is not None:
                            try:
                                resp.close()                          # disconnect = Hermes interrupts the turn
                            except Exception:
                                pass
                        answer, pending = [], ""                      # nothing from the stuck turn is spoken
                        break
                    if guard is not None and re.search(r"web_(search|extract)|browser", str(payload.get("tool", ""))):
                        guard.web_used()
                    if CONFIG.get("hermes_tidy_line"):                # the text after a tool is a new message:
                        head.update(buf="", done=False)               # it may start with '정리:' again
                    line = tool_filler(payload) if CONFIG["fillers_enabled"] else None
                    if line and line not in voice["tools"] and not busy() and not self.interrupt.is_set():
                        voice["tools"].add(line)
                        queue_filler(line)
                elif kind == "approval":
                    voice["paused"] = True                            # no fillers while the user answers
                    self.handle_approval(payload, sentences, pcm_q)
                    voice.update(paused=False, last=time.time(), progress=time.time())
            rest = take_tidy("", final=True)                   # the answer was only a (short) first line
            if rest and not error_reply:
                answer.append(rest)
                pending += rest
            if tail["on"]:
                tidy = (tail["buf"].strip().splitlines() or [""])[0].strip().strip("'\"“”")
                if tidy and not self.keep_rule_line:
                    log.info("tidy line from Hermes: %s", tidy)
                    self.ui_q.put(("edit_line", "나", tidy))
            pending = re.sub(r"\n\s*정리?\s*$", "", pending)    # a cut-off start of the closing line: never spoken
        except Detached:
            # keep the request running and go back to listening; the panel shows it, the answer comes later
            new_request = self.detach_request
            self.detach_request = False
            job.background = True
            if self.http_resp is job.resp:
                self.http_resp = None                       # a barge-in must not cut the background job
            self.detached = True
            log.info("turn moved to the background after %.0fs (%s): %s", time.time() - t0,
                     "new request" if new_request else "no answer yet", text[:80])
            while True:                                     # drop queued fillers; say the notice instead
                try:
                    sentences.get_nowait()
                except queue.Empty:
                    break
            if not new_request:
                sentences.put(CONFIG["background_notice"])
            if job.finished and not job.cancelled:          # it ended in that very moment: announce it
                if job not in self.jobs:
                    self.jobs.append(job)
                self.job_q.put(JobEvent("done", job))
            answer, pending = [], ""
        except Cancelled:
            job.cancelled = True
            log.info("turn interrupted by user")
        except Exception as exc:
            if self.interrupt.is_set():                # the user cut in: not a failure, nothing to explain
                log.info("turn interrupted by user (%s)", type(exc).__name__)
                answer, pending = [], ""
                return ""
            log.exception("Hermes request failed")
            game = running_game()
            if game:                                  # not a fault: the game watcher freed the GPU for a game
                sentences.put(game_pause_message(game))
                self.end_after_turn = True
                answer, pending = [], ""
            elif getattr(self, "can_step_up", False):  # a stronger model is next: let it try before explaining
                self.turn_failed = True
                answer, pending = [], ""
            else:
                offer = self.offer_escalation(text, exc)
                sentences.put(explain_error(exc))
                sentences.put(offer)
                answer, pending = [offer], ""
        finally:
            turn_done.set()                                         # no fillers after the reply is complete
            if error_reply and not self.interrupt.is_set():
                raw = "".join(answer)
                game = running_game()
                if game:
                    sentences.put(game_pause_message(game))
                    self.end_after_turn = True
                    answer, pending = [], ""
                elif getattr(self, "can_step_up", False):
                    log.warning("error reply, handing up: %s", raw[:200])
                    self.turn_failed = True
                    answer, pending = [], ""
                else:
                    offer = self.offer_escalation(text, raw)
                    sentences.put(explain_error(raw))
                    sentences.put(offer)
                    answer, pending = [offer], ""
            # no tidy-line bits; a lone '정' (no newline before it) stays, so the degenerate-reply retry sees it
            answer = [re.sub(r"\n\s*정리?\s*$", "", cut_tool_markup("".join(answer)).split(TIDY_MARK)[0])]
            if "STEP_UP" in answer[0]:                   # handed up (possibly without a sentence end): say nothing
                log.info("model handed the job up: %r", answer[0][:80])
                self.step_up_requested = True
                answer, pending = [""], ""
            reply = norm("".join(answer))
            # also '700' / '죄송합니다. 700' (17:51): an apology or 'yes' around a fragment is still a fragment
            core = norm(re.sub(r"(죄송합니다|죄송해요|네|알겠습니다|알겠어요)[.,!]?", "", "".join(answer)))
            if not self.interrupt.is_set() and not error_reply and 0 < len(reply) and \
                    (len(reply) <= 2 or len(core) <= 4):
                # '메', '네' and stop: the model is copying cut-off one-word replies left in this conversation's
                # history (from interruptions). Don't say it; the session loop retries in a fresh conversation.
                log.warning("degenerate reply %r to %r", "".join(answer), text[:60])
                self.degenerate = True
                pending = ""
            if not self.interrupt.is_set():
                for s in pop_sentences(pending, final=True)[0]:
                    speak_or_hold(s)
                if self.more:
                    sentences.put(CONFIG["more_prompt"])
            sentences.put(None)
            for w in workers:
                w.join()
            self.barge_ok = False
            full = "".join(answer).strip()
            # cut off mid-answer: keep the rest, so '티비 소리야' can bring it back (19:33 news cut by TV, then left)
            # kept across the short reply to the misheard line itself ('메모장을 열까요?'), which may also be cut off
            old = getattr(self, "resume", None)
            fresh = bool(old) and time.time() - old["t"] < 90
            resumable, self.resume_ok = getattr(self, "resume_ok", False), False
            if resumable and self.interrupt.is_set() and full and self.turn_ctx:
                n_said = len(self.turn_ctx["said"])
                queued = self.turn_ctx.get("queued")
                if queued:                                  # what was really queued (after the guard), from the cut
                    rest = self.turn_ctx.get("unheard")
                    unsaid = ([rest] if rest else []) + queued[self.turn_ctx.get("started", n_said):]
                else:
                    unsaid = [s for s in re.split(r"(?<=[.?!])\s+", drop_plan_talk(speakable(full))) if s.strip()][n_said:]
                if n_said and unsaid and (not fresh or n_said >= 2):
                    self.resume = {"t": time.time(), "unsaid": unsaid}
            self.turn_ctx = None
            # '크롬을 켜드릴게요.' and the turn ends without any tool: an announcement, not an action
            self.promised_only = bool(not self.interrupt.is_set() and not error_reply and voice["tool_calls"] == 0
                                      and ((is_promise(full) and is_action_request(text)) or ends_with_promise(full)))
            if full and not self.degenerate:              # a broken '정' is retried, not shown
                shown = drop_plan_talk(speakable(full))
                if shown:
                    self.show("Hermes", shown)
            log.info("turn: first audio %.1fs, total %.1fs, %d chars | %s",
                     first_audio["t"] or -1, time.time() - t0, len(full), speakable(full)[:200])
            self.record_turn(text, session_id, t0, stages, first_audio["t"], full)
        return full

    def record_turn(self, text: str, session_id: str, t0: float, stages: dict, first_audio, full: str) -> None:
        """One line per turn in logs/turns.jsonl: where the time went (2026-11-22). The old log only had 'first
        audio', which is the filler line ('확인해 볼게요', always ~4 s), not the answer."""
        try:
            for t in stages["tools"]:
                if t["sec"] is None:
                    t["sec"] = round(time.time() - t0 - t["at"], 1)
            vm = getattr(self, "model_override", None) or CONFIG.get("voice_model") or {}
            row = {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)), "session": session_id[-12:],
                   "model": vm.get("tag") or vm.get("model") or "hermes", "request": text.split("[")[0].strip()[:120],
                   "asr": (getattr(self, "last_asr", None) or (None,))[0], "refine": getattr(self, "last_refine", None),
                   "first_text": round(stages["first_text"], 1) if stages["first_text"] is not None else None,
                   "first_answer_audio": round(stages["first_answer_audio"], 1)
                   if stages["first_answer_audio"] is not None else None,
                   "first_audio": round(first_audio, 1) if first_audio is not None else None,
                   "total": round(time.time() - t0, 1), "tools": stages["tools"],
                   "tool_sec": round(sum(t["sec"] or 0 for t in stages["tools"]), 1), "tts": round(stages["tts"], 1),
                   "chars": len(full), "interrupted": self.interrupt.is_set(), "background": bool(self.detached)}
            self.last_asr, self.last_refine = None, None
            with (APP_DIR / "logs" / ("turns.jsonl" if _LIVE else "turns-test.jsonl")).open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            log.exception("turn record failed")

    def offer_escalation(self, request: str, error: object) -> str:
        """After explaining an error: with a preset (tray › 에러 해결 기본값) announce the hand-over and queue it
        automatically; otherwise ask which backend/model. Either way Hermes runs escalate-to-coder with
        the error attached to the next message."""
        raw = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
        context = f"[음성 앱 메모: 직전 요청 '{request[:200]}' 처리 중 오류가 났다 — {raw[:400]}. "
        preset = escalation_defaults()
        if preset:
            b, m, p = preset["backend"], preset["model"], preset.get("permission", "ask")
            self.turn_note = (context + f"사용자가 미리 정한 기본값으로 지금 바로 escalate-to-coder 스킬을 써서 넘겨라: "
                              f"--backend {b} --model {m} --permission {p}. 백엔드·모델·권한은 묻지 마라.]")
            self.auto_escalate = True
            return f"오류가 나서 {BACKEND_KO.get(b, b)} {MODEL_KO.get(m, m)}에게 수정을 요청할게요."
        self.turn_note = (context + "사용자가 상위 모델에 맡기라고 하면 escalate-to-coder 스킬로 넘겨라: 사용자 답에서 "
                          "백엔드·모델·권한을 읽고 빠진 것만 짧게 물어봐라. 맡기지 말라고 하면 넘기지 마라.]")
        return CONFIG["escalation_offer"]

    def run_quick(self, quick: tuple[str, str], request: str) -> bool:
        """Open/close an app directly (no Hermes round trip). False = not handled here: send it to Hermes
        (e.g. the app was not found and Hermes should pick the similar-sounding one)."""
        mode, name = quick
        if mode == "playpause":                          # the browser's video: the media key, no helper needed
            press_media_play_pause()
            log.info("quick play/pause (media key)")
            self.say("재생 버튼을 눌렀어요.")
            return True
        if mode in ("latest", "shorts", "channel") and (_DEICTIC.match(name) or _NOT_A_NAME.search(name)):
            # '여기서 최신 동영상 틀어줘' / '치카월드 동영상이 없어 최근 동영상 틀어보라고' (19:06-19:07): the channel
            # just opened, not a channel called '여기서' (and not 로맨툰's video for '…동영상이 없어')
            if not self.last_channel:
                return False
            log.info("quick %s: '%s' means the last channel '%s'", mode, name, self.last_channel)
            name = self.last_channel
        self.set_state(THINKING)
        t = time.time()
        try:
            ok, out = run_pc_helper(mode, name)
        except Exception:
            log.exception("quick %s %s failed", mode, name)
            return False
        log.info("quick %s '%s' (%.1fs, ok=%s): %s", mode, name, time.time() - t, ok, out[:200])
        if not ok:
            self.turn_note = (self.turn_note + " " + f"[음성 앱 메모: 앱이 먼저 pc_helper -Mode {mode} -Name \"{name}\"을 "
                              f"실행했는데 이렇게 나왔다: {out[:300]}]").strip()
            return False
        if mode in ("latest", "shorts", "channel"):
            self.last_channel = name
        if mode == "games":
            reply = speak_game_list(out)
        else:
            reply = speakable(out.splitlines()[-1] if out else "") or ("열었어요." if mode == "open" else "닫았어요.")
        self.say(reply)
        self.show("Hermes", reply)
        # Hermes' conversation should know it happened (it never saw this turn)
        self.turn_note = (self.turn_note + " " + f"[음성 앱 메모: 직전에 사용자가 '{request[:80]}'라고 해서 앱이 직접 "
                          f"처리했다: {out[:200]}]").strip()
        return True

    def stream_reply(self, text: str, session_id: str, job: Job | None = None):
        note, self.turn_note = self.turn_note, ""
        days = "월화수목금토일"
        now = time.localtime()
        clock = time.strftime(f"%Y-%m-%d ({days[now.tm_wday]}) %H:%M", now)
        content = f"{text}\n\n{note}" if note else text
        # Everything fixed lives in the system message: Hermes adds it to its own prompt on each call without
        # storing it, so the history only grows by what was actually said and the cached prefix stays the same
        system = "\n\n".join(x for x in (CONFIG["system_prompt"], CONFIG["spoken_style"],
                                           CONFIG["tidy_line_rule"] if CONFIG.get("hermes_tidy_line") else "",
                                           getattr(self, "rung_system", "")) if x)
        body = {"model": "hermes-agent", "stream": True,
                "messages": [{"role": "system", "content": system},
                             # the clock goes at the END of the user turn: the cached prompt prefix stays intact
                             {"role": "user", "content": f"{content}\n\n[현재 시각: {clock}]"}],
                "model_options": {"reasoning": {"enabled": False}}}
        vm = getattr(self, "model_override", None) or CONFIG.get("voice_model")   # step-up picks a higher one
        if vm and vm.get("provider") and vm.get("model"):     # this conversation only: Hermes honours an
            body.update(provider=vm["provider"], model=vm["model"])   # explicit provider+model per request
        req = urllib.request.Request(CONFIG["api_url"], data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
            "X-Hermes-Session-Id": session_id})
        resp = urllib.request.urlopen(req, timeout=600)
        if job is not None:
            job.resp = resp
        if job is None or not job.background:
            self.http_resp = resp                        # barge-in closes the FOREGROUND request only

        def cancelled() -> bool:
            if job is not None and job.cancelled:
                return True
            return (job is None or not job.background) and self.interrupt.is_set()

        event = None
        try:
            for raw in resp:
                if cancelled():
                    raise Cancelled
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
                    return
                payload = json.loads(data)
                if event == "approval.request":
                    yield "approval", payload
                elif event == "hermes.tool.progress" and payload.get("status") == "running":
                    yield "tool", payload
                elif event is None and payload.get("choices"):
                    piece = payload["choices"][0].get("delta", {}).get("content")
                    if piece:
                        yield "text", piece
        except Exception as exc:
            # closing the response from another thread (barge-in) surfaces as OSError, ValueError or even
            # AttributeError ('NoneType' has no 'peek') inside http.client: all of them mean "we cancelled"
            if cancelled():
                raise Cancelled from exc
            raise
        finally:
            if self.http_resp is resp:
                self.http_resp = None
            try:
                resp.close()
            except Exception:
                pass

    # ── jobs: a Hermes request streamed by its own thread (foreground or background) ──
    def start_job(self, text: str, session_id: str) -> Job:
        job = Job(text, session_id)
        self.jobs.append(job)
        threading.Thread(target=self.job_reader, args=(job,), daemon=True, name=f"job-{job.id}").start()
        return job

    def job_reader(self, job: Job) -> None:
        """Reads the stream into job.q (foreground) or straight into job.text (background)."""
        try:
            for kind, payload in self.stream_reply(job.request, job.session_id, job):
                if kind == "text":
                    job.text += payload
                    job.touch("✍️ 답 쓰는 중")
                elif kind == "tool":
                    job.tool_calls += 1
                    job.touch(job.tool_status(payload))
                elif kind == "approval":
                    job.touch("⏸ 승인 대기 — 대답해 주세요")
                    if job.background:                   # nobody is consuming job.q: ask in the session loop
                        self.job_q.put(JobEvent("approval", job, payload))
                        continue
                if not job.background:
                    job.q.put((kind, payload))
        except Cancelled:
            job.cancelled = True
        except Exception as exc:
            if not job.cancelled:
                job.error = exc
                log.exception("Hermes request failed (job %s)", job.id)
        finally:
            job.finished = True
            job.touch("✅ 답 준비됨" if job.text and not job.error and not job.cancelled else None)
            job.q.put(None)                              # end of stream for the foreground consumer
            if job.background and not job.cancelled:
                self.job_q.put(JobEvent("done", job))
                if self.state == IDLE:                   # the conversation already ended: call back to tell
                    log.info("background job %s finished while idle: starting a conversation to report", job.id)
                    self.start_session()
            elif job.cancelled or not job.background:
                self.drop_job(job)

    def handle_strata(self, action: str) -> None:
        log.info("strata by voice: %s", action)
        if action == "status":
            out = strata_control("status", timeout=30)
            on, manual = "running=yes" in out, "mode=manual" in out
            self.say(("스트라타는 지금 켜져 있어요." if on else "스트라타는 지금 꺼져 있어요.")
                     + (" 직접 켜고 끄는 모드예요." if manual else " 게임에 따라 자동으로 켜고 끄는 모드예요."))
            return
        if action == "auto":
            strata_control("auto", timeout=30)
            self.say("이제 스트라타는 다시 자동으로 켜고 꺼요. 게임을 하면 꺼지고, 게임이 끝나면 켜져요.")
            return
        if action == "on":
            if strata_running():
                self.say("스트라타는 이미 켜져 있어요.")
                return
            self.say("스트라타를 켤게요. 모델을 올리는 데 1분쯤 걸려요.")
            threading.Thread(target=strata_control, args=("on",), daemon=True).start()
            return
        if not strata_running():
            strata_control("manual", timeout=30)
            self.say("스트라타는 이미 꺼져 있어요. 직접 켜기 전까지 꺼진 채로 둘게요.")
            return
        out = strata_control("off")
        self.say("스트라타를 껐어요. 직접 켜기 전까지 자동으로 켜지지 않아요." if "stopped" in out
                 else "스트라타를 끄지 못했어요. 로그를 확인해 볼게요.")

    def handle_job_event(self, ev: JobEvent) -> None:
        """A background request needs an approval, or finished: say so naturally and give the answer."""
        job = ev.job
        if ev.kind == "gave_up":
            self.say(f"아까 '{short_request(job.label)}' 작업은 너무 오래 진행이 없어서 그만뒀어요. 필요하면 다시 말해 주세요.")
            return
        if ev.kind == "approval":
            self.say(f"아까 '{short_request(job.label)}' 작업에서 확인이 필요해요.")
            self.turn_ctx = {"request": job.request, "said": [s for s in re.split(r"(?<=[.?!])\s+", job.text) if s]}
            self.handle_approval(ev.payload, queue.Queue(), queue.Queue())
            self.turn_ctx = None
            return
        self.drop_job(job)
        if job.announced:
            return
        job.announced = True
        raw = job.text.split(TIDY_MARK)[0]
        raw = re.sub(r"\n\s*정리?\s*$", "", cut_tool_markup(raw))
        # a first-line tidy (older habit) is not part of the answer either
        raw = re.sub(rf"^\s*{TIDY_MARK}[^\n]*\n", "", raw)
        answer = drop_plan_talk(raw.strip())
        what = short_request(job.label)
        if job.error is not None:
            log.warning("background job %s failed: %s", job.id, job.error)
            self.say(f"아까 '{what}' 작업은 오류로 끝났어요. {explain_error(job.error)}")
            return
        if _ERRORISH.match(answer or ""):
            # Hermes answered with its own error text ('custom didn't respond in time...', 00:19:58): explain it
            log.warning("background job %s ended in an error reply: %s", job.id, answer[:200])
            self.say(f"아까 '{what}' 작업은 답을 받지 못했어요. {explain_error(answer)}")
            return
        core = norm(re.sub(r"(죄송합니다|죄송해요|네|알겠습니다|알겠어요)[.,!]?", "", answer))
        if len(core) <= 4:
            log.warning("background job %s: no real answer (%r)", job.id, answer[:60])
            self.say(f"아까 '{what}' 작업은 제대로 된 답을 받지 못했어요. 다시 물어봐 주시면 새로 해 볼게요.")
            return
        if job.tool_calls == 0 and ends_with_promise(answer) and not job.nudged:
            # it only announced the work: run it once more in the background, quietly
            log.warning("background job %s only promised: re-asking", job.id)
            again = self.start_job(f"방금 '{answer[-160:]}'라고만 하고 도구를 하나도 쓰지 않았어. 원래 요청 "
                                   f"'{job.request[:150]}'을 지금 실제로 도구로 해서 결과를 말해 줘.", job.session_id)
            again.background, again.nudged, again.label = True, True, job.label
            return
        log.info("background job %s done after %.0fs: %s", job.id, time.time() - job.t0, answer[:120])
        self.say(f"아까 물어보신 '{what}'에 대한 답이 나왔어요.")
        self.show("Hermes", answer)
        self.recent.append((job.label, answer[:200]))
        spoken = 0
        for s in pop_sentences(answer, final=True)[0]:
            if _PLAN_TALK.search(s):
                continue
            if spoken >= spoken_limit():
                self.more.append(s)
                continue
            self.say(s)
            spoken += 1
            if self.interrupt.is_set() or not self.text_q.empty():
                break                                    # the user started talking: let them
        if self.more:
            self.say(CONFIG["more_prompt"])

    def cancel_jobs(self, why: str) -> None:
        """Stop every background request and clear the top panel (an explicit end, '안 불렀어', '작업 취소해')."""
        for j in list(self.jobs):
            if not j.finished:
                j.cancelled = True
                try:
                    if j.resp is not None:
                        j.resp.close()
                except Exception:
                    pass
            self.drop_job(j)
        while not self.job_q.empty():
            try:
                self.job_q.get_nowait()
            except queue.Empty:
                break
        log.info("jobs cancelled (%s)", why)

    def reap_jobs(self) -> None:
        """Give up on a background request that has shown no sign of life for background_idle_sec, or has run
        background_give_up_sec in all (20:21: a TV line became a job that never ended and kept the panel up)."""
        now = time.time()
        for j in self.running_background():
            idle, age = now - j.last, now - j.t0
            if idle > CONFIG["background_idle_sec"] or age > CONFIG["background_give_up_sec"]:
                log.warning("background job %s dropped (idle %.0fs, age %.0fs): %s", j.id, idle, age, j.label[:60])
                j.cancelled = True
                try:
                    if j.resp is not None:
                        j.resp.close()
                except Exception:
                    pass
                self.drop_job(j)
                self.job_q.put(JobEvent("gave_up", j))

    def drop_job(self, job: Job) -> None:
        try:
            self.jobs.remove(job)
        except ValueError:
            pass
        if not any(j.background and not j.finished for j in self.jobs):
            self.side_session = None                     # the main conversation is free again

    def running_background(self) -> list[Job]:
        return [j for j in self.jobs if j.background and not j.finished]

    def session_for_request(self, session_id: str) -> str:
        """The main conversation is busy with a background job: talk in a side conversation meanwhile
        (two requests in one Hermes conversation at once would tangle it)."""
        if not any(j.session_id == session_id and not j.finished for j in self.jobs):
            return session_id
        if not self.side_session:
            self.side_session = f"voice-side-{uuid.uuid4().hex[:12]}"
            busy = "; ".join(f"'{j.request[:80]}'" for j in self.running_background())
            recent = " / ".join(f"사용자: '{q[:100]}' → 너: '{a[:120]}'" for q, a in self.recent)
            self.turn_note = (self.turn_note + " " + (
                f"[음성 앱 메모: 지금 다른 작업({busy})을 백그라운드에서 하는 중이라 이 대화는 따로 받는다. "
                + (f"최근 대화: {recent}. " if recent else "") + "그 작업 결과는 앱이 따로 알려 준다.]")).strip()
            log.info("side conversation %s while the main one is busy", self.side_session)
        return self.side_session

    def handle_approval(self, event: dict, sentences: queue.Queue, pcm_q: queue.Queue) -> None:
        """Hermes paused on a dangerous command: say WHY it wants it (in Korean), then take yes/no/why.
        18:01-18:04: it read 'script execution via -e/-c flag' and asked; the user's '어 실행해, 그래 실행' was
        inside a 30-s TV stretch and dropped, so every request was denied by timeout."""
        run_id = event.get("run_id") or event.get("id")
        desc = str(event.get("description") or "")
        command = str(event.get("command") or "")
        log.info("approval requested: %s | %s", desc, command[:200])
        while not (sentences.empty() and pcm_q.empty()):    # let pending speech finish
            time.sleep(0.1)
        time.sleep(0.3)
        said = (self.turn_ctx or {}).get("said") or []
        reason = next((s for s in reversed(said) if not _PLAN_TALK.search(s) and len(s) > 8), "")
        kind = approval_kind_ko(desc, command)
        if command:
            self.show("Hermes", f"[승인 요청] {command[:300]}")
        explain = (f"{reason} " if reason else "") + f"그러려고 {kind} 해요. 컴퓨터에서 직접 실행되는 명령이라 승인이 " \
                                                    f"필요해요. 명령 내용은 화면에 띄워 뒀어요. 실행할까요?"
        prev, self.barge_ok = self.barge_ok, False       # the reply to our question is an answer, not a barge-in
        self.awaiting_approval = True
        choice = "deny"
        try:
            for attempt in range(2):
                self.say(explain if attempt == 0 else f"{kind} 하려는 거예요. {reason} 실행할까요? 응 또는 아니로 "
                                                       f"대답해 주세요.")
                answer = self.hear(CONFIG["approval_wait_sec"]) or ""
                intent = approval_intent(answer)
                log.info("approval answer %r -> %s", answer, intent)
                if intent == "why" and attempt == 0:
                    continue                             # explain once more, then ask again
                choice = "once" if intent == "yes" else "deny"
                break
        finally:
            self.barge_ok = prev
            self.awaiting_approval = False
        if choice == "deny":
            self.say("승인하지 않으셔서 실행하지 않을게요.")
        body = {"choice": choice}
        if event.get("request_id"):
            body["request_id"] = event["request_id"]
        req = urllib.request.Request(f"http://127.0.0.1:8642/v1/runs/{run_id}/approval",
                                     data=json.dumps(body).encode(), headers={
                                         "Authorization": f"Bearer {self.key}",
                                         "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=15).read()
            log.info("approval %s -> %s", run_id, choice)
        except Exception:
            log.exception("approval post failed")
        self.set_state(THINKING)


def single_instance() -> bool:
    """Own the app mutex. A restart (HERMES_VOICE_RESTART=1) waits up to 15 s for the old instance to exit."""
    return pc.single_instance(os.environ.pop("HERMES_VOICE_RESTART", "") == "1")


def run_headless(app: "HermesVoice") -> None:
    """No desktop (SSH, server, container): conversation lines and states go to the terminal; Enter = F8."""
    def stdin_loop() -> None:
        if not sys.stdin or not sys.stdin.isatty():
            return
        print("[Hermes Voice] Enter = 말하기 시작 / 끊기 (F8), Ctrl+C = 종료", flush=True)
        for _line in sys.stdin:
            app.on_hotkey()
    threading.Thread(target=stdin_loop, daemon=True, name="stdin-hotkey").start()
    last_state = None
    try:
        while True:
            try:
                kind, a, b = app.ui_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if kind == "state" and (a, b) != last_state:
                last_state = (a, b)
                print(f"[{STATE_LABEL.get(a, a)}] {b or ''}".rstrip(), flush=True)
            elif kind in ("line", "edit_line"):
                print(f"{a}{' (정리)' if kind == 'edit_line' else ''}: {b}", flush=True)
            elif kind == "input":
                print(f"  · {a}", flush=True)
    except KeyboardInterrupt:
        pass


def start_hotkey(app: "HermesVoice"):
    """Global F8 (pynput). On Linux it needs X11; under Wayland bind `hermes_voice.py --toggle` to a key instead."""
    if pc.hotkey_needs_compositor():
        # Wayland (Omarchy/Hyprland): pynput would only see keys while our own window has focus. The compositor
        # runs `hermes_voice.py --toggle` instead (install_omarchy.sh adds the F8 binding).
        log.info("Wayland: hotkey comes from the compositor binding (`hermes_voice.py --toggle`)")
        return None
    if keyboard is None:
        log.warning("global hotkey unavailable (pynput needs X11); use `hermes_voice.py --toggle`")
        return None
    # GlobalHotKeys never fires for a lone function key, so match the key in a plain listener.
    target = getattr(keyboard.Key, CONFIG["hotkey"].lower())
    held = [False]

    def on_press(key):
        if key == target and not held[0]:          # first press only; auto-repeat ignored
            held[0] = True
            app.on_hotkey()

    def on_release(key):
        if key == target:
            held[0] = False

    try:
        hotkey = keyboard.Listener(on_press=on_press, on_release=on_release)
        hotkey.start()
        return hotkey
    except Exception:
        log.exception("global hotkey failed; use `hermes_voice.py --toggle`")
        return None


def main() -> None:
    args = sys.argv[1:]
    if "--toggle" in args or "--stop" in args:      # Linux: talk to the running instance (desktop shortcut)
        word = "toggle" if "--toggle" in args else "quit"
        if not pc.send_command(word):
            print("Hermes Voice is not running.", file=sys.stderr)
            sys.exit(1)
        return
    headless = "--headless" in args or not pc.has_display() or pystray is None
    if not single_instance():
        print("Hermes Voice is already running (use --toggle to start/stop talking).", file=sys.stderr)
        return
    # pythonw has no console: a native crash (onnx / WebRTC) would vanish without a trace (01:03 the app just
    # disappeared). faulthandler writes the stack of every thread to logs/crash.log instead.
    import faulthandler
    global _crash_log
    _crash_log = open(APP_DIR / "logs" / "crash.log", "a", encoding="utf-8")
    _crash_log.write(f"--- started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    _crash_log.flush()
    faulthandler.enable(_crash_log, all_threads=True)
    threading.excepthook = lambda a: log.error("thread %s crashed", a.thread.name if a.thread else "?",
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    app = HermesVoice()
    pc.serve_commands({"toggle": app.on_hotkey, "quit": lambda: os._exit(0)})
    if not pc.IS_WIN:
        threading.Thread(target=pc.warm_asr, args=(CONFIG,), daemon=True).start()
    if headless:
        log.info("no desktop session: running headless")
        hotkey = start_hotkey(app) if pc.has_display() else None
        threading.Thread(target=app.audio_loop, daemon=True).start()
        threading.Thread(target=warm_prompts, daemon=True).start()
        app.set_state(IDLE)
        log.info("Hermes Voice started (headless)")
        run_headless(app)
        if hotkey:
            hotkey.stop()
        os._exit(0)
    bubble = Bubble(app)

    def quit_app(icon, _item):
        log.info("quit from the tray menu")
        icon.stop()
        bubble.root.after(0, bubble.root.destroy)

    def toggle_bubble(_icon, _item):
        bubble.enabled = not bubble.enabled
        if not bubble.enabled:
            bubble.root.after(0, lambda: bubble.show(False))

    corners = [("오른쪽 가운데", "right-center"), ("오른쪽 아래", "bottom-right"), ("왼쪽 아래", "bottom-left"), ("오른쪽 위", "top-right"),
               ("왼쪽 위", "top-left"), ("왼쪽 가운데", "left-center")]
    position_menu = pystray.Menu(
        *[pystray.MenuItem(label, (lambda c: lambda _i, _it: bubble.set_corner(c))(c),
                           checked=(lambda c: lambda _i: CONFIG.get("bubble_corner") == c)(c), radio=True)
          for label, c in corners],
        pystray.MenuItem("직접 옮긴 위치 (말풍선을 끌어서 옮기세요)", None,
                         checked=lambda _i: CONFIG.get("bubble_corner") == "custom", enabled=False))

    icon = pystray.Icon("hermes-voice", tray_image(STATE_COLOR[IDLE]), "Hermes Voice",
                        menu=pystray.Menu(
                            pystray.MenuItem("말하기 시작 / 끊기 (F8)", lambda i, _: app.on_hotkey(),
                                             default=True),
                            pystray.MenuItem("말풍선 표시", toggle_bubble,
                                             checked=lambda _i: bubble.enabled),
                            pystray.MenuItem("말풍선 위치", position_menu),
                            pystray.MenuItem(lambda _i: f"목소리 볼륨: {round(CONFIG['tts_volume'] * 100)}%",
                                             None, enabled=False),
                            pystray.MenuItem("목소리 크게 (+10%)", lambda i, _: save_settings(
                                tts_volume=round(min(VOL_MAX, CONFIG["tts_volume"] + 0.1), 2))),
                            pystray.MenuItem("목소리 작게 (−10%)", lambda i, _: save_settings(
                                tts_volume=round(max(VOL_MIN, CONFIG["tts_volume"] - 0.1), 2))),
                            pystray.MenuItem("설정…", lambda i, _: subprocess.Popen(
                                [str(pc.venv_python(gui=True)),
                                 str(APP_DIR / "settings_panel.py")], cwd=str(APP_DIR))),
                            pystray.MenuItem("에러 해결 기본값", escalation_menu()),
                            pystray.MenuItem("로컬 모델 Strata", pystray.Menu(
                                pystray.MenuItem("켜기", lambda i, _: threading.Thread(
                                    target=strata_control, args=("on",), daemon=True).start()),
                                pystray.MenuItem("끄기", lambda i, _: threading.Thread(
                                    target=strata_control, args=("off",), daemon=True).start()),
                                pystray.MenuItem("자동으로 켜고 끄기 (게임 감지)", lambda i, _: threading.Thread(
                                    target=strata_control, args=("auto",), daemon=True).start()))),
                            pystray.MenuItem("로그 열기", lambda i, _: pc.open_path(
                                APP_DIR / "logs" / "hermes-voice.log")),
                            pystray.MenuItem("앱 다시 시작", lambda i, _: (i.stop(), restart_app())),
                            pystray.MenuItem("종료", quit_app)))
    bubble.icon = icon
    icon.run_detached()

    hotkey = start_hotkey(app)
    threading.Thread(target=app.audio_loop, daemon=True).start()
    # warm the TTS model and pre-render the fixed prompts so greetings play instantly
    threading.Thread(target=warm_prompts, daemon=True).start()
    app.set_state(IDLE)
    log.info("Hermes Voice started")
    bubble.root.mainloop()
    if hotkey:
        hotkey.stop()
    os._exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("fatal")
        raise
