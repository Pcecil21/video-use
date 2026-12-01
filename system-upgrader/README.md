# Video System Upgrader — Project Workspace

Local workspace for the `video-system-upgrader` Claude Code skill. The skill lives at
`~/.claude/skills/video-system-upgrader/`; this folder stores the inputs, transcripts, and
analyses the skill produces so the system stays inspectable and reusable.

## What goes where

| Folder | Contents |
|--------|----------|
| `inputs/` | Manual-transcript pastes (see `intake-template.md`) when automated ingestion fails |
| `outputs/` | Transcripts written by `ingest_video.py` (raw video text — kept out of the Obsidian vault) |
| `examples/` | Sample runs and test cases |

Finished **analyses** do not land here — they go to the Obsidian vault at
`second-brain\AI Research\01 Processed Research\`. Only raw transcripts stay in `outputs/`,
which keeps possibly-PII-bearing video text out of the git-tracked vault.

## Dependencies

Dependencies are **tiered to the ingestion path** — you do not need the heavy stack to use the
common (caption) path.

| Tier | Tool | Needed for | Install |
|------|------|-----------|---------|
| Hard | `yt-dlp` | captions/subtitles (covers most YouTube) — pure Python | `py -m pip install yt-dlp` |
| Optional | `faster-whisper` | local transcription when captions are absent | `py -m pip install faster-whisper` |
| Optional | FFmpeg | audio extraction for the Whisper fallback | `winget install --id Gyan.FFmpeg -e --source winget` |
| (if missing) | Python 3.12 | runtime | `winget install --id Python.Python.3.12 -e --source winget` |

The skill **lazy-imports** `faster-whisper` and only shells FFmpeg on the audio fallback, so a
caption-only setup works with just `yt-dlp`. If the audio fallback is needed and the extras are
absent, the script fails loudly with an install hint.

### Heavy-stack install — open choice

For the optional `faster-whisper` + FFmpeg stack, pick one (decision-council, 2026-06-14):

- **Pinned global** (matches the project convention, simplest): `py -m pip install faster-whisper==<pin>`
  — pin the version; avoid `pip install -U`, which can bump shared transitive deps used by other
  script-skills (`whoop-integration`, etc.).
- **Project venv** (isolated): create `.venv` here and have the skill invoke
  `.venv\Scripts\python.exe` by fixed path.

`faster-whisper` downloads model weights from Hugging Face on first use (cached under
`%USERPROFILE%\.cache\huggingface\hub`).

## Usage

Run the skill in Claude Code:

```text
/video-system-upgrader

Ingest this URL automatically. Do not ask me for a transcript unless automated ingestion fails.

URL:
https://www.youtube.com/watch?v=...

Map it to the most relevant parts of my system.
```

For X/Twitter, add a browser for cookies (Firefox is the most reliable on Windows):

```text
... Use browser cookies only if needed.
URL: https://x.com/...
```

Manual script run:

```powershell
# `py` resolves to the interpreter where yt-dlp is installed (3.14 on this machine).
py "$env:USERPROFILE\.claude\skills\video-system-upgrader\scripts\ingest_video.py" "<url>"
py "$env:USERPROFILE\.claude\skills\video-system-upgrader\scripts\ingest_video.py" "<x-url>" --browser firefox
```

## Operating rule

Every video worth saving must produce one of four outcomes: **adopt now, test soon, park for
later, or skip.** The system forces the decision — videos do not become passive notes.
