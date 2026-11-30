# automix: render, score, rate, vary

One renderer for mashups, driven by a JSON spec. Every render is checked by a scorecard and logged so it can be rated. The next variant starts from the best-rated render that passed its checks.

Nothing here can hear. The scorecard covers what can be measured. Taste comes only from the ratings you give.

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

## Tests

~~~powershell
& $py -m unittest test_automix_scorecard test_automix_ratings test_automix_render
~~~

They use synthetic audio only. `test_automix_render` needs FFmpeg.

## Limits

- The spec's grids, bar numbers and phrase times still come from analysis done before the spec is written. automix does not pick songs or find phrases.
- `next` varies numbers in `mix`. Structural changes (a different sample, section order, a different song) are spec edits.
- A passing scorecard means the render is safe to listen to. It says nothing about whether it sounds good.
