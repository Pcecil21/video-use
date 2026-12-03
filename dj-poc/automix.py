"""automix: one settings-driven mashup renderer, scored and logged on every run.

A spec (JSON) names the sources, where their bars go, which vocal phrases go on which bars, what percussion and
effects are added from a sample kit, and the mix settings. `render(spec)`:

  1. prepares each source once (decode, time-stretch to the spec's tempo, pitch-shift) and caches it;
  2. builds four lanes (vocals, drums, music, bass) on the spec's bar grid;
  3. masters to the target loudness with a true-peak limiter;
  4. writes everything to <out_dir>/runs/<spec id>/, runs the scorecard, and records the run in
     <out_dir>/ratings.jsonl so it can be rated and used as the base for the next variant.

Command line:
  python automix.py draft   <vocal song> <bed song> <drop song> --out <folder> [--vocal-stem <wav>] [--skip <s,...>] [--speech <file>] [--skip-speech <s,...>] [--hooks <s,...>] [--render]
                            [--speech2 <file>] [--speech-lines "s-e@bar,..."] [--speech2-lines ...] [--separate-speech] [--separate-speech2]
                            [--vocal-lines "s-e@bar, s-e<bar, s-e@bar~"]
  python automix.py words   <out_dir> <audio file> ...        (faster-whisper on this PC; --upload for ElevenLabs Scribe)
  python automix.py render  <spec.json> [--no-listen]
  python automix.py score   <run folder>
  python automix.py listen  <out_dir> <run id>
  python automix.py calibrate <out_dir>
  python automix.py rate    <out_dir> <run id> <1-5> ["note"]
  python automix.py next    <out_dir> [--write <new spec.json>]
  python automix.py history <out_dir>

The renderer grew out of four hand-written scripts (2026-11-29). Timing rules it keeps from them: sources are
placed by their own measured bar grid, never by a beat tracker's raw beat list; Rubber Band always gets an
explicit ratio; vocals are stretched once from the original stem.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import warnings
from pathlib import Path

import numpy as np

warnings.filterwarnings("ignore")
import librosa  # noqa: E402
import soundfile as sf  # noqa: E402
from scipy import signal  # noqa: E402

import automix_ratings as ratings  # noqa: E402
import recordings  # noqa: E402
import automix_scorecard as scorecard  # noqa: E402

SR = 48000
RB = Path.home() / "AppData/Local/dj-mix/tools/rubberband-4.0.0/rubberband-4.0.0-gpl-executable-windows/rubberband-r3.exe"
LANES = ("vocals", "drums", "music", "bass")
MIX_DEFAULTS = {
    "vocal_over_bed_db": 8.0,     # vocal level relative to the backing's 150 Hz-8 kHz level under it (8-9 measured as balanced)
    "ride": 0.75,                 # how much of the backing's level changes the vocal follows (0-1)
    "hall_db": -11.0,             # vocal hall level relative to the dry vocal
    "hall_bus_db": -5.0,          # shared hall for percussion, ambience and throws
    "hall_rt_s": 3.8,             # hall decay (lows); highs decay in half the time
    "delay_db": -7.0,             # echo level
    "delay_beats": 0.75,          # dotted eighth
    "delay_feedback": 0.58,
    "glue_ratio": 1.6,            # bus compression ratio
    "clip_knee": 0.80,            # soft clip starts at this fraction of the loudest peaks
    "bed_hall_send": {},          # per-source send into the shared hall, e.g. {"rio": 0.1}
}
VOCAL_DEFAULTS = {"pad_before_s": 0.18, "pad_after_s": 0.45, "highpass_hz": 140, "comp_ratio": 2.5, "air_db": 2.0, "expander_db": 14.0}
SPEECH_DEFAULTS = {"pad_before_s": 0.10, "pad_after_s": 0.35, "highpass_hz": 110, "comp_ratio": 3.0, "over_bed_db": 11.0}


def run(cmd):
    subprocess.run([str(c) for c in cmd], check=True)


def ff(args):
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + args)


# ------------------------------------------------------------------ DSP helpers
def butter(kind, f, order=2):
    return signal.butter(order, f, btype=kind, fs=SR, output="sos")


def biquad(kind, f, q=0.707, gain_db=0.0):
    """RBJ cookbook peak / high-shelf as one SOS row."""
    a = 10 ** (gain_db / 40); w = 2 * np.pi * f / SR; al = np.sin(w) / (2 * q); c = np.cos(w)
    if kind == "peak":
        b0, b1, b2, a0, a1, a2 = 1 + al * a, -2 * c, 1 - al * a, 1 + al / a, -2 * c, 1 - al / a
    else:
        s = 2 * np.sqrt(a) * al
        b0, b1, b2 = a * ((a + 1) + (a - 1) * c + s), -2 * a * ((a - 1) + (a + 1) * c), a * ((a + 1) + (a - 1) * c - s)
        a0, a1, a2 = (a + 1) - (a - 1) * c + s, 2 * ((a - 1) - (a + 1) * c), (a + 1) - (a - 1) * c - s
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]])


BLK = 48        # 1 ms control rate


def env_db(x, attack_ms, release_ms):
    """Level envelope in dB (1 ms steps, attack/release smoothing), returned per sample."""
    mono = x if x.ndim == 1 else x.mean(1)
    n = max(len(mono) // BLK, 1)
    p = (mono[: n * BLK].reshape(n, -1) ** 2).mean(1)
    a, r = np.exp(-1 / attack_ms), np.exp(-1 / release_ms)
    e = np.empty(n); s = 0.0
    for i in range(n):
        c = a if p[i] > s else r
        s = c * s + (1 - c) * p[i]; e[i] = s
    return np.interp(np.arange(len(mono)), np.arange(n) * BLK + BLK / 2, 10 * np.log10(e + 1e-12))


def db2lin(d):
    return 10 ** (np.asarray(d) / 20)


def rms_db(x):
    return 10 * np.log10(np.mean(np.square(x)) + 1e-12) if len(x) else -120.0


def add(buf, clip, pos, gain=1.0):
    """Mix clip into buf at sample pos; mono clips go to both channels of a stereo buffer."""
    if pos < 0:
        clip = clip[-pos:]; pos = 0
    n = min(len(clip), len(buf) - pos)
    if n <= 0:
        return
    c = clip[:n]
    if buf.ndim == 2 and c.ndim == 1:
        c = c[:, None]
    elif buf.ndim == 1 and c.ndim == 2:
        c = c.mean(1)
    buf[pos:pos + n] += gain * c


def edges(x, fade_in=0.006, fade_out=None):
    fade_out = fade_in if fade_out is None else fade_out
    y = x.copy()
    for f, tail in ((int(fade_in * SR), False), (int(fade_out * SR), True)):
        f = min(f, len(y))
        if f < 2:
            continue
        r = np.linspace(0, 1, f) if y.ndim == 1 else np.linspace(0, 1, f)[:, None]
        if tail:
            y[-f:] *= r[::-1]
        else:
            y[:f] *= r
    return y


def soft_clip(x, knee, ceil):
    a = np.abs(x)
    return np.where(a <= knee, x, np.sign(x) * (knee + (ceil - knee) * np.tanh((a - knee) / (ceil - knee))))


# ------------------------------------------------------------------ sources
def _cache_key(*parts):
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:12]


def prepare_source(name, src, beat, work):
    """Decode one source to 48 kHz, stretch it to the spec tempo and pitch-shift it. Cached by its settings.

    Returns (audio, ratio, excerpt_start). A source with `beat_s` is stretched so its beat matches the spec's;
    without it, `time_ratio` (default 1) is used.
    """
    path = Path(src["file"])
    ratio = beat / src["beat_s"] if "beat_s" in src else float(src.get("time_ratio", 1.0))
    pitch = float(src.get("pitch_st", 0.0))
    t0, t1 = src.get("excerpt", [0.0, None])
    # Keyed by the source's content and the stretcher's identity, not its path and date: a different recording
    # saved under the same name, size and time must not reuse this one's stretched audio.
    key = _cache_key(recordings.file_sha256(path), tool_identity()["rubberband"], ratio, pitch, t0, t1, src.get("mono", False), src.get("gain_db", 0.0))
    out = work / f"{name}_{key}.wav"
    if not out.exists():
        work.mkdir(parents=True, exist_ok=True)
        dec = work / f"_{name}_dec.wav"
        final, out = out, work / f"_{name}_{key}.partial.wav"       # written whole, then renamed: no half files
        args = (["-ss", t0] if t0 else []) + (["-t", t1 - t0] if t1 else []) + ["-i", path, "-af", f"volume={src.get('gain_db', 0.0)}dB",
                "-ac", 1 if src.get("mono") else 2, "-ar", SR, "-c:a", "pcm_f32le", dec]
        ff(args)
        if abs(ratio - 1) < 1e-6 and pitch == 0:
            dec.replace(out)
        else:
            run([RB, "-q", "-t", f"{ratio:.8f}", "-p", pitch, dec, out])       # ratio is always explicit
            dec.unlink()
        os.replace(out, final)
        out = final
    audio = sf.read(out, dtype="float64", always_2d=True)[0]
    return (audio[:, 0] if src.get("mono") else audio), ratio, float(t0 or 0.0)


class Source:
    def __init__(self, name, src, beat, bpb, work):
        self.name, self.cfg, self.bpb = name, src, bpb
        self.audio, self.ratio, self.t0 = prepare_source(name, src, beat, work)

    def at(self, t):
        """Sample index, in the prepared audio, of time t (seconds) in the original file."""
        return int(round((t - self.t0) * self.ratio * SR))

    def bar(self, k):
        """Sample index of the source's own bar k (bars may be fractional)."""
        c = self.cfg
        return self.at(c.get("offset_s", 0.0) + c["beat_s"] * (c.get("downbeat_index", 0) + self.bpb * k))


