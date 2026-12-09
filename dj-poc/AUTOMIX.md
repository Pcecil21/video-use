# automix: render, score, rate, vary

One renderer for mashups, driven by a JSON spec. Every render is checked by a scorecard and logged so it can be rated. The next variant starts from the best-rated render that passed its checks.

Nothing here can hear. The scorecard covers what can be measured. Taste comes only from the ratings you give.

## Start from three songs: `draft`

~~~powershell
& $py automix.py draft "C:\Music\vocal song.mp3" "C:\Music\bed song.mp3" "C:\Music\drop song.mp3" --out C:\path\to\out_dir --render
~~~

`draft` writes `<out_dir>\spec.json` and prints what it decided. With `--render` it renders and scores it straight away. Roles:

- **Vocal song:** supplies the only lead vocal. It is never pitch-shifted.
- **Bed song:** its quietest audible stretch sits under the verses. If that stretch contains singing, `draft` automatically replaces it with a vocal-free instrumental stem (`bed_instrumental.wav`); pure instrumental beds are left untouched.
- **Drop song:** sets the tempo, so it is never time-stretched. Its longest loud run is the drop (and a second distinct on-grid loud run is used for Drop 2 when one exists), the 8 bars before each are the builds, and what follows is the outro.

Before any analysis, `draft` checks the three songs against Pete's listening feedback (`feedback.py`). If they contain a pairing he rejected, it stops and prints what he said. To try that pairing again, say what is materially different: `--revisit "vocal now over the bed's own chorus progression"`. The reason is kept in the spec's notes.

What it works out for each song: a constant tempo grid fitted to the onsets, the stretch where that grid measurably holds, which beat starts the bar, level per bar, key and tuning. Then it separates the drop song's stems (its own vocal is dropped, its drums are left unpitched, and its key shift is matched on the drop's actual harmonic stems while avoiding destructive shifts beyond ±3 semitones when a close relative-key shift fits), separates the bed to strip any competing vocals, separates the vocal unless you pass `--vocal-stem`, finds the vocal phrases, and places them: the three loudest on the drops, the phrase sung just before each on the builds, the rest on the verses in sung order. Speech cuts clamp their lead-in and tail pads to the gap before neighbouring words so commentators or crowd shouts do not bleed in.

### Adding a spoken voice

~~~powershell
& $py automix.py draft <vocal song> <bed song> <drop song> --out <folder> --speech "C:\Music\speech (voice isolated).mp3" --render
~~~

With `--speech`, the speaker talks over the intro, verses and builds, and the singing is kept to the drops, so only one voice is heard at a time. The speech is never stretched or pitched. Short bursts are grouped into lines with their pauses kept; lines go on bar lines in spoken order; a long closing line is saved for the build into the final drop; verse 2 repeats the lines. `--skip-speech 24.1` leaves a line out. Use a voice-isolated file: draft does not separate speech from music.

If the sung vocal's tempo is more than 15% from the mix tempo, it is left at its own speed and it **floats**: it is never put on a drop. A short hook line is heard early and far away, the first hook rises through build 1 and ends half a second before the drop, the drops are instrumental, and the mix ends on a 16-bar coda over the bed (instead of the drop song's outro) where the chorus plays in one uncut piece. This rule came from a render where a free-tempo ballad vocal first appeared on the drop itself and was heard as an unnatural cut.

`--hooks 53.6,66.2,48.4` names the hook lines by their start time in the vocal song, in order: the first rises through the build, and together they form the coda's chorus. Without it the three loudest phrases are used, which is a weak guide when a singer is even.

Sung lines run through breaths (pauses under 0.8 s), and each cut keeps up to 0.35 s before and 1.5 s after, never into the neighbouring words.

First use, 2026-11-29: `We-Coming-01\runs\3b5fc233f3` (Deion Sanders over Anders Ponsaing "Offshore", Ben Böhmer "Beyond Beliefs" drops, James Vincent McMorrow "Higher Love" hook), scorecard passed with no spec edits, speech 4–7 dB over the bed.

### Placing lines by their words (the producer pass)

Level and pauses cannot tell a chorus from a verse or a punchline from a throat-clear. On the first speech song, working without words produced a "chorus" that ran into the next verse, a build line cut mid-phrase, and a "closing line" that was 2.6 s of speech and 8 s of nothing. So the words are read first, then the lines are placed.

