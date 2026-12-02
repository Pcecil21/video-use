# Key Clash Meter, Key Shift Advisor and Camelot wheel

Open an Audio Blend stem `report.json` in the Key Clash Meter. The meter and wheel sit in one Tkinter window. **Open report** loads a different pair. **Rerun advisor** reads the selected report again and updates both views together. The advisor suggests shifts for audition. The app only reads the report and produces a display.

## Launch on Windows

The app uses Python and its bundled Tkinter. The existing DJ PoC Python works without another package install. From the project root in PowerShell, open the saved U2 and Talking Heads pair:

```powershell
& "$env:LOCALAPPDATA\dj-poc\venv\Scripts\python.exe" -B .\dj-poc\key_clash_app.py `
  --report 'C:\Users\pceci\Videos\DJ-Blend-PoC\Stem-Swap-U2-Talking-Heads\report.json'
```

Add `--console` to print the same result in the terminal. Omitting `--report` in GUI mode starts with the file picker button available. For a different audio pair, run the [existing stem blend command](STEMS.md#run-a-blend) and open its `report.json`.

### Run on the Talking Heads and ODESZA audio files

From the project root in PowerShell, this runs Audio Blend on the two local excerpts and opens the advisor in the meter window. These timing overrides belong to these specific excerpts. Each run creates a fresh output folder.

```powershell
$pair = "$env:USERPROFILE\Videos\DJ-Blend-PoC\Clash-Test-Talking-Heads-ODESZA"
$vocal = "$pair\Inputs\Talking Heads - Gigamesh Remix - 43.86s excerpt.wav"
$backing = "$pair\Inputs\ODESZA - Skyxan Remix - 28.06s excerpt.wav"
$out = Join-Path $pair ("advisor-" + [guid]::NewGuid())
& .\dj-poc\stem-blend.ps1 $vocal $backing --out $out --meter 4 --bpm1 120 --bpm2 119.85 --phrase1 4.2 --phrase2 4
if ($LASTEXITCODE -eq 0) {
    & "$env:LOCALAPPDATA\dj-poc\venv\Scripts\python.exe" -B .\dj-poc\key_clash_app.py --report "$out\report.json"
}
```

To inspect the existing analysis immediately, open `$pair\Blend\report.json` with the same meter command.

## How the meter and advisor decide

The meter owns the canonical Camelot mapping. Wheel distance counts the shorter circular route around the numbers plus one for crossing rings. Basic compatibility covers the same slot, one number away on the same ring, and the same number in the other ring. [Official Camelot chart and basic moves](https://mixedinkey.com/camelot-wheel/)

The meter reads **overlap stem estimates** and uses the explicit instrumental pitch offset from the report. A tempo change does not by itself imply a pitch change. If the key or offset is unresolved, or the reported pitch falls between semitones, the corresponding effective position is unknown. Confidence below 0.32 is flagged. A known low-confidence key still produces provisional results marked with a warning. For the saved pair the vocal is D major (`10B`) and the backing is unresolved at 0.15 confidence, so its compatibility is unknown and there are no shift suggestions.

For a known clash the advisor searches each stem and direction for the smallest integer semitone shift to a compatible position. Instrumental shifts start from the post-stretch key. Ranking uses a heuristic cost of absolute shift plus one for vocals, or plus the absolute already-applied pitch offset for the instrumental. Costs up to one are **Low**, up to three **Moderate**, and above three **High**. Within a risk tier the smaller shift ranks first. Exact ties prefer the instrumental and then the upward move within the same stem. These labels estimate processing and vocal exposure. The result does not establish a perceptual artifact score.

The wheel uses published positions, option order, and risks. Its gold outlines highlight the smallest absolute shift in each direction among those options, including ties. That emphasis leaves the advisor ranking intact. The same published messages surface the compatible, no-low-risk and low-confidence states.

## Read-only result hook

| Interface | Returns |
| --- | --- |
| `KeyShiftAdvisor.read_overlay_snapshot() -> Advice \| None` | Last completed result or `None` before the first run. |
| `KeyShiftAdvisor.subscribe(callback: Callable[[Advice], None]) -> Callable[[], None]` | Registers for each subsequent completed rerun and returns an idempotent unsubscribe function. Callbacks run synchronously on the thread that called `rerun`. |
| `Advice.meter: MeterResult` | `sources: tuple[str, ...]`, `vocal: KeyReading`, `instrumental_detected: KeyReading`, `instrumental: KeyReading` at the handoff, `pitch_shift_semitones: float \| None`, `distance: int \| None`, `compatible: bool \| None`, `low_confidence: tuple[str, ...]` with stem names, and `messages: tuple[str, ...]`. |
| `KeyReading` | `key: str \| None`, `position: str \| None`, `confidence: float \| None`. |
| `Advice.options: tuple[RankedShift, ...]` | Options in advisor order. Each has `rank: int`, `stem: Literal["vocal", "instrumental"]`, signed `semitones: int`, `target_key: str`, `target_position: str`, and `risk: str`. |
| `Advice.already_compatible: bool` and `Advice.no_low_risk_option: bool` | Advisor edge states. When `meter.compatible` is `None`, both flags are false and the option list is empty. |
| `Advice.messages: tuple[str, ...]` | Meter warnings and advisor status text in display order. |
| `key_clash_meter.CAMELOT_POSITIONS: tuple[str, ...]` | Canvas positions derived from the same table the meter uses for its comparisons. |

Results and nested records are immutable tuples containing read-only values. Every successful rerun publishes once, including a rerun with identical inputs. A subscriber failure is logged and the remaining subscribers still receive the result. Keep Tkinter callbacks on its main thread, as the bundled app does.

```python
from camelot_wheel import CamelotWheel
from key_clash_app import RISK_COLORS, wheel_snapshot
from key_clash_meter import CAMELOT_POSITIONS

