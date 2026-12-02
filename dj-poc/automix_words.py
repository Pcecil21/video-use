"""Words for automix: what is actually said or sung, with times, so lines are placed by meaning.

Until this existed, draft cut and placed voices by pauses and loudness alone. On the first speech song that
produced a "chorus" that ran into the next verse, a build line cut mid-phrase, and a "closing line" that was
2.6 s of words followed by 8 s of no speech. None of that is visible in a level meter.

What this module does:
  - `transcribe` sends ONE audio file to ElevenLabs Scribe through the project's helpers/transcribe.py and
    caches the result. This uploads the audio, so it only runs when asked for (`automix.py words ...`).
  - `transcribe_local` does the same on this PC with faster-whisper (`automix.py words --local`); nothing leaves
    the machine. Sung words are less reliable than speech, so every word keeps its probability.
  - `sentences` turns word timings into lines (split at sentence punctuation and at pauses).
  - `lyric_sheet` writes every line of every voice with its time, next to where the draft placed things.

What it does not do: decide which words belong where. That is a producer's judgement (see AUTOMIX.md ->
Producer pass). The sheet is what the producer reads; `--vocal-lines`, `--speech-lines` and `--hooks` are how
the decision is given back to draft.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def sentences(payload, pause_s=0.8):
    """Lines from a Scribe transcript: a line ends at . ? ! or before a pause longer than `pause_s`."""
    words = [w for w in payload.get("words", []) if w.get("type", "word") == "word"]
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        if w["text"].rstrip().endswith((".", "?", "!")) or nxt is None or nxt["start"] - w["end"] > pause_s:
            out.append({"start": round(cur[0]["start"], 2), "end": round(cur[-1]["end"], 2), "text": " ".join(x["text"] for x in cur)})
            cur = []
    return out


def load_lines(words_dir, *candidates):
    """Lines for a voice, looked up by the file stem of any of `candidates` (a separated stem and the original
    recording share one timeline, so either name will do). None when that voice has not been transcribed."""
    for c in candidates:
        if c is None:
            continue
        f = Path(words_dir) / "transcripts" / f"{Path(c).stem}.json"
        if f.exists():
            return sentences(json.loads(f.read_text(encoding="utf-8")))
    return None


def text_for(lines, start, end):
    """The words inside a time span: every line that lies mostly within it."""
    if not lines:
        return ""
    hit = [l for l in lines if min(l["end"], end) - max(l["start"], start) >= 0.5 * (l["end"] - l["start"])]
    return " ".join(l["text"] for l in hit)


def neighbours(lines, start, end):
    """(gap before, gap after) in seconds between a span and the nearest words outside it."""
    before = max((l["end"] for l in lines if l["end"] <= start + 0.05), default=None)
    after = min((l["start"] for l in lines if l["start"] >= end - 0.05), default=None)
    return (9.0 if before is None else start - before), (9.0 if after is None else after - end)


def transcribe(path, words_dir, language="en"):
    """Transcribe one file with ElevenLabs Scribe (uploads the audio). Cached: a second call is free."""
    words_dir = Path(words_dir); words_dir.mkdir(parents=True, exist_ok=True)
    py = REPO / ".venv" / "Scripts" / "python.exe"
    cmd = [str(py if py.exists() else sys.executable), str(REPO / "helpers" / "transcribe.py"), str(path),
           "--edit-dir", str(words_dir), "--language", language]
    subprocess.run(cmd, check=True)
    return words_dir / "transcripts" / f"{Path(path).stem}.json"


# The whisper-writer environment holds faster-whisper 1.2.1; the medium model Pete approved is on D:.
WHISPER_PY = Path(os.environ.get("DJ_WHISPER_PYTHON", r"C:\Users\pceci\Tools\whisper-writer\venv\Scripts\python.exe"))


def transcribe_local(path, words_dir, language="en", model="medium"):
    """Transcribe one file on this PC with faster-whisper (nothing is uploaded). Writes the same transcript shape
    `sentences` reads, with a probability per word and the audio duration. Cached: a second call is free."""
    out = Path(words_dir) / "transcripts" / f"{Path(path).stem}.json"
    if out.is_file():
        return out
    if not WHISPER_PY.is_file():
        raise FileNotFoundError(f"faster-whisper environment not found at {WHISPER_PY} (set DJ_WHISPER_PYTHON)")
    subprocess.run([str(WHISPER_PY), str(Path(__file__).with_name("fw_transcribe.py")), str(path), str(out),
                    "--model", model, "--language", language], check=True)
    return out


def lyric_sheet(spec, lines_by_source):
    """Markdown: what the draft placed (with the words), then every line of every voice with its time."""
    bar = 4 * 60.0 / spec["bpm"]
    out = [f"# Lyric sheet: {spec['name']}", "",
           "Times on the left of a line are seconds in that voice's own file. Pin a line with `start-end@bar` (starts on that bar),",
           "`start-end<bar` (ends half a second before that bar), and add `~` for a distant, quiet version.", "",
           "## Sections", ""]
    out += [f"- {s['name']}: bars {s['bars'][0]}-{s['bars'][1]} ({s['bars'][0] * bar:.0f}-{s['bars'][1] * bar:.0f} s)" for s in spec["sections"]]
    placed = [("vox", s) for s in spec["vocal"]["slots"]] + [(s.get("source", "speech"), s) for s in spec.get("speech", {}).get("slots", [])]
    out += ["", "## Placed", "", "| Mix time | Bar | Voice | Words |", "|---|---|---|---|"]
    for src, s in sorted(placed, key=lambda x: (x[1]["at_bar"], x[1].get("offset_beats", 0))):
        t = s["at_bar"] * bar + s.get("offset_beats", 0) * bar / 4
        words = text_for(lines_by_source.get(src), s["start"], s["end"]) or f"(not transcribed: {s['start']}-{s['end']} s)"
        out.append(f"| {int(t // 60)}:{t % 60:04.1f} | {s['at_bar']} | {src}{' (distant)' if s.get('distant') else ''} | {words} |")
    for src, lines in lines_by_source.items():
        if lines:
            out += ["", f"## All lines: {src}", ""] + [f"- {l['start']:.2f}-{l['end']:.2f}  {l['text']}" for l in lines]
    return "\n".join(out) + "\n"
