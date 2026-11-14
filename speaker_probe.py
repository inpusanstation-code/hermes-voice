"""Speaker-embedding similarity of the saved utterances (logs/utterances) to see whether voices separate."""
import sys
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

MODEL = Path.home() / ".cache" / "speaker-id" / "wespeaker_resnet34_LM.onnx"
ext = sherpa_onnx.SpeakerEmbeddingExtractor(sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL), num_threads=2))


def embed(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    s = ext.create_stream()
    s.accept_waveform(16000, x)
    s.input_finished()
    e = np.array(ext.compute(s))
    return e / np.linalg.norm(e)


sys.stdout.reconfigure(encoding="utf-8")
files = sorted(Path("logs/utterances").glob("*.wav"))
embs = {f.name[:40]: embed(f) for f in files}
names = list(embs)
for i, a in enumerate(names):
    print(f"{i:2} {a}")
print("     " + " ".join(f"{i:4}" for i in range(len(names))))
for i, a in enumerate(names):
    print(f"{i:4} " + " ".join(f"{embs[a] @ embs[b]:4.2f}" if i != j else "  - " for j, b in enumerate(names)))