wheel = CamelotWheel(shared_parent, CAMELOT_POSITIONS, RISK_COLORS)
wheel.grid(row=0, column=1, sticky="nsew")

def refresh(result):
    wheel.show(wheel_snapshot(result))

unsubscribe = advisor.subscribe(refresh)
snapshot = advisor.read_overlay_snapshot()
if snapshot is not None:
    refresh(snapshot)
```

Here `advisor` is the existing `KeyShiftAdvisor` instance owned by the host. The host calls `advisor.rerun(meter_result)` when it loads or reloads a report. Call `unsubscribe()` when removing the overlay.

## Files added

- `key_clash_meter.py` owns mapping, report parsing, compatibility and confidence flags.
- `key_shift_advisor.py` owns shift search, risk ranking and the two read-only hook methods.
- `key_clash_app.py` loads reports and connects one completed-result callback to the meter and existing wheel. The adapter copies published values into the wheel's display format.

The original Audio Blend files and existing wheel implementation are unchanged.

## Animated canvas overlay

Run the standalone Tk demo from the project root. It uses immutable sample records with the same fields as the live hook. Pick a sample state or click **Rerun sample** to replay the markers.

```powershell
& "$env:LOCALAPPDATA\dj-poc\venv\Scripts\python.exe" -B .\dj-poc\animated_camelot_overlay.py
```

In the window that owns the real advisor, pass that instance to the overlay. `pane` is the shared parent, with the meter already in column zero. Reserve the right column for this widget if a static wheel is also available. This is host-side wiring and does not require an advisor or meter change.

```python
from animated_camelot_overlay import AnimatedCamelotWheel

