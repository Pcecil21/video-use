# Two-track DJ blend PoC

Run from the repository root in PowerShell. The program analyzes two local files, matches track 2 to track 1, and crosses over exactly eight bars. It chooses a late complete phrase in track 1 and an early complete phrase in track 2, with one or two bars of context on either side. The WAV is stereo 48 kHz, 24-bit PCM. The adjacent `*.report.json` records the estimates, phrase evidence, source times, exact samples, stretch engine, and key compatibility.

## Windows setup

Use 64-bit Windows, PowerShell, `uv`, and an FFmpeg build that includes FFprobe. Install either prerequisite if it is missing and open a fresh shell.

~~~powershell
winget install --id astral-sh.uv --exact
winget install --id Gyan.FFmpeg --exact
~~~

~~~powershell
& .\dj-poc\INSTALL.ps1 -WarmModel
& .\dj-poc\blend.ps1 --doctor
~~~

The installer creates an isolated Python 3.12 CPU environment under `%LOCALAPPDATA%\dj-poc` and fetches the official Rubber Band 4.0 Windows executable when needed. `-WarmModel` prepares the Beat This checkpoint. Setup downloads dependencies and weights. The audio analysis and render then run locally. [Rubber Band Windows downloads](https://breakfastquay.com/rubberband/) · [Beat This setup](https://github.com/CPJKU/beat_this)

## Run with your two files

~~~powershell
& .\dj-poc\blend.ps1 'C:\Music\First track.wav' 'C:\Music\Second track.mp3' --out 'C:\Music\Eight-bar blend.wav'
~~~

The first file supplies the reference tempo and the outgoing phrase. Choose a fresh output filename. The command prints the BPM, alternate pulse, key and downbeat confidence for each input, then writes a report even if the blend stops. A key clash is flagged in the report and the audio keeps the source pitches.

For music with ambiguous phrasing or half-time detection, mark one **actual eight-bar phrase start** in each track by ear or in your DAW. Give the times in seconds on the original files. The example below uses the known values from the pilot recordings. For your own files, substitute their confirmed tempo and phrase positions.

~~~powershell
& .\dj-poc\blend.ps1 'C:\Music\First track.wav' 'C:\Music\Second track.mp3' --out 'C:\Music\Confirmed eight-bar blend.wav' --bpm1 123 --bpm2 127 --phrase1 0.384 --phrase2 0.216 --meter 4
~~~

The manual override builds a constant grid from the supplied phrase anchor. For live drums or tempo drift, try the measured grid first. A single manual anchor cannot correct changing tempo. The default speed-change limit is 12%. A wider stretch can be requested with `--max-change`, with more risk of audible artifacts.

## What each tool does

| Step | Tool and decision | Where it can fall short |
| --- | --- | --- |
| Decode | FFmpeg decodes local WAV, MP3, FLAC and other common formats. Its codec support is broader than a WAV-only reader. | Clipped or heavily compressed source audio still carries those artifacts. |
| BPM and downbeats | Beat This supplies beats and downbeats on the source clock. The PoC compares its interval estimates with independent onset periodicity from librosa. Librosa's beat tracker alone would leave the first beat of each bar unresolved. [Beat This](https://github.com/CPJKU/beat_this) | Syncopation, masked kicks, pickup bars, live drums and half/double time can fool either estimate. The confidence scores summarize heuristic evidence. |
| Key | Librosa CQT chroma compares pitch-class energy with major and minor profiles. It is transparent and runs in the same Python environment. Essentia is an alternative with a more involved native Windows build. [Librosa CQT](https://librosa.org/doc/0.11.0/generated/librosa.feature.chroma_cqt.html) · [Essentia Windows setup](https://essentia.upf.edu/installing.html#windows-android-ios) | Sparse harmony, a key change or a relative major/minor ambiguity can lower confidence. Audition the chords in the actual blend. |
| Phrase alignment | Musical changes in level, timbre and onset density are compared across detected bars to infer where the eight-bar rounds begin. The blend needs a reliable bar grid and repeated evidence on the same phase. | **This is the weak link.** A downbeat is the first beat of a bar. A phrase start requires musical context. A human cue or an editable beat grid with verified phrase markers closes that gap. |
| Warp | Rubber Band preserves pitch while changing tempo. The PoC uses its R3 engine for a constant stretch and R2 for a timing map after testing anchor alignment on this Windows build. The CLI accepts explicit anchors that a plain fixed-ratio FFmpeg `atempo` operation cannot express. | Cymbals, bass transients and vocals can smear. Large stretches and poorly tracked beats increase the risk. Track 1 stays on its source clock. |
| Render | NumPy implements equal-power fades with sample-level boundaries. SoundFile writes the PCM WAV, then FFmpeg decodes it for an integrity check. Keeping the fades in the same sample clock as the timing map makes the blend easier to audit than a separate FFmpeg crossfade graph. | Equal-power gain is a starting point. A human DJ would audition, EQ the low-end handoff and adjust the blend curve for these two songs. |

A likely half/double mismatch between the files, unreliable beat or phrase evidence, incompatible meters, and unusable source segments stop the run with an actionable reason. The output remains a technical audition of the stack. Listen across both ends of the crossfade before judging the result.

## Windows pilot results

| Source | Detected BPM and confidence | Detected key and confidence | Downbeat confidence |
| --- | --- | --- | --- |
| Delta Room, known 123 BPM | 123.077 · 0.70 | A minor · 0.97 | 0.35 |
| Glass Relay, known 127 BPM | 126.984 · 0.97 | A minor · 0.34 | 0.97 |

The automatic two-file run stopped on Delta Room's low-confidence bar grid and saved a report. Providing one confirmed marker for Delta Room let the PoC infer the incoming phrase in Glass Relay and render a 23.354-second WAV with a 15.610-second, eight-bar overlap. The incoming phrase's planned endpoints were within 6 ms of the fixture's authored boundaries. The anchor map contains 32 beats. A separate constant-tempo signal test measured a 440 Hz input tone at 439.819 Hz after stretching, within the test's FFT resolution. The numbers describe these fixtures. Listening and testing with your own pair establish the musical result.