# ------------------------------------------------------------------ sample kit
def _fundamental(x, sr, lo, hi, t0=0.0, t1=0.5):
    seg = x[int(t0 * sr): int(t1 * sr)].mean(1)
    S = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n=1 << 18)); fr = np.fft.rfftfreq(1 << 18, 1 / sr)
    m = (fr >= lo) & (fr <= hi)
    return float(fr[m][np.argmax(S[m])])


class Kit:
    """Named one-shot samples (each with one or more takes), loaded on first use at 48 kHz, peak-normalised.
    `tune_hz` re-pitches a sample by resampling, like a sampler key, so its fundamental lands on that note."""

    def __init__(self, kit):
        self.dir = Path(kit["samples_dir"]); self.defs = kit["samples"]; self._cache = {}
        if not self.dir.is_dir():          # the archive holding the samples moved once already (2026-11-30)
            raise FileNotFoundError(f"kit samples_dir not found: {self.dir}. Update samples_dir in the kit JSON.")

    def takes(self, name):
        if name not in self._cache:
            d = self.defs[name]
            self._cache[name] = [self._load(f, d) for f in d["files"]]
        return self._cache[name]

    def _load(self, rel, d):
        x, sr = sf.read(self.dir / rel, always_2d=True, dtype="float64")
        ratio = d["tune_hz"] / _fundamental(x, sr, *d["f_range"], *d.get("f_win", (0.0, 0.5))) if d.get("tune_hz") else 1.0
        y = librosa.resample(x.T, orig_sr=sr * ratio, target_sr=SR).T
        pk = np.abs(y).max()
        if d.get("trim", True):                     # start 1 ms before the sound reaches 3% of its peak
            on = int(np.argmax(np.abs(y).max(1) > 0.03 * pk)); y = y[max(on - SR // 1000, 0):]
        tail = d.get("tail")
        y = edges(y[: int(tail * SR)], 0.0005, min(0.05, tail / 3)) if tail else edges(y, 0.0005, 0.02)
        return y / pk


def _swell_peak(x):
    w = int(0.05 * SR)
    return int(np.argmax(np.convolve(np.abs(x).mean(1), np.ones(w) / w, mode="same")))


def _loop_to(x, n, xf=1.5):
    """Sustain a sample for n samples by cross-fade looping its steady middle."""
    a, b = int(2.0 * SR), len(x) - int(2.0 * SR); core = x[a:b]; f = int(xf * SR)
    out = np.zeros((n + len(core), 2)); pos = 0; first = True; r = np.linspace(0, 1, f)[:, None]
    while pos < n:
        seg = core.copy()
        if not first:
            seg[:f] *= r
        seg[-f:] *= r[::-1]
        out[pos:pos + len(seg)] += seg; pos += len(seg) - f; first = False
    return out[:n]


# ------------------------------------------------------------------ render identity
# Bump when render() changes in a way the code hash would not show (it always shows: this is for humans).
RENDERER_VERSION = "automix-render-2"
_TOOLS = {}


def tool_identity():
    """SHA-256 (first 16) of the ffmpeg and Rubber Band executables in use: a different build can change audio."""
    if not _TOOLS:
        for name, exe in (("ffmpeg", shutil.which("ffmpeg")), ("rubberband", shutil.which(RB) or RB)):
            _TOOLS[name] = f"{Path(exe).name}:{recordings.file_sha256(exe)[:16]}" if exe and Path(exe).is_file() else f"missing:{exe}"
    return _TOOLS


def _kit_identity(spec):
    """Kit definition plus the hash of every sample file it names."""
    if not spec.get("kit"):
        return None
    if isinstance(spec["kit"], dict):
        cfg, cfg_id = spec["kit"], "inline"
    else:
        cfg, cfg_id = json.loads(Path(spec["kit"]).read_text()), recordings.file_sha256(spec["kit"])
    if not Path(cfg["samples_dir"]).is_dir():
        raise FileNotFoundError(f"kit samples_dir not found: {cfg['samples_dir']}. Update samples_dir in the kit JSON.")
    files = sorted({f for d in cfg["samples"].values() for f in d["files"]})
    return {"config": cfg_id, "samples": {f: recordings.file_sha256(Path(cfg["samples_dir"]) / f) for f in files}}


def identity(spec):
    """Everything that determines what a render sounds like: settings, the exact bytes of every source and
    kit sample, the renderer code, the external tools and the numeric libraries."""
    from importlib.metadata import version
    return {
        "settings": ratings.spec_core(spec),
        "sources": {k: {"file": v["file"], "sha256": recordings.file_sha256(v["file"])} for k, v in spec["sources"].items()},
        "kit": _kit_identity(spec),
        "code": {"automix.py": recordings.file_sha256(__file__), "renderer": RENDERER_VERSION},
        "tools": tool_identity(),
        "libraries": {p: version(p) for p in ("numpy", "scipy", "soundfile", "librosa")},
    }


def render_id(spec, ident=None):
    """12 hex characters of the SHA-256 of identity(spec). Same inputs, same id; any input changed, new id."""
    return hashlib.sha256(json.dumps(ident or identity(spec), sort_keys=True).encode()).hexdigest()[:12]


# ------------------------------------------------------------------ the render
def render(spec, spec_path=None, listen=False):
    """Render a spec. Returns (run folder, scorecard). listen=True also runs the local listening scorer."""
    out_dir = Path(spec["out_dir"]); work = out_dir / "work"
    ident = identity(spec)
    run_id = render_id(spec, ident)
    final_dir = out_dir / "runs" / run_id
    # A completed run is immutable: same id means the same inputs, so it is returned as it is, never rewritten.
    if final_dir.exists():
        prov = final_dir / "provenance.json"
        if prov.is_file() and json.loads(prov.read_text())["id"] == run_id:
            print(f"already rendered: {final_dir} (inputs unchanged; not rewritten)")
            return final_dir, json.loads((final_dir / "scorecard.json").read_text())
        raise RuntimeError(f"{final_dir} exists but is not a completed render with this id; it was left untouched")
    run_dir = final_dir.with_name(run_id + ".partial")          # everything is written here, then renamed whole
    shutil.rmtree(run_dir, ignore_errors=True)                 # only ever an interrupted render of this same id
    run_dir.mkdir(parents=True)
    beat = 60.0 / spec["bpm"]; bpb = spec.get("beats_per_bar", 4); bar = bpb * beat
    n_bars = spec["bars"]
    N = int(round((n_bars * bar + spec.get("tail_s", 6.0)) * SR))
    rng = np.random.default_rng(spec.get("seed", 5))
    mix_cfg = {**MIX_DEFAULTS, **spec.get("mix", {})}

    def dst(b, bt=0.0):
        return int(round((b * bar + bt * beat) * SR))

    sources = {k: Source(k, v, beat, bpb, work) for k, v in spec["sources"].items()}

    # --- level groups: several stems of one song are scaled together so their balance is kept
    for lv in spec.get("levels", []):
        group = [sources[s] for s in lv["sources"]]
        a, b = group[0].bar(lv["ref_bars"][0]), group[0].bar(lv["ref_bars"][1])
        total = sum((g.audio[a:b] if g.audio.ndim == 2 else np.stack([g.audio[a:b]] * 2, 1)) for g in group)
        k = db2lin(lv["rms_db"] - rms_db(total))
        for g in group:
            g.audio = g.audio * k

    # --- beds
    lanes = {name: np.zeros((N, 2)) for name in LANES}
    bed_by_source = {}
    for bed in spec.get("beds", []):
        L = int(round(bed["bars"] * bar * SR))
        g = bed.get("gain_db", 0.0)
        gain = db2lin(np.linspace(g[0], g[1], L)) if isinstance(g, list) else np.full(L, db2lin(g))
        if bed.get("fade_in_bars"):
            f = int(bed["fade_in_bars"] * bar * SR); gain[:f] *= np.linspace(0, 1, f) ** 1.5
        if bed.get("fade_out_bars"):
            f = int(bed["fade_out_bars"] * bar * SR); gain[-f:] *= np.linspace(1, 0, f)
        if bed.get("stop_last_beats"):              # silence before a drop, so the drop lands
            cut = L - int(bed["stop_last_beats"] * beat * SR); f = int(0.03 * SR)
            gain[cut - f:cut] *= np.linspace(1, 0, f); gain[cut:] = 0.0
        # The cut starts 10 ms BEFORE the bar line and fades in inside that lead-in, so a kick sitting exactly
        # on the downbeat keeps its attack (a fade starting on the bar line swallowed it).
        pre = int(0.010 * SR)
        gain = np.concatenate([np.full(pre, gain[0]), gain])
        for s in ([bed["source"]] if "source" in bed else bed["sources"]):
            src = sources[s]; a = src.bar(bed["from_bar"]) - pre; seg = src.audio[max(a, 0):a + L + pre]
            if a < 0:
                seg = np.concatenate([np.zeros((-a,) + seg.shape[1:]), seg])
            if len(seg) < L + pre:
                seg = np.concatenate([seg, np.zeros((L + pre - len(seg),) + seg.shape[1:])])
            seg = edges(seg, 0.008) * (gain if seg.ndim == 1 else gain[:, None])
            add(lanes[bed["lane"]], seg, dst(bed["at_bar"]) - pre)
            add(bed_by_source.setdefault(s, np.zeros((N, 2))), seg, dst(bed["at_bar"]) - pre)

    # --- vocal: chain on the whole stem, then one clip per slot
    vcfg = {**VOCAL_DEFAULTS, **spec["vocal"]}
    vsrc = sources[vcfg["source"]]
    voc = vsrc.audio if vsrc.audio.ndim == 1 else vsrc.audio.mean(1)
    e = env_db(voc, 3, 200)
    act_thr = np.percentile(e[e > -70], 95) - 30
    voc = voc * db2lin(np.where(e < act_thr, np.clip(e - act_thr, -vcfg["expander_db"], 0), 0.0))       # bleed down between phrases
    for sos in (butter("highpass", vcfg["highpass_hz"]), biquad("peak", 300, 1.0, -2.0), biquad("peak", 3000, 1.0, 1.5),
                biquad("hishelf", 10000, 0.7, vcfg["air_db"])):
        voc = signal.sosfilt(sos, voc)
    ess = signal.sosfiltfilt(butter("bandpass", [5500, 9500]), voc)
    voc = voc - ess * (1 - db2lin(-0.6 * np.clip(env_db(ess, 1, 60) - env_db(voc, 1, 60) + 8.0, 0, 12)))   # de-ess
    e = env_db(voc, 8, 140)
    voc = voc * db2lin(-np.clip(e - np.percentile(e[e > act_thr], 50), 0, None) * (1 - 1 / vcfg["comp_ratio"]))
    lead = np.zeros(N); lead_wet = np.zeros(N); far = np.zeros(N); placed = []       # far: lines heard from a distance (a tease before the feature)
    for slot in vcfg["slots"]:
        # A slot may carry its own lead-in and tail (draft sets them from the space around each line), so a
        # held note keeps its decay and a cut never runs into the next words.
        pb, pa = slot.get("pad_before_s", vcfg["pad_before_s"]), slot.get("pad_after_s", vcfg["pad_after_s"])
        a = vsrc.at(slot["start"] - pb); b = vsrc.at(slot["end"] + pa)
        clip = edges(voc[max(a, 0):b], min(0.05, pb), min(0.6, max(0.25, 0.7 * pa)))
        # offset_beats: where the phrase's first sound sits relative to the bar's downbeat (negative = pickup)
        pos = dst(slot["at_bar"], slot.get("offset_beats", 0.0)) - int(pb * vsrc.ratio * SR)
        if slot.get("distant"):
            add(far, signal.sosfilt(butter("bandpass", [400, 2600]), clip), pos)
        else:
            add(lead, clip, pos)
            add(lead_wet, clip, pos, gain=float(slot.get("wet", 1.0)))
        placed.append({"bar": slot["at_bar"], "kind": "vocal", "start_s": round(pos / SR, 2), "end_s": round((pos + len(clip)) / SR, 2)})

    # --- percussion, effects, ambience from the kit
    perc = np.zeros((N, 2)); perc_rev = np.zeros((N, 2)); amb = np.zeros((N, 2)); fx = {name: np.zeros((N, 2)) for name in LANES}
    kit = None
    if spec.get("kit"):
        kit_cfg = spec["kit"] if isinstance(spec["kit"], dict) else json.loads(Path(spec["kit"]).read_text())
        for name, hz in spec.get("kit_tuning", {}).items():      # tuned samples follow the mix's key, so the spec sets the note
            kit_cfg["samples"][name]["tune_hz"] = hz
        kit = Kit(kit_cfg)
    jit = lambda ms: int(rng.normal(0, ms / 1000 / 2) * SR) if ms else 0
    for p in spec.get("percussion", []):
        takes = kit.takes(p["sample"])
        if p.get("kind") == "roll":                 # a sustained roll that swells, e.g. a shaker into a drop
            n = dst(p["at_bar"] + p["bars"]) - dst(p["at_bar"])
            roll = np.concatenate([takes[0]] * (n // len(takes[0]) + 1))[:n] * (np.linspace(0.1, 1, n) ** 1.6)[:, None]
            add(perc, edges(roll, 0.05, 0.01), dst(p["at_bar"]), p["gain"])
            continue
        for a, b in p["bars"]:
            for bar_i in range(a, b):
                if "bar_mod" in p and bar_i % p["bar_mod"][0] != p["bar_mod"][1]:
                    continue
                for bt, vel in p["beats"]:
                    t = takes[int(rng.integers(len(takes)))]
                    v = vel * (1 + p.get("vel_random", 0.0) * (rng.random() - 0.5))
                    add(perc, t, dst(bar_i, bt) + jit(p.get("jitter_ms", 0)), p["gain"] * v)
                    if p.get("hall"):
                        add(perc_rev, t, dst(bar_i, bt), p["hall"] * vel)
    for ev in spec.get("events", []):
        t = kit.takes(ev["sample"])[0]
        pos = dst(ev["bar"], ev.get("beat", 0.0))
        if ev.get("align") == "peak":               # a crescendo: its loudest moment goes on the bar line
            pk = _swell_peak(t); t = t[: pk + int(0.02 * SR)]; pos -= pk
        add(fx[ev.get("lane", "music")], t, pos, ev["gain"])
    for am in spec.get("ambience", []):
        t = kit.takes(am["sample"])[0]
        if am.get("loop", True):
            t = t * db2lin(am["rms_db"] - rms_db(t))
            for a, b in am["bars"]:
                n = min(dst(b), N) - dst(a)
                add(amb, edges(_loop_to(t, n), am.get("fade_s", 3.0), am.get("fade_s", 3.0)), dst(a))
        else:
            for a in am["at_bars"]:
                add(amb, t, dst(a), am["gain"])

    # --- vocal level: follow the backing so the vocal is intimate in quiet sections and on top in loud ones
    backing = lanes["drums"] + lanes["music"] + lanes["bass"]
    mid_back = signal.sosfilt(butter("bandpass", [150, 8000]), backing.mean(1))
    w = int(2 * bar * SR)
    back_env = 10 * np.log10(signal.fftconvolve(mid_back ** 2, np.ones(w) / w, mode="same").clip(1e-12))
    lead_e = env_db(lead, 5, 200)
    active = lead_e > lead_e.max() - 30
    ref_bars = mix_cfg.get("ride_ref_bars")
    ref = np.median(back_env[dst(ref_bars[0]):dst(ref_bars[1])]) if ref_bars else np.median(back_env[active])
    ref = max(ref, -60.0)
    vgain = db2lin((ref + mix_cfg["vocal_over_bed_db"] - rms_db(lead[active])) + mix_cfg["ride"] * (np.maximum(back_env, -60.0) - ref))
    lead = lead * vgain
    lead_wet = lead_wet * vgain
    far = far * vgain * db2lin(-8.0)                         # a distant line: quiet and narrow dry, mostly hall (below)

    # --- speech (optional): a spoken voice placed line by line, never stretched or pitched. It is levelled
    #     against the backing the same way as the singing, a little louder because speech has to be understood.
    talk = np.zeros(N)
    if spec.get("speech"):
        scfg = {**SPEECH_DEFAULTS, **spec["speech"]}
        # A slot may name its own source, so two speakers can share a mix. Each speaker is treated and levelled
        # on their own, so a quiet recording and a loud one end up equally clear.
        for name in dict.fromkeys(slot.get("source", scfg["source"]) for slot in scfg["slots"]):
            ssrc = sources[name]
            sp = ssrc.audio if ssrc.audio.ndim == 1 else ssrc.audio.mean(1)
            for sos in (butter("highpass", scfg["highpass_hz"]), biquad("peak", 250, 1.0, -2.0), biquad("peak", 3500, 1.0, 1.0)):
                sp = signal.sosfilt(sos, sp)
            e = env_db(sp, 5, 120)
            sp = sp * db2lin(-np.clip(e - np.percentile(e[e > e.max() - 40], 50), 0, None) * (1 - 1 / scfg["comp_ratio"]))
            one = np.zeros(N)
            for slot in scfg["slots"]:
                if slot.get("source", scfg["source"]) != name:
                    continue
                pb = slot.get("pad_before_s", scfg["pad_before_s"])
                pa = slot.get("pad_after_s", scfg["pad_after_s"])
                a = ssrc.at(slot["start"] - pb); b = ssrc.at(slot["end"] + pa)
                clip = edges(sp[max(a, 0):b], min(0.03, pb), min(0.2, max(0.015, 0.8 * pa)))
                pos = dst(slot["at_bar"], slot.get("offset_beats", 0.0)) - int(pb * ssrc.ratio * SR)
                add(one, clip, pos)
                placed.append({"bar": slot["at_bar"], "kind": "speech", "source": name,
                               "start_s": round(pos / SR, 2), "end_s": round((pos + len(clip)) / SR, 2)})
            te = env_db(one, 5, 200); t_active = te > te.max() - 30
            talk += one * db2lin((ref + scfg["over_bed_db"] - rms_db(one[t_active])) + mix_cfg["ride"] * (np.maximum(back_env, -60.0) - ref))

    # --- space: one long dark hall + beat-synced echo with throws on phrase ends
    rt = mix_cfg["hall_rt_s"]; ir_len = int((rt + 0.7) * SR); ti = np.arange(ir_len) / SR
    lo = signal.sosfilt(butter("bandpass", [250, 2200]), rng.standard_normal((ir_len, 2)), axis=0) * np.exp(-6.91 * ti / rt)[:, None]
    hi = signal.sosfilt(butter("bandpass", [2200, 7000]), rng.standard_normal((ir_len, 2)), axis=0) * np.exp(-6.91 * ti / (rt / 2))[:, None]
    hall = np.vstack([np.zeros((int(0.06 * SR), 2)), lo + 0.7 * hi]); hall /= np.sqrt((hall ** 2).sum(0))

    def reverb(x):
        x = x if x.ndim == 2 else np.stack([x, x], 1)
        return np.stack([signal.fftconvolve(x[:, c], hall[:, c])[:N] for c in range(2)], 1)

    send = np.full(N, db2lin(-12.0))
    for p in placed:                                # the last 0.45 s of every phrase is thrown into the echo
        i1 = int(p["end_s"] * SR) - int(0.25 * SR); send[max(i1 - int(0.45 * SR), 0):i1] = 1.0
    send = signal.sosfiltfilt(butter("lowpass", 20, 1), send)
    dl_in = signal.sosfilt(butter("bandpass", [400, 3000]), (lead_wet + far + 0.55 * talk) * send)
    q = int(round(mix_cfg["delay_beats"] * beat * SR)); dly = np.zeros((N, 2))
    for tap in range(1, 8):
        g = mix_cfg["delay_feedback"] ** (tap - 1)
        if tap * q >= N:
            break
        dly[tap * q:, tap % 2] += g * dl_in[: N - tap * q]
        dly[tap * q:, (tap + 1) % 2] += 0.3 * g * dl_in[: N - tap * q]
    dly = signal.sosfilt(butter("lowpass", 3500), dly, axis=0) * db2lin(mix_cfg["delay_db"])
    vwet = reverb(lead_wet + 3.0 * far + 0.45 * talk + 0.6 * dly.mean(1))      # speech gets less hall so the words stay clear
    vwet *= db2lin(rms_db(lead[active]) + mix_cfg["hall_db"] - rms_db(reverb(lead)[active]))
    throw = np.zeros((N, 2))
    for end in spec.get("hall_throws", []):         # last bar before `end` rings into the hall
        n = dst(end) - dst(end - 1)
        throw[dst(end - 1):dst(end)] = (lanes["music"] + lanes["drums"])[dst(end - 1):dst(end)] * (np.linspace(0, 1, n) ** 2)[:, None]
    bus_in = perc_rev + 0.6 * amb + 0.5 * throw + sum(amt * bed_by_source[s] for s, amt in mix_cfg["bed_hall_send"].items() if s in bed_by_source)
    mwet = reverb(bus_in) * db2lin(mix_cfg["hall_bus_db"]) if np.any(bus_in) else np.zeros((N, 2))

    # --- lanes, bus glue, soft clip, loudness, limiter
    tail = np.clip((N - np.arange(N)) / (min(3.0, spec.get("tail_s", 6.0) / 2) * SR), 0, 1)[:, None]
    voice = lead + far + talk
    out = {"vocals": (np.stack([voice, voice], 1) + vwet + dly + fx["vocals"]) * tail,
           "drums": (lanes["drums"] + perc + fx["drums"]) * tail,
           "music": (lanes["music"] + fx["music"] + amb + mwet) * tail,
           "bass": (lanes["bass"] + fx["bass"]) * tail}
    mix = sum(out.values())
    e = env_db(mix, 30, 250)
    g_thr = np.percentile(e[e > -50], 85) - 3.0
    bus = db2lin(-np.clip(e - g_thr, 0, None) * (1 - 1 / mix_cfg["glue_ratio"]))[:, None]
    premix = mix * bus
    pk = np.percentile(np.abs(premix), 99.995)
    premix = soft_clip(premix / pk, mix_cfg["clip_knee"], 1.0) * pk
    pre = run_dir / "_premaster.wav"
    sf.write(pre, premix, SR, subtype="FLOAT")
    mix_wav = run_dir / "mix.wav"
    target = spec["target_lufs"]
    gain = target - scorecard.loudness(pre)["lufs"]
    for _ in range(6):                              # the limiter shaves peaks, so nudge the gain until loudness lands
        ff(["-i", pre, "-af", f"volume={gain:.2f}dB,aresample=192000,alimiter=limit=-1.8dB:attack=5:release=80:level=disabled:latency=1,aresample={SR}",
            "-ar", SR, "-c:a", "pcm_s24le", mix_wav])
        got = scorecard.loudness(mix_wav)["lufs"]
        if abs(got - target) < 0.25:
            break
        gain += target - got
    pre.unlink()
    for name, lane in out.items():                  # lanes are pre-limiter, 32-bit float so nothing clips
        sf.write(run_dir / f"lane-{name}.wav", lane * bus * db2lin(gain), SR, subtype="FLOAT")
    ff(["-i", mix_wav, "-c:a", "libmp3lame", "-b:a", "320k", run_dir / "mix.mp3"])

    # --- source preflight: does each gridded source really hold one constant grid?
    preflight = {}
    for name, s in spec["sources"].items():
        if "check_grid" in s:
            x, sr = librosa.load(s["file"], sr=22050, mono=True, offset=s["check_grid"][0], duration=s["check_grid"][1] - s["check_grid"][0])
            drift = scorecard.grid_drift(x, sr, s["beat_s"], s["offset_s"] - s["check_grid"][0], 0.0, len(x) / sr)
            clear = [d for d in drift if d["on_beat"] > 1.15 * d["off_beat"]]
            preflight[name] = {"max_drift_ms": max((abs(d["best_shift_ms"]) for d in clear), default=0.0), "windows": len(clear)}

    sections = [{"name": s["name"], "kind": s["kind"], "start_s": round(s["bars"][0] * bar, 3), "end_s": round(s["bars"][1] * bar, 3)}
                for s in spec.get("sections", [])]
    (run_dir / "spec.json").write_text(json.dumps(spec, indent=1))
    (run_dir / "render_info.json").write_text(json.dumps({"id": run_id, "beat_s": beat, "bar_s": bar, "placed": placed,
                                                          "sections": sections, "preflight": preflight, "gain_db": round(float(gain), 2)}, indent=1))
    card = scorecard.score_run(run_dir)
    notes = spec.get("notes") or {}
    (run_dir / "provenance.json").write_text(json.dumps({
        "id": run_id, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "parent": notes.get("parent_run") or notes.get("base") if isinstance(notes, dict) else None,
        "spec_file": str(spec_path) if spec_path else None,
        "outputs": {p.name: recordings.file_sha256(p) for p in sorted(run_dir.iterdir()) if p.suffix in (".wav", ".mp3")},
        "identity": ident,
        "note": "Technical provenance only. Listening approval is recorded separately (ratings.jsonl / feedback).",
    }, indent=1))                                               # written last: its presence marks a completed run
    os.rename(run_dir, final_dir)
    run_dir = final_dir
    # Log the run before anything optional happens, so a render is never lost to a later failure.
    log = out_dir / "ratings.jsonl"
    ratings.record_run(log, spec, card["passed"], change=spec.get("notes"), run_id=run_id)
    if listen:
        heard = _listen(run_dir)
        if heard:
            ratings.record_run(log, spec, card["passed"], change=spec.get("notes"), listen=heard, run_id=run_id)
    return run_dir, card


LISTEN_CMD = [sys.executable, str(Path(__file__).with_name("automix_listen.py")), "--run"]


def _listen(run_dir):
    """Local listening scores for a run (advisory only), or None if the scorer is missing or fails.

    It runs in its own process: the model once took the whole render process down with it (out of memory,
    no error message), and a scorer that is only advisory must never be able to lose a render."""
    try:
        done = subprocess.run(LISTEN_CMD + [str(run_dir)], capture_output=True, text=True, timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"listening scorer skipped: {e}")
        return None
    out = Path(run_dir) / "listen.json"
    if done.returncode != 0 or not out.exists():
        print(f"listening scorer skipped (exit {done.returncode}): {done.stderr.strip().splitlines()[-1] if done.stderr.strip() else 'no output'}")
        return None
    r = json.loads(out.read_text())
    return {k: round(r[k], 2) for k in ("PQ", "PC", "CE", "CU")}


# ------------------------------------------------------------------ command line
def safe_console(stream):
    """Song and video file names often hold characters the Windows console encoding lacks (e.g. a full-width bar).
    Print "?" for those instead of crashing halfway through a command."""
    stream.reconfigure(errors="replace")


def main(argv):
    safe_console(sys.stdout)
    cmd = argv[0] if argv else ""
    if cmd == "render":
        spec = json.loads(Path(argv[1]).read_text())
        run_dir, card = render(spec, argv[1], listen="--no-listen" not in argv)
        print(scorecard.format_card(card)); print("run:", run_dir, "\nid:", run_dir.name)
        heard = ratings.history(Path(spec["out_dir"]) / "ratings.jsonl")[run_dir.name]["listen"]
        if heard:
            print("listening scorer (advisory, 1-10):", heard)
        return 0 if card["passed"] else 1
    if cmd == "draft":                               # three songs in, a spec out (analysis is cached, so re-running resumes)
        import automix_draft
        opt = lambda flag: argv[argv.index(flag) + 1] if flag in argv else None
        if len(argv) < 4 or not opt("--out"):
            print("usage: automix.py draft <vocal song> <bed song> <drop song> --out <folder> [--vocal-stem <wav>] [--skip <s,s,...>] [--allow-clash '<reason>'] [--render]")
            return 2
        # Before any analysis or separation: was this relationship between songs already rejected by ear?
        import feedback
        gate = feedback.pairing_gate(recordings.default_db(), [argv[1], argv[2], argv[3]], revisit=opt("--revisit"))
        for h in gate["rejected"]:
            print(f"REJECTED BEFORE ({h['job']} {h['run_id'] or ''}): {h['who']}: {h['wording']}")
        if not gate["ok"]:
            print("refusing to draft a rejected pairing. Choose other songs, or say what is materially different: "
                  "--revisit \"<what changes in the musical relationship>\"")
            return 3
        skip = [float(x) for x in opt("--skip").split(",")] if opt("--skip") else []
        skip_speech = [float(x) for x in opt("--skip-speech").split(",")] if opt("--skip-speech") else []
        try:
            spec = automix_draft.draft(argv[1], argv[2], argv[3], opt("--out"), vocal_stem=opt("--vocal-stem"), exclude=skip,
                                   speech=opt("--speech"), exclude_speech=skip_speech, speech2=opt("--speech2"),
                                   vocal_pins=automix_draft.parse_pins(opt("--vocal-lines")) if opt("--vocal-lines") else None,
                                   speech_pins=automix_draft.parse_pins(opt("--speech-lines")) if opt("--speech-lines") else None,
                                   speech2_pins=automix_draft.parse_pins(opt("--speech2-lines")) if opt("--speech2-lines") else None,
                                   separate_speech=[t for t, f in (("speech", "--separate-speech"), ("speech2", "--separate-speech2")) if f in argv],
                                   hooks=[float(x) for x in opt("--hooks").split(",")] if opt("--hooks") else None,
                                   allow_clash=opt("--allow-clash"))
        except automix_draft.HarmonyClash as e:       # the key matched, the chords under the voice did not
            print(f"refusing this draft: {e}")
            return 3
        if gate["rejected"]:                         # keep the stated reason with the spec (notes do not change the sound)
            spec.setdefault("notes", {})["revisit"] = {"reason": gate["revisit"], "rejected_before": [h["artifact"] for h in gate["rejected"]]}
            (Path(opt("--out")) / "spec.json").write_text(json.dumps(spec, indent=1))
        print(automix_draft.describe(spec)); print("wrote", Path(opt("--out")) / "spec.json")
        if "--render" not in argv:
            return 0
        run_dir, card = render(spec, listen="--no-listen" not in argv)
        print(scorecard.format_card(card)); print("run:", run_dir, "\nid:", run_dir.name)
        return 0 if card["passed"] else 1
    if cmd == "words":                               # transcribe voices so lines can be placed by what they say
        import automix_words
        # Recordings stay on this PC unless uploading is asked for by name. Any other flag stops the command: a
        # mistyped flag must never turn into a file name and fall through to the upload.
        upload = "--upload" in argv
        flags = [a for a in argv[2:] if a.startswith("-") and a not in ("--upload", "--local")]
        files = [a for a in argv[2:] if not a.startswith("-")]
        if len(argv) < 3 or not files or flags:
            print((f"unknown option(s): {' '.join(flags)}\n" if flags else "")
                  + "usage: automix.py words <out_dir> <audio file> [...] [--upload]\n"
                  "  default: faster-whisper on this PC, nothing uploaded; --upload: ElevenLabs Scribe (sends the audio)")
            return 2
        if upload:
            print(f"uploading {len(files)} file(s) to ElevenLabs Scribe")
        for f in files:
            out = (automix_words.transcribe if upload else automix_words.transcribe_local)(f, Path(argv[1]) / "words")
            lines = automix_words.sentences(json.loads(out.read_text(encoding="utf-8")))
            print(f"\n{Path(f).name}: {len(lines)} lines")
            for l in lines:
                print(f"  {l['start']:7.2f}-{l['end']:7.2f}  {l['text']}")
        return 0
    if cmd == "listen":                              # score a run that was rendered without the scorer
        out_dir, run_id = Path(argv[1]), argv[2]
        log = out_dir / "ratings.jsonl"; h = ratings.history(log)[run_id]
        heard = _listen(out_dir / "runs" / run_id)
        ratings.record_run(log, h["spec"], h["passed"], change=h["change"], listen=heard, run_id=run_id)
        print(run_id, "listening scorer (advisory, 1-10):", heard)
        return 0
    if cmd == "calibrate":                           # how often does the scorer prefer what Pete preferred?
        import automix_listen
        log = Path(argv[1]) / "ratings.jsonl"; h = ratings.history(log)
        pairs = [(a, b) for a, b in ratings.rated_pairs(log) if h[a]["listen"] and h[b]["listen"]]
        if not pairs:
            print("no pairs yet: needs two renders with different ratings, both scored by the listening scorer")
            return 1
        for axis, r in automix_listen.agreement({k: v["listen"] for k, v in h.items() if v["listen"]}, pairs).items():
            print(f"{axis}: agrees with your ratings on {r['agree']} of {r['of']} pairs" + (f"; disagrees on {r['misses']}" if r["misses"] else ""))
        return 0
    if cmd == "score":
        card = scorecard.score_run(argv[1]); print(scorecard.format_card(card))
        return 0 if card["passed"] else 1
    if cmd == "rate":
        # Also copied into the catalog feedback table so the draft gate and blocked_runs see it.
        n = ratings.rate(Path(argv[1]) / "ratings.jsonl", argv[2], int(argv[3]), argv[4] if len(argv) > 4 else "",
                         db=recordings.default_db())
        print("rated", argv[2], argv[3], f"(catalog: {n} new feedback row{'s' if n != 1 else ''})")
        return 0
    if cmd == "history":
        for k, v in sorted(ratings.history(Path(argv[1]) / "ratings.jsonl").items(), key=lambda kv: kv[1]["order"]):
            print(k, "passed" if v["passed"] else "FAILED", "score", v["score"], "| scorer", v["listen"], "|", "; ".join(v["notes"]))
        return 0
    if cmd == "next":
        import feedback
        log = Path(argv[1]) / "ratings.jsonl"
        blocked = feedback.blocked_runs(recordings.default_db(), list(ratings.history(log)))
        out = ratings.next_variant(log, blocked=blocked)
        for rid, score, note in ratings.open_notes(log):
            print(f"note on {rid} (score {score}): {note}")
        for rid, why in blocked.items():
            print(f"not a base for numeric tuning: {rid}: {why}")
        if out is None:
            print("nothing to propose: rate a passing render first, every one-step variant has been tried, or the "
                  "listening feedback calls for a structural revision (see above)")
            return 1
        spec, change = out
        spec["notes"] = {**change, "parent_run": change["base"]}
        print(f"next: {change['param']} {change['from']} -> {change['to']}  (base {change['base']}; {change['reason']})")
        if "--write" in argv:
            Path(argv[argv.index("--write") + 1]).write_text(json.dumps(spec, indent=1)); print("wrote", argv[argv.index("--write") + 1])
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