1. **Get the words.** `automix.py words <out_dir> <audio file> ...` transcribes each file on this PC with faster-whisper (the whisper-writer environment and the medium model on `D:\Models\faster-whisper`) and prints its lines with times. Nothing is uploaded, and each word keeps its confidence. `--upload` uses ElevenLabs Scribe instead, which **sends the audio**; any other option stops the command. Transcribe the separated voice (`<out_dir>\draft\vocal_vocals.wav`) for a song, or the speech file itself. Transcripts are cached in `<out_dir>\words\transcripts\`. Sung words come out less reliably than speech, so read the sheet before trusting a line.

   **Check the cuts before rendering.** `python passage.py check <out_dir>\spec.json` judges every placed line against its transcript, with the pads the renderer will use: a cut that splits a line, clips a sung line's tail (up to 1.5 s, stopping before the next words), or holds seconds of nothing in a speech slot is listed. It also checks every beat-locked span against the tracked beats in the music catalog: irregular beats, an inconsistent meter, tempo drift, or a spec grid that disagrees with them. A voice with no transcript is reported as unverified, because a boundary found from silence alone is not trusted. For a beat-locked vocal it finds the source downbeat each line leads into (a line often starts on a pickup a beat or two early) and lists lines whose downbeat lands off a mix bar line. Run on a rendered run's `spec.json`, it also checks the run's own lanes for a competing lead: sung bars where the music is within 3 dB of the voice in the voice's range, or carries its own moving line near the voice's level (`python passage.py lead <run folder>` does just that part). These are checks of words, grids, chords and levels, not of how it sounds.
2. **Read the sheet.** Once any voice is transcribed, `draft` writes `<out_dir>\lyric_sheet.md`: what it placed, with the words, then every line of every voice with its time.
3. **Choose, then pin.** Deciding which words belong where is a judgement, made by a person or an agent reading the sheet. Give the decision back with pins:

| Pin | Meaning |
| --- | --- |
| `17.06-21.78@8` | the line starts on bar 8 (`@8.5` is two beats later) |
| `17.06-21.78<32` | the line **ends** half a second before bar 32, so it lands into a drop |
| `0.66-5.44@0.5~` | `~` makes it distant: quiet, narrow, mostly reverb |

`--vocal-lines` pins sung lines, `--speech-lines` and `--speech2-lines` pin each speaker. A second speaker comes from `--speech2`; add `--separate-speech` or `--separate-speech2` when a speech has music under it. Pinned sung cuts take their lead-in and tail from the transcript, so they never run into the next words.

How the choosing was done on the first song, as a starting point (reduce until every line has a job):

- **One idea.** Find the thought the voices share and cut every line that is not about it.
- **Let voices answer each other.** A sung question before a spoken answer; a spoken instruction before the sung line that carries it out.
- **The most important line goes last before a drop,** and nothing follows it. A short line placed in the half-bar of silence before the drop is heard alone.
- **A singer's resolution is saved for the end.** Use the yearning line early and the answering line in the coda.
- **Keep passages whole.** Three sentences spoken in a row with their pauses beat three sentences stitched together.
- **Leave space.** A build with no words is allowed.

Things to know:

- **It cannot read lyrics** unless you run `words` first. It prints each placed phrase with its time in the vocal song. Listen to those times, and pass `--skip 62.3,140.9` to leave lines out.
- **Analysis is cached** in `<out_dir>\draft\`. A re-run, or a run that was cut off, picks up where it stopped. A first run took about 8 minutes for three songs on this PC.
- **It stops with a reason** when a song has no 30-second stretch at a steady tempo, the drop song has no 8 bars before its loud section, or the bed has fewer than 26 steady audible bars.
- **One arrangement shape:** intro 8, verse 16, build 8, drop, verse 16, build 8, drop, outro. Drops are 8, 16 or 24 bars depending on the drop song.
- **Phrase choice is by loudness and order, not meaning.** Expect to adjust `vocal.slots` in the spec when a different line should be the hook.

Checked on real songs, 2026-11-29, both rendered with no spec edits and passing the scorecard:

| Vocal × bed × drop | Run | Notes |
| --- | --- | --- |
| Holocene × The Mighty Rio Grande × M83 Outro | `Draft-Trio-01\runs\32d196c69f` | vocal stem supplied; no warnings |
| White Ferrari × A Gallant Gentleman × A Moment Apart (Skyxan Remix) | `Draft-Trio-02\runs\3ae93d8c58` | fully automatic; three warnings: verses 32–40 ms off the grid on a soft bed |

Draft also caught an error in the hand-built version of the first mix: the downbeat vote had been counted against the wrong offset, which put M83 half a bar off and Rio Grande one beat off. Draft counts the vote against the offset it stores.

## The loop

Run from `dj-poc\` with the DJ Mix Python (`%LOCALAPPDATA%\dj-mix\venv\Scripts\python.exe`). Needs FFmpeg and the Rubber Band executable the other PoC tools use.

~~~powershell
$py = "$env:LOCALAPPDATA\dj-mix\venv\Scripts\python.exe"
& $py automix.py render  C:\path\to\spec.json            # renders, prints the scorecard and the run id
& $py automix.py rate    C:\path\to\out_dir <id> 4 "vocal a touch far away"
& $py automix.py next    C:\path\to\out_dir --write C:\path\to\next-spec.json
& $py automix.py render  C:\path\to\next-spec.json
& $py automix.py history C:\path\to\out_dir
~~~

Each render lands in `<out_dir>\runs\<id>\`: `mix.wav`, `mix.mp3`, four lanes (`lane-vocals.wav`, `lane-drums.wav`, `lane-music.wav`, `lane-bass.wav`), the spec, `render_info.json` and `scorecard.json`. The id is a hash of the spec's settings, so the same settings always give the same id.

`rate` takes a whole number from 1 to 5 and an optional note. Ratings are appended to `<out_dir>\ratings.jsonl` and never overwritten.

`next` proposes one change:

1. It takes the highest-rated render whose scorecard passed.
2. If a lower-rated render differs from it in exactly one tunable, it moves that tunable one more step the way you preferred.
3. Otherwise it tries an untried step up, then down, for each tunable in the order the spec lists them.

It never repeats a spec that was already rendered. Notes are printed for a person or agent to act on by editing the spec; code does not interpret them.

## What the scorecard checks

| Check | Fails the render | Why it exists |
| --- | --- | --- |
| File decodes, true peak, loudness on target, lanes sum to the master | yes | delivery basics |
| Overlapping vocal phrases | yes | one line ran into the next line's pickup |
| Beat offset per section | in drops with a clear pulse; a warning elsewhere | a vocal landed up to 270 ms off the beat |
| Harmony inside the spec's scale | yes, except the intro | backing in the wrong key |
| Drop louder than verse | yes | a drop measured no louder than its verse |
| Vocal against backing in drops | yes | a vocal buried 9 dB under a drop |
| Source grid drift | warning | a beat grid with extra and missing beats |

Limits live in `DEFAULT_GATES` in `automix_scorecard.py`; a spec can override them under `gates`. `beat_outliers` and `odd_bar_runs` are there for checking a beat tracker's output before writing a spec.

## Listening scorer (advisory)

`render` also runs Meta's Audiobox Aesthetics model on the finished mix (`automix_listen.py`). It runs on this PC and uploads nothing. It gives four 1–10 scores: production quality (PQ), production complexity (PC), content enjoyment (CE) and content usefulness (CU). They are saved in the run folder as `listen.json` (with a score per 30 seconds) and in the ratings log.

The scores never pass or fail a render. They do two things:

- `next` uses CE to choose between renders you rated the same. A higher rating from you always wins.
- `calibrate` reports how often each score prefers the render you rated higher:

~~~powershell
& $py automix.py calibrate C:\path\to\out_dir
& $py automix.py listen    C:\path\to\out_dir <id>     # score a run rendered with --no-listen
~~~

First calibration, 2026-11-29 (`DJ-Blend-PoC\Listening-Calibration\calibrate.py`), on renders judged by ear before automix existed:

| Render | PQ | CE | Verdict by ear |
| --- | --- | --- | --- |
| Al Green × xx v1 | 6.41 | 5.56 | rejected: "two separate recordings" |
| Al Green × xx v2 | 6.96 | 6.56 | "sits together" |
| Soul-house v3 | 7.66 | 6.81 | "drums sound cheap" |
| Saudade v4 | 6.71 | 6.39 | none yet |
| Trio (automix) | 6.84 | 6.45 | none yet |
| Four released records | 7.46–8.04 | 6.78–7.84 | — |

What that shows: the scorer agreed on the one clear ordering (v2 over v1, most clearly on CE) and puts released records above these renders. It also gave its highest score to v3, the render whose synthesized drums were called cheap, so it does not hear that problem and seems to favour loud, dense mixes. One agreeing pair is not evidence of much. Trust it only as far as `calibrate` says once more renders are rated.

Install: `uv pip install --python "$env:LOCALAPPDATA\dj-mix\venv\Scripts\python.exe" audiobox-aesthetics`. It added 18 packages and changed none of the existing ones. Without it, `render` skips the scorer.

## Spec

`Trio-Holocene-RioGrande-M83-01\make_spec.py` (in the DJ-Blend-PoC videos folder) writes a full working spec and is the example to copy. The main parts:

| Key | Meaning |
| --- | --- |
| `bpm`, `bars`, `tail_s`, `target_lufs`, `scale_pcs`, `sections` | the grid, the loudness target, the key, and named sections with a `kind` (intro, verse, build, drop, outro) |
| `sources` | files with their own measured grid (`beat_s`, `offset_s`, `downbeat_index`), optional `pitch_st`, `excerpt`, `gain_db`, `mono`, `check_grid` |
| `levels` | groups of sources scaled together to a level measured over some of their own bars |
| `beds` | which source bars go on which mix bars and lane, with `gain_db` (a number or a ramp), fades, and `stop_last_beats` |
| `vocal` | the vocal source and its `slots`: phrase start and end in the source, the mix bar, and `offset_beats` from that bar's downbeat |
| `kit`, `kit_tuning`, `percussion`, `events`, `ambience`, `hall_throws` | sample kit and what is played from it |
| `mix` | vocal level and riding, hall, echo, bus settings (defaults in `MIX_DEFAULTS`) |
| `tunables` | dotted paths with a `[low, high]` range: the only settings `next` may change |

`automix_kit_vcsl.json` is the kit of CC0 VCSL samples downloaded on this machine.

## Identity and reproducibility

A recording is its content (SHA-256), not its path. Since 2026-12-01:

- **Run IDs** (12 hex characters, `automix.render_id`) cover the spec settings, the bytes of every source and kit sample, the `automix.py` code, the ffmpeg and Rubber Band builds and the numeric library versions. Same inputs give the same ID; change any of them and you get a new run. Older runs keep their 10-character settings-only IDs.
- **Completed runs are immutable.** A render is written to `runs/<id>.partial` and renamed when complete; `provenance.json` (written last) records every input and output hash and the parent run (`notes.parent_run`, set by `next --write`). Rendering an ID that already exists returns it untouched. A folder at that ID that is not a completed run stops the render.
- **Draft caches are checked before reuse.** Analysis and beats are keyed by source hash plus analyzer and tracker identity. Stems live in `draft/stems/<source hash>-<separator>/` with a manifest of source hash, separator settings and stem hashes; a folder that fails the check is renamed `*.invalid-<time>`, never deleted. The instrumental bed is named by the hashes of the stems it was summed from. Legacy name-keyed caches in old job folders are not reused, so re-drafting an old job analyses and separates once more.
- **Old paths are resolved through content.** `recordings.py` keeps a registry in the score-video catalog (tables `recordings`, `locations`): every path a recording was seen at, including ones that no longer exist. `python recordings.py resolve-specs <archive>` writes `spec.resolved.json` beside each historical spec (the original is not touched) with every audio path mapped to its current file and the hash it was verified against. It never substitutes a file by name.

- **What a draft learns goes into the catalog.** Each analysis, beat list and stem set is also recorded in the music catalog (`catalog.py`, same database), so a later job finds it by content. Values are labelled by kind: loudness and duration are `measured`; tempo, beats, key, chords, meter and sections are `model_estimate`; Pete's corrections (`catalog.py annotate`) are `human_annotation` and are listed first. `python catalog.py show <file>` prints everything known about a recording, including how it has been paired before and his verdict on those renders. A catalog error prints a warning and the draft continues.

Re-rendering a historical spec with current code is a new render, not the old one: the We Coming rev-4 spec rendered on 2026-12-01 differs from run `6cba9b9d8c` by −26 dB because commit `a32fbe6` changed the speech EQ and delay. A rating belongs to the run it was given to.

## Search the Ableton audition index

Run from `dj-poc` with the DJ environment. Both searches return original file paths and cue times. The music search also returns the drop time and source bar numbers. A candidate needs eight bars of development, a low-frequency attack on the landing, and at least two bars with no detected foreground vocal. The speech search uses local word timings, the clip notes, and evidence that the voice finishes before the cut. The full padded line must fit under 12 seconds.

~~~powershell
& $py library_index.py find build-drop
& $py library_index.py find clean-line --contains "inner voice"
& $py library_index.py map "Liberation (Extended Mix)"
& $py library_index.py report --clips --out 'D:\Videos\DJ-Blend-PoC\Ableton Audition Index'
~~~

Open `Audition index.html` for playback and filtering, or use `Audition cues.csv` as a cue sheet. **Quiet tail only** selects spoken lines with measured decay after the final word. With `--clips`, each result also has a WAV for dragging into Live. Add the export folder to Live’s Places to search cue filenames by spoken words, song, or build bars. Exports preserve the original sample rate, channels, and gain. Cues with decoded peaks beyond the 24-bit PCM range use 32-bit float. Keep the two cue folders beside the HTML to play them on another computer. Count bar 1 from the first tracked source downbeat. A steady local grid can follow an irregular intro, so the report flags approximate source bar numbers separately. Source timestamps remain usable in either case.

`library_index.py build` reuses the frozen cohort in `<catalog folder>/ableton-index/scope.json`. On first use it selects existing four-stem sets and the current Voice-Gems clips. It records analyses and search results in the catalog, caches transcripts by recording hash, and never invokes stem separation. The local whisper-writer environment and installed medium model are required for a fresh speech build.

### Compare one line over two drops in Ableton

Choose one spoken line and two build passages by title or by a few words from the line. If a recording has several builds, append the source start time printed by `find`. Run this example from `dj-poc`.

~~~powershell
$py = "$env:LOCALAPPDATA\dj-mix\venv\Scripts\python.exe"
$take = Get-Date -Format 'yyyyMMdd-HHmmss'
& $py library_index.py compare --speech 'Come out the other side' --build-a 'Born Slippy' --build-b 'Beyond Beliefs@0:00.260' --riff 'Money For Nothing' --bpm 136 --out "D:\Videos\DJ-Blend-PoC\Dive-After-Dark\First Drop $take Project"
~~~

Use a new output folder for each render. Use `--plan-only` to see the source ranges, exact placement and downbeat warnings before rendering. The optional `--riff` selects an indexed drop whose instrumental pickup, two-bar hook and bass are shared by both takes. It defaults to build A. The complete spoken line keeps its recorded speed. A cataloged vocal stem is used when available.

Open `First drop comparison.als` in Live. A starts at bar 1 and B at bar 13. The drum returns are at bars 9 and 21. The voice and hook use the same sample files and relative musical positions in both takes. The chord and bass stems of each build fade out before the common hook. Clip annotations, drop locators and `Cue sheet.txt` retain the original source times and grid warnings. Audition `Preview A.wav` and `Preview B.wav` at the same volume. To move the set, take the whole project folder, including `Samples`.

The command reads the existing cue index, FFmpeg, Rubber Band and the installed Live 12 Core Library. Pass `--live-resources` if Live is installed outside the usual location. All new audio and project files are generated locally.

## Tests

~~~powershell
& $py -m unittest discover -p "test_*.py"
~~~

They use synthetic audio only and need FFmpeg. `test_recordings` and `test_automix_identity` cover source relocation, cache invalidation and render provenance.

## Limits

- The spec's grids, bar numbers and phrase times still come from analysis done before the spec is written. automix does not pick songs or find phrases.
- `next` varies numbers in `mix`. Structural changes (a different sample, section order, a different song) are spec edits.
- A passing scorecard means the render is safe to listen to. It says nothing about whether it sounds good.
