---
name: score-video
description: Score a locked video from a local folder of untagged recordings. Use for spotting picture with Gemini, finding musical excerpts, editing several tracks to sync points, revising cues, and delivering a music master and editable DaVinci Resolve timeline.
---

# Score a locked picture

Deliver a music-only score, a listening copy with production audio, and editable cue media. Keep the picture locked. Distinguish what happens onscreen from what the audience should feel.

Use the Windows launcher `score.ps1` beside this file. Resolve paths against the skill directory (`${CLAUDE_SKILL_DIR}` in Claude Code) and pass paths as separate arguments. In this repository the launcher is `.claude/skills/score-video/score.ps1`. Run `doctor` for dependency and key-presence checks. For first setup run `setup.ps1` in that directory. Python 3.12, FFmpeg with libx264 and the rubberband audio filter, and the initial model downloads are required. A CPU is sufficient.

## Establish the job

Use a locked reference, the user's intended music folder (on this PC the usual folder is `D:\Music`), and a new job directory outside that library. Choose a new delivery folder for each revision. Prefer a dialogue/effects export aligned to the first picture frame when the reference already contains temp music. Use `--fps 30000/1001` or the editor's actual timeline rate for VFR material. Supply `--start-tc '01:00:00;00'` only when that is the intended timeline timecode. The semicolon denotes drop frame.

Gemini receives a picture proxy and its guide soundtrack. Authorize the footage and Gemini usage within the user's request. The key belongs in the Windows environment as `GEMINI_API_KEY`. Never print it. Indexing the music and rendering existing decisions run locally. Suno is a separate option for a missing passage.

Set the PowerShell variables below to the actual job paths. These example commands run from the project root.

```powershell
$scorer = '.\.claude\skills\score-video\score.ps1'
& $scorer estimate --picture $picture
& $scorer index --library $library
& $scorer spot --picture $picture --job $job --brief $brief
& $scorer plan --job $job --library $library
& $scorer render --job $job --out $delivery
```

For an unattended first pass, `score --picture $picture --library $library --job $job --out $delivery --brief $brief` runs all four stages. Check each command's exit status before using its artifacts. Individual jobs cache picture evidence and Gemini responses. Libraries share a content-addressed SQLite database under local application data. Select another database with `--db` for `index`, `plan` and `score`.

## Make the editorial decisions

When replacing an existing score with different songs, identify the guide recordings from its cue sheet, source files or audio matches. Include any recordings used in the previous delivery. Exclude those songs before ranking candidates, and check the originating songs for instrumental stems, alternate encodes and remixes. Compare the delivered cue sheet with the original and flag any uncertain match. See [Editing and Resolve delivery](references/editing.md) for the exclusion field.

1. Read `spotting.json` and `local-evidence.json`. Group cues by dramatic function. Mark the opening, dialogue or effects to expose, the important hit and the intended ending. Carry music over incidental cuts. Treat model timestamps, key, mood, voice and loop labels as estimates.
2. Inspect doubtful moments. `strip --job $job --start 12.1 --end 12.5 --out $png` samples local frames. `detail` with the same job and time range requests a separately priced higher-FPS Gemini reading of up to 30 seconds. Keep an uncertain action as a time window. Verified events or editor marks may be hard hits. A music hit can lead or trail the event.
3. Read `score-plan.json`. Check the source ranges, incoming and outgoing phrases, alternative recording and protected dialogue. Each hard hit names its musical action. An `attack` uses a source accent. A `music_out` ends the outgoing cue on the first frame of deliberate silence. The planner compares complete sequences and searches clips within recordings. A one-recording result or uncovered required passage is a draft. State the specific gap. When appropriate propose the pulse, duration, character and tail of an optional Suno insert.
4. Render and inspect `verification.json`, `cues.csv` and the movie. Check `hard_hit_checks` for accent timing, `music_out_checks` for stops in the exported master, and `join_checks` for bass cancellation or reinforcement. For a flagged overlap, try a shorter release or a different passage and render a new revision. Audition joins with the guide sound when listening is available. Offer exact timecodes for subjective review. Report a successful Resolve import only after checking it in Resolve.

For cue locks, changing timing and relinking media, read [Editing and Resolve delivery](references/editing.md). A cheaper cached revision often requires only `plan` and `render`.
