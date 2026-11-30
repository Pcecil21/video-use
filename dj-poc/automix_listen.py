"""A local "listener" for automix renders: Meta's Audiobox Aesthetics scorer (runs on this PC, nothing uploaded).

It returns four 1-10 scores per file:
  PQ  production quality     CE  content enjoyment
  PC  production complexity  CU  content usefulness

These are a machine's opinion, trained on general speech, sound and music. They are NOT Pete's taste and are
never used to pass or fail a render. Their only job is to rank variants and to be compared against his ratings:
`agreement` counts how often the scorer prefers the same render he did, and that number decides how much
weight the scores deserve. See AUTOMIX.md -> Listening scorer.

Needs the `audiobox-aesthetics` package (weights download from Hugging Face on first use).
"""
import hashlib
import json
import sys
import warnings
from pathlib import Path

import soundfile as sf

AXES = ("PQ", "PC", "CE", "CU")
_predictor = None


# The model weights are pinned: one exact revision of the Hugging Face repo, and the SHA-256 of the weights
# file recorded when it was first calibrated (2026-11-29). A different file is refused, so a changed or
# tampered upstream cannot silently replace the scorer. The file is safetensors (tensors only, no pickled code).
MODEL_REPO = "facebook/audiobox-aesthetics"
MODEL_REVISION = "9b1dd8e5df9af7216e836a98974fe3b82c56ded6"
MODEL_SHA256 = "a5a3c2412649cc2384ec525ffd5180ce6c4778f43bed6108e0a1303de04d014e"


def verify_sha256(path, expected):
    """Raise unless the file's SHA-256 is exactly `expected`."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    if h.hexdigest() != expected:
        raise RuntimeError(f"listening model weights do not match the pinned hash: {path} is {h.hexdigest()}, expected {expected}")


def _load():
    """Load the pinned, hash-checked model once per process (about 13 s)."""
    global _predictor
    if _predictor is None:
        warnings.filterwarnings("ignore")
        import torch
        from huggingface_hub import snapshot_download
        from audiobox_aesthetics.infer import AXES_NAME, AesMultiOutput, AesPredictor, Normalize
        local = Path(snapshot_download(MODEL_REPO, revision=MODEL_REVISION, allow_patterns=["config.json", "model.safetensors"]))
        verify_sha256(local / "model.safetensors", MODEL_SHA256)
        # Build the predictor from the verified local folder. The package's own loader fetches the repo's
        # latest revision by name, which is exactly what the pin is there to avoid.
        model = AesMultiOutput.from_pretrained(str(local), local_files_only=True)
        p = AesPredictor.__new__(AesPredictor)
        p.checkpoint_pth, p.precision, p.batch_size, p.data_col, p.sample_rate = None, "bf16", 1, "path", 16000
        p.device = torch.device("cpu")
        p.model = model.to(p.device).eval()
        p.target_transform = {a: Normalize(mean=model.target_transform[a]["mean"], std=model.target_transform[a]["std"]) for a in AXES_NAME}
        _predictor = p
    return _predictor


def aesthetics(path, piece_s=30, predictor=None):
    """Score a file in pieces of `piece_s` seconds and return the duration-weighted mean plus each piece.

    The model takes a whole file in one batch and ran out of memory here on a 3-minute song, so it is fed one
    piece at a time. The per-piece scores also show WHERE in a mix the scorer hears a change.
    """
    predictor = predictor or _load()
    dur = int(sf.info(str(path)).duration)
    starts = list(range(0, dur, piece_s))
    if len(starts) > 1 and dur - starts[-1] < piece_s / 3:      # fold a short tail into the piece before it
        starts.pop()
    pieces = []
    for i, a in enumerate(starts):
        b = dur if i == len(starts) - 1 else a + piece_s
        r = predictor.forward([{"path": str(path), "start_time": a, "end_time": b}])[0]
        pieces.append({"start_s": a, "end_s": b, **{k: float(r[k]) for k in AXES}})
    total = sum(p["end_s"] - p["start_s"] for p in pieces)
    out = {k: sum(p[k] * (p["end_s"] - p["start_s"]) for p in pieces) / total for k in AXES}
    out["pieces"] = pieces
    return out


def agreement(scores, pairs):
    """For each axis: in how many (preferred, rejected) pairs does the scorer rate the preferred one higher?

    `scores` maps a render name to its axis scores; `pairs` are Pete's judgements. This is the calibration:
    an axis that agrees with him no better than a coin toss carries no information about his taste.
    """
    axes = [k for k in AXES if all(k in scores[n] for pair in pairs for n in pair)]
    out = {}
    for k in axes:
        misses = [[good, bad] for good, bad in pairs if not scores[good][k] > scores[bad][k]]
        out[k] = {"agree": len(pairs) - len(misses), "of": len(pairs), "misses": misses}
    return out


def score_run(run_dir):
    """Score a finished automix run and save the result next to its scorecard."""
    run_dir = Path(run_dir)
    r = aesthetics(run_dir / "mix.wav")
    (run_dir / "listen.json").write_text(json.dumps(r, indent=1))
    return r


def format_scores(r):
    head = "  ".join(f"{k} {r[k]:.2f}" for k in AXES)
    rows = "\n".join(f"    {p['start_s']:4d}-{p['end_s']:<4d}s  " + "  ".join(f"{k} {p[k]:.2f}" for k in AXES) for p in r["pieces"])
    return head + "\n" + rows


if __name__ == "__main__":
    if sys.argv[1:2] == ["--run"]:                      # used by automix.render: score one run folder, write listen.json
        score_run(sys.argv[2])
    else:
        for f in sys.argv[1:]:
            print(f); print(format_scores(aesthetics(f)))
