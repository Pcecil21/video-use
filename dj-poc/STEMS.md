# Stem swap proof of concept

The stem swap uses Audio Blend's original beat, key and phrase analysis and its eight-bar timing plan. Beat tracking and phrase selection run on the unseparated mix, where the kick, bass, arrangement changes and other timing cues are still intact. The report also estimates the key of the actual outgoing vocal and incoming backing over the overlap. A weak key estimate is reported as uncertain. A confident clash is flagged before the render, with zero pitch correction.

Only the backing tracks crossfade. In the default `fixed` mode, the outgoing vocal ends at phrase resolution with an 8 ms de-click and the incoming vocal fades in over 8 ms. The optional `adaptive` mode can move the vocal handoff while keeping the backing swap on the same phrase boundaries. The first vocal is never stretched. The two incoming stems share one pitch-preserving Rubber Band pass and the same timing map. It follows Audio Blend's R3 policy for a linear stretch and its R2 policy for an explicit beat map.

## Windows setup

Use the existing [Audio Blend setup](README.md). It installs 64-bit Python 3.12, matched CPU builds of PyTorch and TorchAudio 2.8, Beat This, FFmpeg/FFprobe, and native Rubber Band 4.0. The TorchAudio bundle is already covered by the Audio Blend dependency pins. From PowerShell in the project root:

```powershell
# If uv and FFmpeg are missing, install them, then reopen PowerShell.
winget install --id astral-sh.uv --exact
winget install --id Gyan.FFmpeg --exact

& .\dj-poc\INSTALL.ps1 -WarmModel
& .\dj-poc\stem-blend.ps1 --warm-model
```

The last command loads the roughly 319 MiB Hybrid Demucs checkpoint. With the standard Torch cache, the file is `%USERPROFILE%\.cache\torch\hub\torchaudio\models\hdemucs_high_trained.pt`. A cache miss downloads it from PyTorch. Beat This has its own checkpoint. Once both are cached, inference runs locally. TorchAudio's WAV I/O, TorchCodec and a local CUDA compiler are unnecessary for this path. Keep PyTorch and TorchAudio pinned together. [TorchAudio 2.8 model](https://docs.pytorch.org/audio/2.8/generated/torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS.html) · [TorchAudio 2.8 tutorial](https://docs.pytorch.org/audio/2.8/tutorials/hybrid_demucs_tutorial.html)

CPU is the default. On a more capable NVIDIA system with a compatible driver and supported compute capability, use a separate environment with matched CUDA wheels. The commands below show the CUDA 12.6 wheel variant. The wheel includes the required CUDA runtime libraries. The driver and card still have to support the build.

```powershell
$stemGpuEnv = Join-Path $env:LOCALAPPDATA 'dj-poc\venv-cuda'
uv venv --python 3.12 $stemGpuEnv
$env:DJ_POC_PYTHON = Join-Path $stemGpuEnv 'Scripts\python.exe'
uv pip install --python $env:DJ_POC_PYTHON --torch-backend cu126 -r .\dj-poc\requirements.txt
& .\dj-poc\stem-blend.ps1 --device cuda --warm-model
```

