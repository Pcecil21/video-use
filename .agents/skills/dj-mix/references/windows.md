# Set up DJ Mix on Windows

Use 64-bit Windows, a local Codex checkout, PowerShell, `uv`, and an FFmpeg build with FFprobe on PATH. An available CPython 3.12 is reused. Otherwise uv can obtain it. Open a fresh shell after installing system prerequisites so the launcher sees their PATH entries.

~~~powershell
winget install --id astral-sh.uv --exact
winget install --id Gyan.FFmpeg --exact
~~~

From the checkout root, run the bundled setup and check it.

~~~powershell
& .\.agents\skills\dj-mix\setup.ps1 -WarmModels
& .\.agents\skills\dj-mix\scripts\dj.ps1 doctor
~~~

Setup uses `%LOCALAPPDATA%\dj-mix` for the Python environment, cache, and portable native binaries. It installs the CPU builds of PyTorch and TorchAudio, and verifies the pinned Rubber Band 4.0.0 and Csound 6.18.1 archive hashes before extraction. The optional model warmup fetches Beat This and Hybrid Demucs weights on first use. After setup and model warmup, the audio work runs locally. CPU stem separation can take minutes per song. The separate native Csound 6.18.1 binary was selected for portable Windows setup. Its version banner reports 6.18.

Codex searches `.agents\skills` from the working directory through the repository root. Start from this checkout and invoke `$dj-mix` explicitly or describe the music job. If the skill is missing from the picker, restart the host. For personal discovery across projects, place a single copy in `%USERPROFILE%\.agents\skills\dj-mix`. Codex can show two entries if copies are present in both locations. Astra is selected in the host model menu. [Codex skill documentation](https://learn.chatgpt.com/docs/build-skills)

If needed, point `DJ_MIX_FFMPEG`, `DJ_MIX_FFPROBE`, `DJ_MIX_RUBBERBAND`, `DJ_MIX_CSOUND`, or `DJ_MIX_PYTHON` at a compatible executable in your current shell. Quote Windows paths with spaces as separate arguments.

Dependencies are distributed upstream under their own terms. This package invokes user-installed [FFmpeg](https://ffmpeg.org/legal.html), [Rubber Band](https://breakfastquay.com/rubberband/) (GPL distribution, commercial license available separately) and [Csound](https://github.com/csound/csound) (LGPL), and uses the original [Beat This](https://github.com/CPJKU/beat_this) and [TorchAudio](https://github.com/pytorch/audio) models. Audio inputs and model weights are kept outside the skill folder.
