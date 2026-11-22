"""Microphone-side audio: voice activity (Silero), the user-vs-TV voice check, echo cancellation, resampling.
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
"""
from __future__ import annotations

from hv_config import *  # noqa: F401,F403
from hv_config import _LIVE  # noqa: F401
from hv_state import *  # noqa: F401,F403

class SileroVAD:
    """Silero VAD v5 (ONNX, CPU, ~1 ms per 32 ms chunk). Fed the 80-ms frames; returns the highest speech
    probability among the 512-sample chunks completed by that frame."""
    PATH = APP_DIR / "models" / "silero_vad.onnx"
    URL = "https://github.com/snakers4/silero-vad/raw/v5.1.2/src/silero_vad/data/silero_vad.onnx"
    CHUNK, CTX = 512, 64

    def __init__(self) -> None:
        self.sess = None
        self.p = 0.0
        try:
            if not self.PATH.exists():
                self.PATH.parent.mkdir(exist_ok=True)
                tmp = self.PATH.with_suffix(".part")
                urllib.request.urlretrieve(self.URL, tmp)
                tmp.replace(self.PATH)
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads, opts.inter_op_num_threads = 1, 1
            self.sess = ort.InferenceSession(str(self.PATH), opts, providers=["CPUExecutionProvider"])
            log.info("VAD: Silero loaded")
        except Exception:
            log.exception("VAD unavailable - loudness only")
        self.reset()

    def reset(self) -> None:
        self.state = np.zeros((2, 1, 128), np.float32)
        self.ctx = np.zeros(self.CTX, np.float32)
        self.buf = np.zeros(0, np.float32)

    @property
    def ok(self) -> bool:
        return self.sess is not None

    def feed(self, frame: np.ndarray) -> float:
        if self.sess is None:
            return 1.0
        self.buf = np.concatenate([self.buf, frame.astype(np.float32) / 32768.0])
        best = None
        while len(self.buf) >= self.CHUNK:
            chunk, self.buf = self.buf[:self.CHUNK], self.buf[self.CHUNK:]
            x = np.concatenate([self.ctx, chunk])[None, :]
            self.ctx = chunk[-self.CTX:]
            out, self.state = self.sess.run(None, {"input": x, "state": self.state, "sr": np.array(16000, np.int64)})
            p = float(out[0][0])
            best = p if best is None else max(best, p)
        if best is not None:
            self.p = best
        return self.p

    def prob_of(self, audio: np.ndarray) -> np.ndarray:
        """Per-chunk speech probabilities of a whole clip (tests / diagnostics)."""
        self.reset()
        out = []
        for i in range(0, len(audio) - FRAME + 1, FRAME):
            out.append(self.feed(audio[i:i + FRAME]))
        self.reset()
        return np.array(out)