Add `--device cuda` to the blend command for GPU separation. Analysis and rendering still run on the CPU. A CUDA load or memory error stops with a report and can be retried with the CPU build and a new output directory. Remove the `DJ_POC_PYTHON` override to return to the original CPU environment. [PyTorch wheel variants](https://pytorch.org/get-started/previous-versions/) · [uv PyTorch backend selection](https://docs.astral.sh/uv/guides/integration/pytorch/)

## Run a blend

```powershell
& .\dj-poc\stem-blend.ps1 'C:\Music\Track one.mp3' 'C:\Music\Track two.wav' --out 'C:\Music\Stem test 1'
```

Use a fresh output directory. Automatic timing has the same confidence gates as Audio Blend. `--bpm1`, `--bpm2`, `--phrase1`, `--phrase2` and `--meter` accept confirmed overrides. Phrase cues use seconds from the start of each original file. Optional `--window1 START END` and `--window2 START END` constrain timing analysis without shortening the exported stems. These are useful for songs with a meter or tempo change outside the transition. Keep the selected phrase and its solo context within the window.

This command reruns the U2 and Talking Heads test on this PC using the known phrase starts and BPM detection within the two selected windows. Use a fresh `--out` name for each repeat.

```powershell
$music = 'D:\Music'
& .\dj-poc\stem-blend.ps1 `
  (Join-Path $music 'U2 - Where The Streets Have No Name (Remastered).mp3') `
  (Join-Path $music 'Talking Heads - Once In A Lifetime (Gigamesh Remix).mp3') `
  --window1 262 285 --window2 0 23 --phrase1 268.04 --phrase2 0.06 --meter 4 `
  --handoff adaptive --out 'C:\Users\pceci\Videos\DJ-Blend-PoC\Stem-Swap-U2-Talking-Heads-Rerun'
```

`track1-vocal.wav`, `track1-instrumental.wav`, `track2-vocal.wav` and `track2-instrumental.wav` are full-length stereo 48 kHz float WAVs on their original clocks. Float preserves peaks above full scale for editing. Use a little playback headroom on the isolated files. `blend.wav`, `vocal-lane.wav` and `instrumental-lane.wav` are short stereo 48 kHz PCM24 outputs with common gain. The two lanes add to the blend to within PCM quantization. `report.json` records both sets of cues, key estimates, model/runtime metrics and exact boundary times.

The four full-length float stems use about 46 MB per minute of combined source audio. Budget extra space for one float decode of each input during processing. Plan the first run around the checkpoint download and store the stems for review.

## Audition an adaptive or manual vocal handoff

Add `--handoff adaptive` to a new blend or rerender from a completed report. The selector measures vocal levels just before and after a candidate switch. It searches from up to 0.5 seconds before the backing change through up to 1.5 seconds after it, subject to available source audio. A quiet boundary stays in place. If the boundary is active, the nearest qualifying pause after it takes priority so the outgoing voice can finish. The fades are sequential and the two vocal stems play at different times. When the search finds no point with both vocals quiet enough, it flags the fallback for review. The measurements cannot identify words, breaths or reverb by themselves.

```powershell
$root = 'C:\Users\pceci\Videos\DJ-Blend-PoC'
& .\dj-poc\stem-blend.ps1 `
  --reuse-report (Join-Path $root 'Stem-Test-U2-Talking-Heads\report.json') `
  --handoff adaptive `
  --out (Join-Path $root 'Stem-Test-U2-Talking-Heads-Adaptive-Rerun')
```

For a specific switch, use `--handoff-at 19.30` in place of `--handoff adaptive`. The value uses seconds from the start of the blended WAV and must fall within the same search range. The rerender uses the full stems referenced by the input report and exports a new short mix, short lanes and report. It skips analysis and separation. The report keeps the overlap key estimate and records the listening points for chords, leakage and vocal tails.

On the U2 pilot, the automatic switch moved from 0:19.05 to 0:19.28. The strongest short outgoing vocal frame around the fade dropped from −17.05 to −29.84 dBFS on the source level. The backing lane was sample-identical between renders. Compare 0:19.0–0:19.5 for the vocal release and 0:11.4 for the unchanged harmonic overlap.

## Tool choice and limits

The default separator is TorchAudio's **Hybrid Demucs `HDEMUCS_HIGH_MUSDB_PLUS`**, using the public 44.1 kHz weights and overlapping eight-second windows. The TorchAudio API already runs in the pinned local environment and avoids a second CLI or model manager. Demucs predicts four sources internally. The backing delivered here is the original mix minus its estimated vocal, so the two outputs remain complementary. The raw model sum residual is recorded separately. Neither value measures vocal leakage. The model's training includes additional internal recordings. [TorchAudio model and training description](https://docs.pytorch.org/audio/2.8/generated/torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS.html)

HTDemucs adds a cross-domain transformer and offers a slower fine-tuned variant. UVR/Audio Separator makes vocal-focused MDX and RoFormer checkpoints candidates for a follow-up comparison. Those models were not benchmarked here. A commercial acapella or instrumental from the original multitrack avoids the source-guessing problem. A DJ can also move the handoff to a breath, match the actual chords and ride the vocal tail or backing EQ by ear. This PoC uses the same fixed gain curves on every pair. [Demucs models](https://github.com/facebookresearch/demucs) · [Audio Separator](https://github.com/nomadkaraoke/python-audio-separator)

## Windows pilot results

The from-source command above was run with BPM detection and the known phrase starts. It used 125.654 BPM and 120.000 BPM, sped up the second track by 4.71% and rendered a 22.92 s WAV. The backing overlaps at 0:03.82–0:19.10 and the adaptive vocal handoff lands at 0:19.33. The eight-bar span is 40 ms longer than the reference blend below. The cut positions still use the supplied phrase starts and shared meter. The complete run took 5:43 on the Windows CPU, with 72 s for U2 separation and 192 s for Talking Heads separation. Peak working set during separation was 2.86 GiB. All four full stems and the short mix and lanes are in the fresh output directory.

U2's *Where the Streets Have No Name* into Talking Heads' *Once in a Lifetime (Gigamesh Remix)*. The original automatic pass could not confirm the phrase phase, so the reference render uses measured source cues at 268.04 s and 0.06 s with the established local tempos. The planner used 125.984 and 120 BPM. The reference render is 22.86 s and keeps pitch unchanged while speeding up the incoming track by 4.99%. The full tracks both estimate D major (heuristic confidence 0.78 and 1.00). The outgoing vocal also estimates D major (0.57), but the intro backing is uncertain (0.15). The code therefore leaves harmonic compatibility unresolved for this overlap.

| Check | U2 | Talking Heads |
| --- | --- | --- |
| CPU separation with four threads | 122.7 s for 336.6 s of audio | 118.1 s for 360.1 s of audio |
| Vocal RMS relative to the mix in the overlap | −6.4 dB | −17.6 dB |
| Findings | The local speech recognizer found intelligible words in the vocal and none above its threshold in the backing around 4:24–4:43. The vocal carried little 45–105 Hz energy relative to the original (−35 dB). Quiet ghosts, guitar bleed and reverb loss remain possible. | No intelligible words were detected in the first 20 seconds of the mix. The model still assigned substantial midrange energy to the vocal stem. That points to possible leakage of synth or effects into the vocal, or a wordless vocal the recognizer cannot identify. At 0:32–0:55, words appeared in the vocal and none above threshold in the backing. |

The total Windows CPU run took 5:01 with cached weights on a six-core Xeon E-2226G with 32 GiB RAM. Peak process working set during separation was about 2.65 GiB. The four full stems total about 535 MB. The 2 GB Quadro P620 had only a few hundred MiB free. CUDA speed and VRAM requirements were not measured on this PC.

The four exported full stems reconstruct the two inputs within `1.2e-7` full scale, and the short lanes sum to the blend within two PCM24 steps. These are clock and file checks. As a controlled separation check, an independently recoverable local spoken-voice and synth fixture measured 15.3 dB vocal and 19.6 dB backing SI-SDR. A separate instrumental-only fixture put false-vocal energy 53.9 dB below its input. The fixture results do not establish an accuracy score for either commercial recording. The local speech recognizer is another proxy, with weaker detection for quietly sung or reverberant material.

On this 5% stretch, the incoming backing's measured median low-band attack width stayed at 4 ms over 31 beats. Some higher-band attacks changed shape. The first render exposed clipping inside the Windows Rubber Band CLI despite float I/O. The delivered rerender reserves shared headroom before the stretch and restores level on readback. Stretching can still modify any bleed or phase texture already in the stems. Neither the attack proxy nor the speech probe verifies that the blend is free of warble, phase artifacts or lost reverb.

Listen at **0:03.81** for the first incoming kick under the vocal, **0:11.43** for competing bass lines or chords with both backings up, and **0:19.05** for the vocal cut. The last 250 ms of U2 vocal measured only 5.2 dB below the mix. Immediately after resolution, the incoming vocal lane measured 16.1 dB below it, so a syllable or reverb tail may disappear even with a click-free switch. At **0:19.05–0:22.86** compare the incoming-only texture with the original remix intro. Solo the U2 backing near **4:28–4:43** to listen for ghosts, and the Talking Heads vocal near **0:00–0:16** to identify the midrange carryover. The pilot has not been rated by ear.

**Verdict:** Keep it as an opt-in audition mode. The separation and timing are practical for offline renders on this PC. Default use needs an editable handoff that can follow vocal phrases and tails, an audition gate for the actual overlap chords and leakage, and a comparison with a vocal-focused model or clean source stems on difficult pairs.
