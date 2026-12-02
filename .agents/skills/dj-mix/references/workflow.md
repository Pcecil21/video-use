# Plan and render a DJ job

The PowerShell examples run from the repository root. Each plan uses a fresh job directory. Each render or audition uses a fresh output subdirectory. Use paths outside the source folder for jobs, especially when the source is a whole library.

~~~powershell
$dj = '.\.agents\skills\dj-mix\scripts\dj.ps1'
& $dj plan --mode club --job 'C:\DJ\club-01' --duration 30m --bpm 124 --transition-bars 16 --peak-fraction 0.8 'C:\Music\Techno'
& $dj render --plan 'C:\DJ\club-01\mix-plan.json' --out 'C:\DJ\club-01\audio'
~~~

Read the Markdown plan before rendering. The JSON stores the source hashes, source and destination cue times, optional timing anchors, pitch, level, fades, and bass handoffs. For editorial revisions, use a new job with changed options or copy and edit the JSON, then render it to a new folder. Source and timeline times are in seconds. Timing maps use pairs of clip-relative source and destination seconds. On the pinned Windows build, mapped cues use Rubber Band R2 for closer timing anchor alignment. Constant-ratio and pitch edits use R3. Source hashes protect the plan against changed recordings. Render reports show achieved loudness, true peak, effective pitch changes and timing maps, and caveats carried forward from planning.

## Modes

- **Club.** Pass two or more files or a folder. The planner finds sections with compatible local chords, estimates beat and downbeat alignment, and blends across an achievable number of whole bars. The requested blend length is an upper bound. It uses a short handoff if a compatible, reliable overlap is unavailable. Set `--keep-order` to preserve file order or `--peak-fraction` to choose where the energy should peak. Provide enough source material for the requested duration after overlaps or opt into `--allow-repeat`.
- **Open format.** Use `--mode open-format`. The planner can change the master tempo between records. A supported half/double-time relationship can retain an aligned overlap. Wider gaps and weak grids use short fades or downbeat cuts. A skilled DJ can refine these with custom transition audio, phrasing, or an echo exit in the edit. Use explicit order when the requested sequence matters.
- **Remix.** Pass one song. The planner rearranges whole-bar passages into an intro, featured phrase, breakdown and reprise when the grid allows. Add `--add-beat --style house` to replace the separated drum layer with original percussion. When separation detects an unusable component, the plan says when it retains the original mix underneath the extra drums. Use phrase labels in the annotations to guide hook selection.
- **Mashup.** Pass two full songs in vocal-source, backing-source order. The local separator processes only the requested roles. If you already have stems, pass both `--vocals` and `--instrumental` instead. `--vocal-in` and `--backing-in` choose source cue seconds. `--vocal-offset` sets the timeline delay of the vocal relative to the backing. Audition around the first overlap before rendering the full arrangement. Use `--preserve-key` to forbid retuning.
- **Beat.** Choose `--style house`, `techno`, `trance`, or `open-format`, plus optional `--bpm`, `--key`, `--bars`, `--loop-bars`, and `--seed`. The engine synthesizes an original palette and renders the arrangement plus an exact-bar loop and aligned stems. For a vocal-based original, supply `--vocals` and place it with `--vocal-offset`. Use `--vocal-build` to introduce it with a one-bar sequence of progressively shorter chops.

~~~powershell
& $dj plan --mode mashup --vocals 'C:\DJ\Lead vocal.wav' --instrumental 'C:\DJ\Backing.wav' --bpm 124 --duration 60 --job 'C:\DJ\mashup-01'
& $dj preview --plan 'C:\DJ\mashup-01\mix-plan.json' --at 8 --length 22 --out 'C:\DJ\mashup-01\audition'
& $dj plan --mode beat --style house --bpm 124 --key 'A minor' --bars 48 --loop-bars 8 --job 'C:\DJ\house-01'
~~~

The written plan explains inferred compatibility and rejected joins. If a requested duration, role, tempo shift, or meter makes the mix infeasible, the command explains the blocker. Audio uses 48 kHz stereo PCM WAV at 24 bits. If the desired loudness would exceed the true-peak ceiling, the engine retains the mix dynamics and reports the lower achieved level. Audition bass handoffs, consonants and residual backing in vocals, changes in chord progression, and two consecutive copies of a loop. These need listening even when the render passes its numeric checks.

## Correct the analysis

Pass a JSON file with `--annotations`. Keys can be filenames or absolute paths. Use full paths when two sources share a filename. Supply only corrections you know. Times are measured from the start of each source.

~~~json
{
  "Track One.wav": {
    "bpm": 124.0,
    "downbeat": 0.418,
    "meter": 4,
    "key": "A minor",
    "sections": [
      {"time": 0.418, "label": "Intro", "energy": 0.22},
      {"time": 31.386, "label": "Hook", "energy": 0.88}
    ]
  }
}
~~~

For live recordings with tempo drift, supply timed `beats` and `downbeats` arrays where available. Use a lower-risk short join when phase, meter, local harmony, or stem quality remains uncertain.