class SpeakerID:
    """'Is this the enrolled user?' — WeSpeaker ResNet34 embeddings (sherpa-onnx, CPU, ~0.1 s per phrase).

    The profile keeps the user's phrases (enrolled, plus confidently matched ones later) and background
    phrases (TV, other people: speech that clearly did not match). A phrase is the user's when it is close
    enough to the user AND closer to the user than to the background — with one phone mic everything shares
    the same channel, so an absolute threshold alone does not separate voices well."""
    MODEL = Path.home() / ".cache" / "speaker-id" / "wespeaker_resnet34_LM.onnx"
    PROFILE = APP_DIR / "speaker_profile.json"
    MAX_USER, MAX_BG = 40, 60

    def __init__(self) -> None:
        self.ext = None
        self.lock = threading.Lock()
        try:
            data = json.loads(self.PROFILE.read_text(encoding="utf-8"))
            self.user = [np.array(e, np.float32) for e in data.get("user", [])]
            self.bg = [np.array(e, np.float32) for e in data.get("bg", [])]
            self.user_auto = [np.array(e, np.float32) for e in data.get("user_auto", [])]
            self.app = [np.array(e, np.float32) for e in data.get("app", [])]
        except (OSError, ValueError):
            self.user, self.bg, self.user_auto = [], [], []
            self.app = []
        self.prune_background()

    def prune_background(self) -> None:
        """Drop 'background' samples that sound like the user: learned from the user's own noisy phrases, they
        make the user score 'closer to the TV' (01:53-01:55: 20 of the user's phrases ignored, bg at 0.95)."""
        if not self.user or not self.bg:
            return
        keep = [b for b in self.bg if self._sim(b, self.user) < CONFIG["speaker_learn_bg_below"]]
        if len(keep) != len(self.bg):
            log.info("speaker: dropped %d background samples that resemble the user (%d left)",
                     len(self.bg) - len(keep), len(keep))
            self.bg = keep
            self.save()

    @property
    def enrolled(self) -> bool:
        return len(self.user) >= 3

    @property
    def ubank(self) -> list[np.ndarray]:
        """The user's voice: the 5 enrollment lines plus phrases learned from real requests. Five lines alone kept
        the user near 0.74 and 5 of 41 real requests fell below the TV; with the learned ones they score ~0.86."""
        return self.user + self.user_auto

    def learn_user(self, audio: np.ndarray) -> bool:
        """Keep a real request as one more sample of the user's voice - only when it is clearly theirs judged by
        the ENROLLMENT lines alone (so a learned sample never vouches for the next one, and the TV cannot creep
        in the way it did when 'confident' phrases were learned before: 5 -> 19 samples, TV at 0.95)."""
        if not self.enrolled:
            return False
        try:
            e = self.embed(audio)
        except Exception:
            return False
        if e is None:
            return False
        su, sb = self._sim(e, self.user), self._sim(e, self.bg)
        if su < CONFIG["speaker_learn_user_sim"] or su < sb + CONFIG["speaker_learn_user_margin"]:
            return False
        if self.user_auto and max(float(e @ u) for u in self.user_auto) > 0.97:
            return False                                   # the same phrase twice
        self.user_auto = (self.user_auto + [e])[-CONFIG["speaker_user_auto_max"]:]
        self.save()
        log.info("speaker: learned the user's voice from a request (enrolled %.2f, background %.2f; %d learned)",
                 su, sb, len(self.user_auto))
        return True

    def embed(self, audio: np.ndarray) -> np.ndarray | None:
        if len(audio) < ENGINE_RATE * 0.8:                       # too short to say anything about the voice
            return None
        with self.lock:
            if self.ext is None:
                import sherpa_onnx
                self.ext = sherpa_onnx.SpeakerEmbeddingExtractor(
                    sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self.MODEL), num_threads=2))
            s = self.ext.create_stream()
            s.accept_waveform(ENGINE_RATE, audio.astype(np.float32) / 32768)
            s.input_finished()
            e = np.array(self.ext.compute(s), np.float32)
        return e / (np.linalg.norm(e) + 1e-9)

    @staticmethod
    def _sim(e: np.ndarray, bank: list[np.ndarray]) -> float:
        if not bank:
            return 0.0
        sims = sorted((float(e @ b) for b in bank), reverse=True)
        return float(np.mean(sims[:3]))                          # closest few: robust to one odd sample

    def check(self, audio: np.ndarray, lenient: bool = False, strict: bool = False) -> tuple[bool, float, float]:
        """(is the user, similarity to user, similarity to background). True when not enrolled/disabled.
        lenient: we are waiting for the user's answer, so a phrase that is fairly close to them counts even if
        the background bank scores higher (missing their reply ends the conversation).
        strict: we are speaking/thinking, so the phrase could cut us off: a 2-s stretch must be clearly theirs."""
        if self.user and not self.PROFILE.exists():          # deleted from the settings panel
            self.user, self.bg, self.user_auto, self.app = [], [], [], []
        if not (CONFIG["speaker_id_enabled"] and self.enrolled):
            return True, 0.0, 0.0
        try:
            e = self.embed(audio)
        except Exception:
            log.exception("speaker check failed")
            return True, 0.0, 0.0
        if e is None:
            return True, 0.0, 0.0                                # '응' is too short to judge: let it through
        su, sb = self._sim(e, self.ubank), self._sim(e, self.bg)
        if strict and self.app_like(e, su):
            log.info("speaker: our own voice (app %.2f, user %.2f) - not the user", self._sim(e, self.app), su)
            return False, su, sb
        # clearly the user's voice -> yes; otherwise only when closer to the user than to the background.
        # The user profile is ONLY what was read at enrollment: learning 'confident' phrases let TV voices that
        # slipped through once creep into it until they looked like the user (5 -> 19 phrases, TV at 0.95).
        # lenient: waiting for the user's reply. With the learned samples TV lines reach 0.70-0.77 here, so the
        # phrase must also not lean clearly to the TV (20:13-20:24: TV at -0.08..-0.21, the user at -0.04..+0.3)
        ok = self._decide(su, sb) or (lenient and su >= CONFIG["speaker_listen_sim"]
                                      and su >= sb - CONFIG["speaker_listen_tv_lead"])
        if not ok and len(audio) >= ENGINE_RATE * 3:
            # The user talking while the TV plays: the whole phrase leans 'background' (0.70 vs 0.88), yet the
            # 2-s stretches where only the user speaks are clearly theirs (0.76 vs 0.65). Any such stretch counts.
            wins = self._windows(audio)
            best = max(wins, key=lambda s: s[0] - s[1], default=(0.0, 1.0))
            if strict:
                # While we play, a stretch of OUR voice scores low on 'background' (TTS isn't in that bank), so
                # 0.63 vs 0.51 let TV + our filler through as an interruption (03:08:10, best stretch 0.65).
                # The user's real interruptions reach 0.71-0.73: require a clearly-theirs stretch.
                wins = self._windows(audio, with_app=True)
                # a stretch of our own voice is not the user's (19:33 '메모장, 헤르메스' got in on one)
                wins = [w for w in wins if not (w[2] and w[2] >= w[0] + 0.03)]
                best = max(wins, key=lambda s: s[0], default=(0.0, 1.0, 0.0))
                rescued = best[0] >= CONFIG["speaker_window_sim_busy"] and best[0] >= best[1] + 0.08
            else:
                rescued = self._decide(*best, window=True)
            if rescued:
                log.info("speaker: user found in a 2-s stretch (user %.2f, bg %.2f; whole %.2f/%.2f)",
                         best[0], best[1], su, sb)
                return True, best[0], best[1]
        if not ok and len(audio) >= ENGINE_RATE * 3 and len(self.bg) >= 3 and not strict:
            # The user's words inside a long TV stretch: the whole phrase scores 'TV' (0.66 vs 0.89) and the 2-s rule
            # above misses it, yet 1.5-s windows over the user's words are clearly theirs. 05:31:46 '마인크래프트는
            # 용량이 얼마야' was dropped this way. Two such windows: theirs (trim_to_user then cuts the TV off).
            mine = self._user_windows(audio)
            if mine >= 2:
                log.info("speaker: user found in %d 1.5-s windows inside other sound (whole %.2f/%.2f)", mine, su, sb)
                return True, su, sb
        if not ok and su < CONFIG["speaker_learn_bg_below"]:     # clearly someone else: learn the background
            self.bg = (self.bg + [e])[-self.MAX_BG:]
            self.save()
        return ok, su, sb

    def maybe_user(self, audio: np.ndarray) -> bool:
        """A short phrase with one window that could be the user (close to them and about as close as to the TV):
        worth writing down to see if it is a reply. TV-only phrases score 0.50-0.62 on 'user' here."""
        if not self.active:
            return False
        win = int(1.5 * ENGINE_RATE)
        if len(audio) < win:
            spans = [audio]
        else:
            spans = [audio[i:i + win] for i in range(0, len(audio) - win + 1, ENGINE_RATE // 2)]
        for s in spans:
            try:
                e = self.embed(s)
            except Exception:
                continue
            if e is None:
                continue
            su, sb = self._sim(e, self.ubank), self._sim(e, self.bg)
            if su >= CONFIG["speaker_reply_sim"] and su >= sb - 0.03:
                return True
        return False

    def _user_windows(self, audio: np.ndarray) -> int:
        """How many 1.5-s windows are clearly the user's. 'Clearly' = >= 0.66 to the user AND 0.08 over the TV bank:
        with the looser 0.60 / 0.05 a male TV voice scored 4 windows (17:31 '기아 타이거즈…' answered as a request);
        the user's own phrases inside TV score 4-5 such windows, that TV line 0."""
        return len(self._strong_windows(audio))

    def _strong_windows(self, audio: np.ndarray) -> list[int]:
        win, hop, out = int(1.5 * ENGINE_RATE), ENGINE_RATE // 2, []
        for i in range(0, len(audio) - win + 1, hop):
            try:
                e = self.embed(audio[i:i + win])
            except Exception:
                continue
            if e is None:
                continue
            su, sb = self._sim(e, self.ubank), self._sim(e, self.bg)
            if su >= CONFIG["speaker_strong_sim"] and su >= sb + CONFIG["speaker_strong_margin"]:
                out.append(i)
        return out

    def trim_strict(self, audio: np.ndarray) -> np.ndarray | None:
        """Only the stretch around the clearly-user windows (for a phrase the TV kept open for 30 s)."""
        mine = self._strong_windows(audio)
        if not mine:
            return None
        win = int(1.5 * ENGINE_RATE)
        start = max(0, mine[0] - int(0.5 * ENGINE_RATE))
        end = min(len(audio), mine[-1] + win + int(0.9 * ENGINE_RATE))
        return audio[start:end]

    @property
    def active(self) -> bool:
        return bool(CONFIG["speaker_id_enabled"] and self.enrolled and self.PROFILE.exists())

    def user_sim(self, audio: np.ndarray) -> float | None:
        """Similarity of a short stretch (>= 0.8 s) to the enrolled voice; None if it can't be judged."""
        try:
            e = self.embed(audio)
        except Exception:
            log.exception("speaker embed failed")
            return None
        return None if e is None else self._sim(e, self.ubank)

    def trim_to_user(self, audio: np.ndarray) -> np.ndarray:
        """Cut a phrase down to the stretch where the enrolled voice is (TV before/after removed).
        On real recordings user-only 1.5-s windows score 0.66-0.80 and TV-only ones 0.50-0.62
        (e.g. 00:31 '…메모장 틀어봐' = 5.5-8.5 s of a 14 s capture, the rest TV)."""
        if not self.active or len(audio) < 3 * ENGINE_RATE:
            return audio
        win, hop = int(1.5 * ENGINE_RATE), ENGINE_RATE // 2
        sims, pairs = [], []
        for i in range(0, len(audio) - win + 1, hop):
            try:
                e = self.embed(audio[i:i + win])
            except Exception:
                log.exception("speaker embed failed")
                e = None
            su = -1.0 if e is None else self._sim(e, self.ubank)
            sims.append((i, su))
            pairs.append((i, su, -1.0 if e is None else self._sim(e, self.bg)))
        cut = self._trim_by_background(audio, pairs, win)
        if cut is not None:
            return cut
        if not any(s >= CONFIG["speaker_trim_sim"] for _, s in sims):
            return audio                                          # nothing clearly theirs: leave it whole
        # Only cut stretches at the edges that are CLEARLY not the user. Keeping just the >= 0.67 windows lost
        # real words once the TV got louder (00:58 '어제 새벽에' = 2.3 s kept of 9.2 s): with loud TV the user's
        # own windows fall to ~0.6. A few TV words reaching Hermes is far better than dropping the user's.
        keep = [i for i, s in sims if s >= CONFIG["speaker_edge_sim"]]
        pad = int(0.6 * ENGINE_RATE)
        start, end = max(0, keep[0] - pad), min(len(audio), keep[-1] + win + pad)
        if end - start < len(audio) * 0.5 and len(audio) < 12 * ENGINE_RATE:
            return audio                       # would drop most of a normal-length phrase: don't trust it
        if start > 0 or end < len(audio):
            log.info("speaker: kept %.1f-%.1fs of %.1fs (rest is other voices / TV)",
                     start / ENGINE_RATE, end / ENGINE_RATE, len(audio) / ENGINE_RATE)
        return audio[start:end]

    def _trim_by_background(self, audio: np.ndarray, pairs: list[tuple[int, float, float]],
                            win: int) -> np.ndarray | None:
        """Cut the edges that sound more like the learned background (TV) than like the user.
        The user-only rule above missed the TV: TV stretches still score 0.57-0.72 on 'user', but 0.73-0.90 on
        'background', while the user's own stretches score 0.25-0.66 there (04:36 '…브라우저 종료 시켜줘. 오 이 애
        유튜브 하자고.' = user 1.5-7 s, TV after; 04:17 '메모장 열어줘. 아까 이거 얼마?' = user 1.5-4 s).
        None = not enough to go on (no background bank, nothing clearly the user's): use the older rule."""
        if len(self.bg) < 3:
            return None
        mine = [i for i, su, sb in pairs if su >= 0 and su >= sb + CONFIG["speaker_trim_bg_margin"]]
        if not mine:
            return None
        # more room after than before: 0.5 s cut the last syllable ('…알려' heard as '…알고', 05:31)
        start = max(0, mine[0] - int(0.5 * ENGINE_RATE))
        end = min(len(audio), mine[-1] + win + int(0.9 * ENGINE_RATE))
        if end - start < 1.5 * ENGINE_RATE:
            return None
        if start > 0 or end < len(audio):
            log.info("speaker: kept %.1f-%.1fs of %.1fs (edges sound like the TV / background)",
                     start / ENGINE_RATE, end / ENGINE_RATE, len(audio) / ENGINE_RATE)
        return audio[start:end]

    def _decide(self, su: float, sb: float, window: bool = False) -> bool:
        if su >= CONFIG["speaker_accept_sim"]:
            return True
        margin = CONFIG["speaker_margin"] + (CONFIG["speaker_window_extra"] if window else 0.0)   # a 2-s stretch must win clearly
        return su >= CONFIG["speaker_min_sim"] and su >= sb + margin

    def _windows(self, audio: np.ndarray, with_app: bool = False) -> list[tuple]:
        """(user, background[, app]) similarity of 2-s stretches; at most ~12 of them however long the phrase."""
        win = 2 * ENGINE_RATE
        hop = max(ENGINE_RATE, (len(audio) - win) // 11)
        out = []
        for i in range(0, len(audio) - win + 1, hop):
            e = self.embed(audio[i:i + win])
            if e is not None:
                row = (self._sim(e, self.ubank), self._sim(e, self.bg))
                out.append(row + ((self._sim(e, self.app) if len(self.app) >= 2 else 0.0),) if with_app else row)
        return out

    # The app's own voice, heard back through the phone: it scored 0.80-0.81 on the user's bank, as close as the
    # user (0.82-0.85), and our news reading + TV passed as an interruption (19:33). Its own bank: 0.89-0.92.
    MAX_APP = 30

    def app_like(self, e: np.ndarray, su: float) -> bool:
        if len(self.app) < 2:
            return False
        sa = self._sim(e, self.app)
        return sa >= CONFIG["speaker_app_sim"] and sa >= su + CONFIG["speaker_app_margin"]

    def learn_app(self, audio: np.ndarray) -> None:
        """A phrase that turned out to be our own voice (its words match what we just said): learn how we sound."""
        try:
            e = self.embed(audio)
        except Exception:
            return
        if e is None or (self.app and max(float(e @ a) for a in self.app) > 0.98):
            return
        if self.bg and self._sim(e, self.bg) >= 0.85:      # the TV was in it (20:25 sample: 0.94 on the TV bank)
            return
        self.app = (self.app + [e])[-self.MAX_APP:]
        self.save()
        log.info("speaker: learned the app's own voice (%d samples)", len(self.app))

    def enroll(self, audio: np.ndarray) -> bool:
        e = self.embed(audio)
        if e is None:
            return False
        self.user.append(e)
        return True

    def seed_background(self, folder: Path) -> int:
        """After enrolling: recent recordings that clearly are not the user (TV, room noise) seed the
        background bank, so the 'closer to the user than to the background' rule works from the start."""
        n = 0
        for f in sorted(folder.glob("*.wav"), key=lambda p: p.stat().st_mtime)[-150:]:
            if "enroll" in f.name:
                continue
            try:
                with wave.open(str(f)) as w:
                    audio = np.frombuffer(w.readframes(w.getnframes()), np.int16)
                e = self.embed(audio)
            except Exception:
                continue
            # Only phrases clearly unlike the new enrollment: the old, looser limit (0.65 for 'other-voice') let
            # the user's own misjudged phrases into the background, after which the user scored 'background'.
            limit = CONFIG["speaker_min_sim"] - (0.05 if "other-voice" in f.name else 0.15)
            if e is None or self._sim(e, self.user) >= limit:
                continue
            if self.bg and max(float(e @ b) for b in self.bg) > 0.97:   # the same clip saved twice
                continue
            self.bg.append(e)
            n += 1
        self.bg = self.bg[-self.MAX_BG:]
        return n

    def reset(self) -> None:
        self.user, self.bg, self.user_auto = [], [], []
        self.save()

    def save(self) -> None:
        try:
            self.PROFILE.write_text(json.dumps({"user": [e.round(5).tolist() for e in self.user],
                                                "user_auto": [e.round(5).tolist() for e in self.user_auto],
                                                "bg": [e.round(5).tolist() for e in self.bg],
                                                "app": [e.round(5).tolist() for e in self.app]}), encoding="utf-8")
        except OSError:
            log.exception("speaker profile save failed")


ENROLL_LINES = ["안녕 헤르메스, 오늘 날씨 어때?", "근처에 맛있는 돼지국밥집 좀 찾아 줘.", "메모장 열고 할 일 목록 정리해 줘.",
                "지금 컴퓨터 메모리 얼마나 쓰고 있어?", "음악 볼륨 조금만 줄여 줄래?"]
ENROLL_MAX_SEC = 7         # one enrollment sentence takes ~3-5 s; longer means the TV kept the capture open
ENROLL_MIN_MATCH = 0.5     # the transcript must resemble the sentence (not the TV) to become a voice print


def save_utterance(audio: np.ndarray, text: str, tag: str = "") -> None:
    """Keep the last 200 captured utterances (logs/utterances/*.wav) to diagnose clipped words.
    Only the live app saves: test/sim audio here would later be learned as 'background voices'."""
    if not _LIVE:
        return
    d = APP_DIR / "logs" / "utterances"
    try:
        d.mkdir(exist_ok=True)
        name = time.strftime("%H%M%S") + (f"-{tag}" if tag else "") + "-" + re.sub(r"[^\w가-힣]+", "_", text)[:30]
        with wave.open(str(d / f"{name}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(ENGINE_RATE)
            w.writeframes(audio.astype(np.int16).tobytes())
        for old in sorted(d.glob("*.wav"), key=lambda p: p.stat().st_mtime)[:-200]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


class Resampler:
    """Streaming band-limited resampler (Kaiser-windowed sinc, ~64 taps). The old np.interp decimation had no
    low-pass, so everything above 8 kHz in the 44.1/48 kHz mic stream folded back into the speech band as
    noise. Emits exactly `frame` output samples at a time (the engine's 80 ms frames)."""
    HALF = 32                                             # taps on each side, in input samples

    def __init__(self, src_rate: int, dst_rate: int, frame: int) -> None:
        self.step = src_rate / dst_rate
        self.fc = 0.45 / self.step if self.step > 1 else 0.45     # cutoff in cycles per input sample
        self.frame = frame
        self.buf = np.zeros(self.HALF, np.float32)       # history so the first output has its left taps
        self.pos = float(self.HALF - 1)
        self.out = np.zeros(0, np.float32)
        self.taps = np.arange(-self.HALF + 1, self.HALF + 1)

    def _kernel(self, t: np.ndarray) -> np.ndarray:
        w = np.kaiser(2 * self.HALF + 1, 8.0)
        win = np.interp(t, np.arange(-self.HALF, self.HALF + 1), w, left=0.0, right=0.0)
        return 2 * self.fc * np.sinc(2 * self.fc * t) * win

    def process(self, x: np.ndarray) -> list[np.ndarray]:
        self.buf = np.concatenate([self.buf, x.astype(np.float32)])
        last = len(self.buf) - self.HALF - 1
        if last >= self.pos:
            n = int((last - self.pos) // self.step) + 1
            t = self.pos + np.arange(n) * self.step
            base = np.floor(t).astype(np.int64)
            idx = base[:, None] + self.taps[None, :]
            w = self._kernel(idx - t[:, None])
            w /= w.sum(axis=1, keepdims=True)
            self.out = np.concatenate([self.out, (self.buf[idx] * w).sum(axis=1)])
            self.pos += n * self.step
            drop = max(0, int(self.pos) - self.HALF)
            self.buf, self.pos = self.buf[drop:], self.pos - drop
        frames = []
        while len(self.out) >= self.frame:
            frames.append(np.clip(self.out[:self.frame], -32768, 32767).astype(np.int16))
            self.out = self.out[self.frame:]
        return frames


class EchoCanceller:
    """WebRTC AEC3 (via livekit's AudioProcessingModule) on 10 ms / 16 kHz frames.

    Playback feeds the reference ("render") stream; the audio thread pulls one reference frame per captured
    frame (silence when nothing plays), so both streams stay on one thread at a steady real-time pace.
    """
    FRAME = 160                                           # 10 ms at 16 kHz
    HINT_MS = 150                                         # left for AEC3 to track (WebRTC accepts 0..500 ms)

    def __init__(self, delay_ms: int) -> None:
        from livekit import rtc
        self.rtc = rtc
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, high_pass_filter=True,
                                             noise_suppression=bool(CONFIG["aec_noise_suppression"]))
        self.apm.set_stream_delay_ms(self.HINT_MS)
        # Noise suppression helps the level-based detectors (wake word, barge-in, endpointing) but smears
        # consonants and voice timbre, so ASR and speaker ID get a second, echo-cancelled-only copy.
        self.apm_asr = None
        if CONFIG["aec_noise_suppression"]:
            self.apm_asr = rtc.AudioProcessingModule(echo_cancellation=True, high_pass_filter=True,
                                                     noise_suppression=False)
            self.apm_asr.set_stream_delay_ms(self.HINT_MS)
        # The TV -> phone echo arrives ~0.7 s after we write the audio, more than AEC3 aligns well, so the
        # reference itself is held back by the measured delay (in capture-clock time) minus the hint.
        self.lag = max(0.0, delay_ms / 1000 - self.HINT_MS / 1000)
        self.clock = 0.0                                  # advances 10 ms per processed capture sub-frame
        self.next_t = 0.0                                 # keeps consecutive playback chunks contiguous
        self.render: collections.deque = collections.deque(maxlen=1000)   # (due time, 10 ms frame)
        self.silence = np.zeros(self.FRAME, np.int16)

    def set_delay(self, delay_s: float) -> None:
        self.lag = max(0.0, delay_s - self.HINT_MS / 1000)

    def feed_playback(self, pcm_tts_rate: np.ndarray) -> None:
        """Called as each playback chunk is written: resample to 16 kHz and queue 10 ms reference frames."""
        x = pcm_tts_rate.astype(np.float32)
        n = int(len(x) * ENGINE_RATE / TTS_RATE)
        if n < self.FRAME:
            return
        y = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.int16)
        t = max(self.clock, self.next_t)
        for i in range(0, n - self.FRAME + 1, self.FRAME):
            self.render.append((t + self.lag, y[i:i + self.FRAME]))
            t += 0.01
        self.next_t = t

    def process(self, frame: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Clean one captured engine frame (80 ms = 8 x 10 ms): (echo-cancelled + denoised for the detectors,
        echo-cancelled only for ASR / speaker ID; the same array when noise suppression is off)."""
        out = np.empty_like(frame)
        out_asr = np.empty_like(frame) if self.apm_asr is not None else out
        rtc = self.rtc
        for i in range(0, len(frame), self.FRAME):
            self.clock += 0.01
            ref = self.render.popleft()[1] if self.render and self.render[0][0] <= self.clock else self.silence
            sub = frame[i:i + self.FRAME].tobytes()
            for apm, dst in ((self.apm, out), (self.apm_asr, out_asr)):
                if apm is None:
                    continue
                apm.process_reverse_stream(rtc.AudioFrame(ref.tobytes(), ENGINE_RATE, 1, self.FRAME))
                mf = rtc.AudioFrame(sub, ENGINE_RATE, 1, self.FRAME)
                apm.process_stream(mf)
                dst[i:i + self.FRAME] = np.frombuffer(bytes(mf.data), dtype=np.int16)
        return out, out_asr
