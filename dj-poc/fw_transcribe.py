"""Local transcription with faster-whisper, written in the transcript format automix already reads.

Runs under the whisper-writer environment (Python 3.11 with faster-whisper 1.2.1), not the DJ environment, so
automix calls it as a subprocess (automix_words.transcribe_local). Nothing is uploaded. The model files are the
ones Pete approved downloading to D:\\Models\\faster-whisper; `local_files_only` keeps this from fetching anything.

Sung words are transcribed less reliably than speech: each word keeps its probability so the line checks can
say how far to trust them.

Usage: <whisper python> fw_transcribe.py <audio> <out.json> [--model medium] [--language en] [--models-dir D:/Models/faster-whisper]
"""
import json
import os
import sys
from pathlib import Path


def to_transcript(segments, duration, language, model, source):
    """faster-whisper segments (with word timestamps) -> {"words": [{type, text, start, end, probability}], ...}."""
    words = [{"type": "word", "text": w.word.strip(), "start": round(float(w.start), 3), "end": round(float(w.end), 3),
              "probability": round(float(w.probability), 4)}
             for seg in segments for w in (seg.words or []) if w.word.strip()]
    return {"engine": f"faster-whisper {model} int8 cpu (local)", "language": language, "source": str(source),
            "audio_duration_secs": round(float(duration), 3), "words": words}


def main(argv):
    if argv == ["--activity-batch"]:
        # Validate sentence tails even when the backing music continues between spoken words.
        from faster_whisper.audio import decode_audio
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        options = VadOptions(threshold=0.5, min_speech_duration_ms=100, min_silence_duration_ms=140,
                             speech_pad_ms=0)
        out = {}
        for rid, file in json.load(sys.stdin).items():
            audio = decode_audio(file, sampling_rate=16000)
            spans = get_speech_timestamps(audio, options)
            out[rid] = [[s["start"] / 16000, s["end"] / 16000] for s in spans]
        json.dump(out, sys.stdout)
        return 0
    from faster_whisper import WhisperModel           # only in the whisper-writer environment

    audio, out = argv[0], Path(argv[1])
    opt = lambda f, d: argv[argv.index(f) + 1] if f in argv else d  # noqa: E731
    model_name, language = opt("--model", "medium"), opt("--language", "en")
    models_dir = opt("--models-dir", os.environ.get("DJ_WHISPER_MODELS", "D:/Models/faster-whisper"))
    model = WhisperModel(model_name, device="cpu", compute_type="int8", download_root=models_dir, local_files_only=True)
    segments, info = model.transcribe(audio, language=language, word_timestamps=True)
    payload = to_transcript(list(segments), info.duration, language, model_name, audio)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".partial")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, out)
    print(f"{len(payload['words'])} words, {payload['audio_duration_secs']} s -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