overlay = AnimatedCamelotWheel(pane, advisor)
overlay.grid(row=0, column=1, sticky="nsew")
```

The overlay calls `advisor.read_overlay_snapshot()` to load the current result and `advisor.subscribe(callback)` to receive future results. The unsubscribe function is called on widget destruction. The host publishes on the Tk main thread. An `after()` timer moves each option from its stem's current slot to the published target. Reruns cancel that timer and replace all markers before the next animation.

The widget consumes `CAMELOT_POSITIONS` from the meter and the published `meter.vocal.position`, `meter.instrumental.position` and `options[*].target_position`. The demo calls the meter's `camelot_position()` to populate its sample slots and `camelot_distance()` to fill the sample record. Live options use the published `rank`, `stem`, `semitones` and `risk`, with matching colors. Status uses the published `messages`, `already_compatible`, `no_low_risk_option` and `meter.low_confidence`.

The hook has no selected direction and no confidence flags for individual options. The overlay starts with the highest-ranked option per stem and lets you select the other direction by clicking a marker or its row. That direction stays selected across reruns when it is still offered. Because each suggestion uses both keys, a low-confidence flag for either one fades every option toward the canvas background. The markers remain visible and selectable, and the selected outlines stay clear.

### Clash-severity heatmap

In the demo, choose **Ranked shifts** and toggle a vocal or instrumental option. The heatmap holds the most recently selected stem at its published target. Each sector previews what would happen if the **other** stem occupied that position. The default reference is the selected vocal target. With no target selected, the wheel uses that stem's current position, or the other stem's current position if needed. With both keys unknown the wheel shows neutral fills.

Severity is the meter's `camelot_distance()` for that hypothetical pair. The meter's `is_compatible()` determines teal or coral. The widget rescales distance into an RGB blend toward the canvas background and keeps the fill under the moving markers. It updates the fills directly on selection and during the existing rerun redraw. Two directions that land in the same slot produce the same preview.

The heatmap uses the existing `read_overlay_snapshot()` and `subscribe(callback)` path, the published current positions and each option's `rank`, `stem` and `target_position`. It imports `CAMELOT_POSITIONS`, `camelot_distance()` and `is_compatible()` from the meter. The hook has no selected shift field, so the reference follows the overlay's local selection. The meter exposes distance and compatibility without a separate severity score.

## Review a set with multiple songs

Open **Camelot Set Review** from the project root in PowerShell:

```powershell
& "$env:LOCALAPPDATA\dj-poc\venv\Scripts\python.exe" -B -S .\dj-poc\key_set_app.py
```

Use **Add songs** to select audio files and adjust **Song order**. For one continuous WAV, click **Render continuous mix** and choose a destination. This creates a fresh `continuous-set-*` folder containing the cue sheet (`mix-plan.md`), editable plan (`mix-plan.json`) and master (`audio/mix.wav`, 48 kHz, 24-bit stereo). Pair analysis is optional. You can also preload the song list with `--tracks` alone.

The export uses the DJ Mix skill's club planner on the full audio files in the displayed order. It preserves pitch and allows up to eight bars of overlap when the grid, available material and harmony support it. For weak joins, the planner uses a short crossfade of up to one beat. At internal handoffs it trims sustained quiet padding below -45 dBFS so the overlap reaches audible music. Each cue's source bounds, position and transition type appear in the plan. The Camelot wheel's stem previews and suggested shifts are reviewed separately. The export uses the DJ Mix environment installed by [setup.ps1](../.agents/skills/dj-mix/setup.ps1).

Choose **Analyze set** for individual stem-swap previews. The app runs Audio Blend for every adjacent pair in the background. Select a row to see its overlap keys, shift suggestions and heatmap. A blocked transition shows its reason and the queue continues. Each analyzed pair gets a report, audio preview and log in the new `camelot-set-*` folder.

Use **Add reports** to inspect saved reports. An unbroken chain of adjacent reports also fills an empty song list from its source paths, ready for continuous export. Select any loaded row without starting a new analysis. Reports in different folders can be added in separate selections or passed together in set order:

```powershell
& "$env:LOCALAPPDATA\dj-poc\venv\Scripts\python.exe" -B -S .\dj-poc\key_set_app.py `
  --reports 'C:\Set\transition-001\report.json' 'C:\Set\transition-002\report.json'
```

The same app accepts audio files on the command line. The viewer uses standard-library Tkinter. Analyzing audio uses the existing DJ PoC Python environment and Audio Blend tools.

```powershell
& "$env:LOCALAPPDATA\dj-poc\venv\Scripts\python.exe" -B -S .\dj-poc\key_set_app.py `
  --tracks 'C:\Music\First.wav' 'C:\Music\Second.mp3' 'C:\Music\Third.mp3' `
  --out 'C:\Sets\First Review'
```

If automatic timing blocks a transition, run with `--cues` and the confirmed BPM and phrase starts. The file is a JSON object keyed by the 1-based transition number. Cue fields use the existing Audio Blend meanings and seconds on each input file's source clock.

```json
{
  "1": {"bpm1": 125.984251969, "bpm2": 120, "phrase1": 6.04, "phrase2": 4.2, "meter": 4},
  "2": {"bpm1": 120, "bpm2": 119.85, "phrase1": 4.2, "phrase2": 4.0, "meter": 4}
}
```
