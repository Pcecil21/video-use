# DJ Lab production system: baseline and staged plan

Date: 2026-11-30. Branch: `feat/dj-speech` (clean at start, tracking `fork/feat/dj-speech`).
Goal: songs and mashups that sound like one coherent record. Renders, scorecards and model scores are evidence of
technical state only; listening approval comes from Pete and is recorded separately.

## Phase 0: verified baseline

Checked on 2026-11-30 against the files, not the audit text.

| Audit claim | Verified |
|---|---|
| 97 audio files in `D:\Music` incl. subfolders | Yes: 97 files, 97 distinct SHA-256, no duplicates |
| 84 top-level recordings, 8 DJ-Blends, 5 Haligan EP | Yes |
| 84 indexed paths point to `C:\Users\pceci\Music` | Yes: score-video `paths` has 84 rows, root `C:\Users\pceci\Music`, 0 of them exist. `C:\Users\pceci\Music` now holds only `desktop.ini` |
| Those 84 are byte-identical at `D:\Music` | Yes, all 84 hashes found on D: under the same file names |
| 13 recordings not indexed | Yes: the 8 DJ-Blends exports and the 5 Haligan EP tracks |
| 23 missing source references in spec*.json | 24 spec files across both archives; **23 of them** have missing references: 18 distinct missing paths, 76 occurrences. All point at `C:\Users\pceci\Music` (two path spellings: `/` and `\`) |
| Placeholder rating | `C:\Users\pceci\Videos\DJ-Blend-PoC\Trio-Holocene-RioGrande-M83-01\automix\ratings.jsonl` line 4: score 4, note "your note here" (run `f5520e1123`) |
| score-video tracks table | 85 analyses (one hash, `f022e8aa33aa…`, has no path row), 85 CLAP vector rows, one analysis signature |
| dj-mix `analysis.sqlite3` | 34 rows in `analyses(sha256, version, data)`, 32 distinct hashes; only 5 are recordings in `D:\Music` |

Not in the audit:
- A second archive exists: `D:\Videos\DJ-Blend-PoC` (1.2 GB, job `Miles-Away`, started in another agent's session). Main archive `C:\Users\pceci\Videos\DJ-Blend-PoC` is 21 GB.
- Disk: C: 35 GB free of 476 GB (93% used); D: 5.2 TB free. Large new caches should go to D:.
- dj-mix cache (`%LOCALAPPDATA%\dj-mix\cache`, analysis DB + `stems\`) is 1.3 GB.
- DJ env: torch/torchaudio 2.8.0+cpu, librosa 0.11.0, numpy 2.2.6, scipy 1.15.3, soundfile 0.13.1, Beat This. Bare `python` is not this env.
- Seven listening-feedback/ratings files exist in separate formats (`ratings.jsonl` per automix job, `listening-feedback.jsonl` in Nine Ball/Zach jobs, HANDOFF prose).

### Automix reproducibility gaps (confirmed in code)
1. `automix_draft.analyze` caches as `analysis_<name[:40]>_<size>_<period>.json`; beats as `beats_<name[:40]>_<size>.json`. A different recording with the same name prefix and size reuses the wrong analysis. No analyzer version in the key.
2. `automix_draft.separate` reuses `<tag>_<stem>.wav` whenever the four files exist. Drafting a different song into the same job folder silently reuses the old song's stems. No model identity, no validation.
3. `automix.prepare_source` keys stretched sources by path, size and mtime; output written in place (a crash leaves a partial file that is reused).
4. Run ID = SHA-1 of the spec settings only. Same spec with changed source audio, kit samples or renderer code gets the same ID; `runs/<id>` is created with `exist_ok=True` and overwritten.
5. dj-mix (`.agents/skills/dj-mix/scripts/analysis.py`) already does this properly: SHA-256 identity, versioned analysis rows, stem receipts with model-weight hash and per-stem hashes, verified before reuse. This is the pattern to reuse.

### Canonical entry points
- `dj-poc/automix.py` (draft, words, render, score, rate, next): the main song pipeline; JSON spec in, run folder out.
- `.agents/skills/dj-mix/scripts/dj_mix.py`: two-track planning/rendering with hash-validated caches.
- `.claude/skills/score-video/scripts/library.py`: the music catalog (SQLite + CLAP retrieval). Phase 1 and 2 extend this database rather than adding another.
- Per-job scripts in archive folders: preserved as history, not reused as code.

## Prioritized issues
1. Source identity: specs and the catalog point at a location that no longer exists; nothing maps old paths to content. (Phase 1)
2. Cache safety in automix: name/size keys can reuse the wrong song's analysis or stems. (Phase 1)
3. Render identity: run IDs do not identify sources, renderer or tools; completed runs can be overwritten. (Phase 1)
4. Feedback scattered across formats; one placeholder rating can influence `next`. (Phase 8; flag now)
5. Passage-level discovery, arrangement intent and drop design (Phases 3-5) depend on 1-4.

## Phase 1 stages and acceptance

**1a. Recording registry** (`dj-poc/recordings.py`, tables in the score-video library DB)
- `recordings` (SHA-256 id, kind original/generated/render, kind basis, parent, format/codec/rate/channels/duration, size).
- `locations` (path, normalized path, recording, size, mtime, first/last verified, missing-since). Old locations stay as history.
- Import the 84 legacy `paths` rows as historical locations; scan `D:\Music` (DJ-Blends marked generated, with parent render found by hash in the archive where one exists).
- Accept: relocated sources resolve by content; a similarly named but different file is never substituted; a changed file at a known location is detected; duplicates share one recording.

**1b. Spec resolution** (`recordings.py resolve-specs`)
- Writes `<spec>.resolved.json` beside each historical spec with every source path mapped through identity and a `source_identity` block. Original specs untouched.
- Accept: all 76 occurrences resolve or are reported unresolved with the reason; no spec file is modified.

**1c. Automix cache safety**
- Analysis and beat caches keyed by source SHA-256 + analyzer identity + settings; cached JSON validated before reuse.
- Stems content-addressed (`draft/stems/<sha16>-<model>/`) with a manifest (source hash, model, settings, stem hashes), checked before reuse and written atomically. Old stems are never overwritten.
- Stretched-source cache keyed by content hash, written atomically.
- Accept: unchanged source reuses; same name + same size + different content does not; tampered stem is rejected and recomputed.

**1d. Render identity and immutability**
- Run ID covers the spec settings, SHA-256 of every source file and kit sample, renderer code hash and tool versions. `provenance.json` in every run records all of it plus the parent run.
- Rendering goes to a temporary folder and is renamed into place only when complete; an existing completed run is never rewritten.
- Accept: same spec + changed source gives a new ID; re-rendering an existing ID leaves its files untouched; a run can be traced to exact sources and settings.

Later phases (2-9) follow the brief; each starts only after the previous stage's acceptance tests pass.

## Unresolved uncertainties
- Which DJ-Blends exports correspond to which archive runs: only byte-identical copies can be linked automatically; re-encoded exports stay `parent = unknown`.
- Whether legacy stems in job folders (no manifest) are still valid: they cannot be verified, so new drafts will not reuse them. Re-drafting an old job re-separates once.
- The Miles-Away job on D: was started by another session; I have not modified it.
- No local listening capability: all musical judgments remain Pete's.

## Phase 1 status (2026-12-01)

Implemented, uncommitted on `feat/dj-speech` (commit not authorized yet).

| Stage | Result |
|---|---|
| 1a registry | `dj-poc/recordings.py`; tables `recordings`, `locations` added to the score-video catalog (backup: `library.sqlite3.pre-identity-2026-11-30.bak`). 84 legacy paths kept as history; `D:\Music` 97 recordings (89 original, 8 generated); archives registered as derived (572). `repair-catalog` re-pointed score-video to `D:\Music`: it loads 84 recordings with no re-analysis; the 5 Haligan EP tracks still need a score-video analysis run; DJ-Blends excluded from retrieval. |
| 1b specs | 24 historical specs, 198 audio references: all resolve by content (190 relocated, 8 at path), 0 unresolved. `spec.resolved.json` beside each; originals untouched. |
| 1c caches | Analysis/beats keyed and validated by source hash + analyzer/tracker identity; stems content-addressed with manifest; instrumental bed named by stem hashes; stretched sources keyed by content + Rubber Band build; all written atomically. |
| 1d renders | `render_id` covers settings, source and kit bytes, code, tools, libraries. Runs written to `.partial` then renamed; `provenance.json`; existing completed runs never rewritten; `next --write` records `parent_run`. |

Verified on real data: the We Coming rev-4 resolved spec rendered from its new locations (`D:\Videos\DJ-Blend-PoC\_verification\identity-2026-12-01\We-Coming\runs\0df10e5d70bd`), a second render returned it untouched, provenance lists all inputs. It differs from historical run `6cba9b9d8c` by −26.4 dB (renderer changes in `a32fbe6`), so historical runs are not reproducible with current code; their audio files remain the reference for their ratings.

Found during Phase 1:
- The archive moved from `C:\Users\pceci\Videos\DJ-Blend-PoC` to `D:\Videos\DJ-Blend-PoC-from-C-20261130` during this session (not by this agent). Specs' job-folder stem paths broke a second time and were re-resolved through the hashes recorded in the first resolution.
- `dj-poc/automix_kit_vcsl.json` pointed at the old archive; samples_dir updated to the D: path. The samples should eventually move somewhere that is not a job folder.
- The placeholder rating (`Trio-Holocene-RioGrande-M83-01\automix\ratings.jsonl`, "your note here") is still counted by `next`; exclusion is Phase 8 work.
- One full-suite run had a transient `render_info.json` FileNotFoundError in a temp folder that did not reproduce in three later runs. Cause unknown.

Next: Phase 2 (catalog: analyses, transcripts, feedback and render records in the same database), starting with feedback records, since the placeholder rating and scattered feedback affect every later phase.

## Phase 2, first slice: listening feedback (2026-12-01)

Phase 1 re-verified first: `db9d539` is committed (one commit ahead of the fork), registry status 89 original /
8 generated / 572 derived recordings, 0 without a current file; full dj-poc suite OK.

Built (uncommitted): `dj-poc/feedback.py`, tables `renders`, `render_sources`, `feedback` in the same score-video
catalog (backup `library.sqlite3.pre-feedback-2026-12-01.bak`). Feedback is append-only and tied to the SHA-256 of
the exact file heard; sources are original recordings by content; statuses approved / rejected /
partially_improved / no_verdict / unreviewed; ratings only when explicitly given; categories carry who assigned
them (agent categories are hypotheses).

| Acceptance (brief, Phase 8) | Result |
|---|---|
| A rejected pairing is remembered | `automix draft` refuses a combination containing one unless `--revisit "<what changed>"`; real check: Nine Ball × Tsunami and 28 × Offshore × Beyond Beliefs blocked; Al Green × The xx passes (v2 heard as "sits together" after v1's rejection) |
| Structural complaints lead to structural revisions | `automix next` will not use a rejected render, or one whose feedback names anything beyond vocal level, as its tuning base; it lists why |
| Numeric tuning cannot silently override explicit feedback | Same gate; the placeholder rating no longer counts (`automix_ratings.history` ignores it; Trio `next` now proposes nothing instead of tuning from it) |
| Next session recovers the latest approved baseline | `feedback.py baseline` returns only a render with its own approval; today there is none, and it says so |

Imported: 9 rows from logs (2 ratings, one of them the excluded placeholder; 7 listening-feedback lines), 7 rows of
feedback that existed only in HANDOFF prose (`docs/plans/feedback-import-2026-12-01.json`, wording as HANDOFF
quotes it), sources for 13 renders. Tests: `test_feedback.py` (17); full dj-poc suite 189 OK.

Open:
- Categories on imported rows are my reading (categories_by=agent), not Pete's.
- Zach-28 runs link 28, Offshore and Beyond Beliefs; the Narrator speech source did not link (its spec path is a
  stem in another job). Speech roles do not define pairings, so this does not change the gate.
- Remaining Phase 2 tables (versioned analyses, beat/tempo maps, harmonic windows, phrases, transcripts, stem
  observations, candidate history) are not built yet.
- `AUTOMIX.md` does not yet document `--revisit`; another session was editing the draft code at the same time,
  so automix docs were left alone.

## Phase 2, analysis records (2026-12-01)

Plan: `docs/plans/2026-12-01-0702-feat-catalog-analysis-records-plan.md`. Module `dj-poc/catalog.py` adds tables
`analyses`, `claims`, `stems`, `transcripts`, `candidates`, `candidate_members` to the same score-video catalog;
arrays go to a hash-checked store beside it (`%LOCALAPPDATA%\score-video\store\`). `automix draft` now records
its analyses and stems there. Catalog backup before the real import: `library.sqlite3.pre-catalog-2026-12-01.bak`.

Real import (both D: archives, dj-mix cache, score-video tracks):

| Source | Result |
|---|---|
| Draft caches (legacy name/size) | 21 analyses + 21 beat lists imported, each verified by current file size; 2 skipped (`Nine-Ball-Preview-01/under.wav`: old C: path never registered, so not matched by name) |
| dj-mix `analysis.sqlite3` | 21 rows imported read-only; 17 skipped (excerpts and stems not registered as recordings) |
| dj-mix stem receipts | 35 stems linked to their source with separator identity and stem-to-source levels; 4 receipts skipped (source not registered) |
| score-video `tracks` | 84 linked in place (CLAP vectors and tables untouched); 1 skipped (hash with no recording, known since Phase 0) |
| Transcripts | 6 linked by name + duration; 2 unlinked (Zach-28 `speech_vocals` has no audio file; Miles-Away transcript has no duration) |

Totals: 147 analyses for 96 recordings; 350 measured claims, 13,015 model-estimate claims, 0 human annotations.
Verified: the 71 source cache/receipt/transcript files, the dj-mix database and score-video's `tracks`,
`vectors` and `paths` were byte-identical before and after. Tests: `test_catalog.py` (23) plus 3 draft catalog
tests; full dj-poc suite 217 OK with the real catalog unchanged by the run.

Open:
- Key and section estimates are often weak (Nine Ball's dj-mix key confidence is 0.14); they are labelled as
  estimates, and Phase 3 decides how much to trust them per passage.
- No human annotations exist yet; `catalog.py annotate` is the entry point when Pete corrects a key, downbeat
  or lyric.

## Phase 3: phrase and harmonic alignment (started 2026-12-01)

Stages, each with its own acceptance before the next:

| Stage | What | Acceptance |
|---|---|---|
| 3a timing | `dj-poc/passage.py`: per-passage local BPM, half/double readings against a target tempo, beat-interval jitter, drift start->end, meter/downbeat consistency, from beats already in the catalog. Verdict `reliable` / `unreliable` with reasons; never a silent default. | The xx "Intro" 0-37 s (the grid that broke Al Green v1) is unreliable and 40-120 s reliable; Nine Ball's opening is flagged. |
| 3b phrases | Cut checks against whole transcript lines and their tails, pickups relative to the next downbeat, dead air inside speech slots, transcript confidence; local transcription through the installed faster-whisper (whisper-writer venv, model on D:). Silence alone never defines a boundary. | We Coming renders Pete called "cut awkwardly" / "not natural" (3b5fc233f3, b1da477e07) and fa585fc96a are flagged; the word-placed 68d6179d87 (rated 4/5) passes. |
| 3c harmony | Chord movement across the full overlap, bar by bar, after the planned transposition; same key with clashing movement is not accepted. | Regression on known pairs (Passionfruit B major vs Rio Grande C# major clash). |
| 3d competing lead | Vocal/melodic activity of both passages in the overlap. | TBD with 3c. |

### Phase 3a + 3b status (2026-12-01)

Built on branch `feat/dj-phase3-alignment` (off `feat/dj-speech`): `dj-poc/passage.py` (timing, check_cut,
complete, dead_air, pickup, transcript_confidence, check_spec; CLI `timing`, `check`), `dj-poc/fw_transcribe.py`
plus `automix_words.transcribe_local` / `automix.py words --local`, fixtures `dj-poc/fixtures/passage_regressions.json`
(timings only, no lyrics), `test_passage.py` (17).

| Acceptance | Result |
|---|---|
| Known pickup and phrase-cutting failures become regression cases | We Coming 3b5fc233f3 ("cut awkwardly"), b1da477e07 ("not natural") and fa585fc96a cut through sung lines and are flagged; 68d6179d87 (rated 4/5) passes its sung slots. The Deion closing slot's 8.03 s of dead air is flagged. On the real spec the check also finds the bar-12 Freeman cut that stops mid-sentence, already noted in HANDOFF. |
| Unreliable meter or tempo is surfaced | The xx "Intro" 0-37 s unreliable (interval spread 0.315), 40-120 s reliable at 100 BPM; Nine Ball 0-37 s unreliable. Real specs: the Offshore bed span under the We Coming verses and the Slide bed opening under Miles Away are reported unreliable by the tracked beats although draft's onset fit called them steady; the report shows the disagreement instead of choosing. |
| Complete passages remain intact | `complete()` returns whole lines plus tails up to the next words; `check_spec` uses the renderer's own pads (`automix.VOCAL_DEFAULTS`, `automix.SPEECH_DEFAULTS`). |
| Local transcription, no upload | faster-whisper medium on a 36 s Deion excerpt: 57 words in 42 s; last word 35.32 s vs Scribe 35.34 s. |

Not yet: the check is a command, not part of render or the scorecard; pickups are measured by a function but not
yet reported per slot (vocal sources are often not beat-locked); 3c harmony and 3d competing lead are next.

### Phase 3c status (2026-12-01)

`passage.harmony` / `bar_chroma` / `passage.py harmony` (commit `fc26178`): bar-by-bar fit after the planned
transposition, scoring only the dissonance sounding both adds. Synthetic: the same C major progression one bar
apart is rejected; real audio (The xx "Intro" against itself): in step 0/16 bars clash, two semitones off 11/16
(rejected), corrected shift 0/16. Major-second weight 0.7 set on that one song: provisional.

Not met yet: draft still accepts a key match on its own. The harmony check is a command and a function; it is
not yet run on a spec's actual overlaps (vocal slot over bed, hook over drop) or used to refuse a draft. That
wiring, pickups reported per slot, and 3d competing lead are the next steps.

### Phase 3c on real overlaps (2026-12-01)

`passage.overlap_harmony(spec)` compares the sung part of every bar a vocal line touches (at least one beat) with
the harmonic sources under it (not drums), each at its planned pitch shift, grouped "bed" and "drop".
`passage.py check` reports it; `automix draft` refuses a clash (spec kept as `spec.rejected.json`, exit 3) unless
`--allow-clash "<reason>"`, which is stored in the spec notes.

Real renders (archive paths remapped for this evaluation only):

| Render | Pete | Vocal over bed | Vocal over drop |
|---|---|---|---|
| We Coming 68d6179d87 | 4/5 | ok, 2/10 bars | ok, 0/3 |
| We Coming b1da477e07 | cut complaints | - | ok, 2/26 |
| Zach 28 0b2f296871, b276fbb4c8 | rejected | clash, 8/23 | clash, 2/8 |
| Miles Away (no waves) | rejected | clash, 7/24 | clash, 7/19 |
| Draft-Trio-01 | unrated | clash, 7/19 | ok, 2/25 |
| Draft-Trio-02 | unrated | ok, 2/12 | clash, 13/25 |
| Closer to the Stars 2570d205b1 | "underwater", no harmony verdict | clash, 7/25 | clash, 11/42 |
| Price of an Inch bbb158207c | unrated | clash, 4/10 | clash, 6/13 |

The rated renders agree with the check, but that is three verdicts; the weighting is still provisional and
the gate may refuse drafts Pete would like. `--allow-clash` is the way through, with the reason recorded.

### Phase 3 pickups per slot and 3d competing lead (2026-12-02)

- `passage.slot_pickups`: for a beat-locked vocal, the source downbeat each placed line leads into (from the
  original song's tracked downbeats) and whether it lands on a mix bar line (tolerance 0.25 beat). Real specs:
  Draft-Trio-02, Closer to the Stars 2570d205b1 and Miles Away place every line's downbeat on the bar; in
  Draft-Trio-01, 13 of 15 Holocene lines land about two beats (half a bar) off. HANDOFF already recorded that
  Holocene's bar phase rested on a 2-to-1 tracker vote: draft's phase and the tracked downbeats disagree there,
  and the check now says so. That render is unrated. We Coming and Zach 28 vocals float (not beat-locked).
- `passage.competing_lead(run)`: on a rendered run's lanes, per sung bar, music level against the voice in
  300-3400 Hz (masked when within 3 dB) and a moving melodic line in the music near the voice's level (pyin
  note changes; a held chord is not a line). Real runs: Closer 2570d205b1 ("underwater"), its dry rework,
  We Coming 68d6179d87 (4/5), Zach 28 (rejected) and Miles Away (rejected) are all clear, the music a median
  8-12 dB under the voice in its range. "Underwater" described the vocal's own processing, not the music; no
  feedback in the archive names a competing lead, so this check has no listening verdict to confirm it yet.
- Both are in `passage.py check`; `passage.py lead <run>` runs the lead check alone.

## Phase 4, first slice: bed passage discovery (2026-12-04)

Why: Draft-Trio-01's Rio Grande bed clashed with the Holocene vocal (Pete 3/5, "chords clash"). Fixing it by
pitch alone was the wrong lever: -5 st cleared the clash count and Pete heard it as "processed" (4/5); +4 st
passed the clash count (3/18) but failed the render scorecard's key share (verses 0.46/0.51). The two harmony
measures disagreed, and only a pitch shift was ever searched.

- `passage.find_bed(spec, source, max_shift=2)`: the spec's placed voice against every whole-bar stretch of the
  bed recording. All of the source's bed entries move together, so their shape is kept. Shifts are limited to
  +-2 st. Each candidate gets the same bar-by-bar clash count as `overlap_harmony` (via the shared
  `_sung_bars`) and the bed's key share on `scale_pcs`. It passes only when both pass (key share >= 0.55, the
  scorecard gate). Ranking: passing, then smallest shift, then fewest clashing bars. The top candidates also get
  the scorecard's constant-grid check on their stretch, and a stretch the grid does not hold is demoted.
- `passage.apply_bed(spec, cand)`: a new spec. It moves every bed `from_bar` and level `ref_bars` (source bars),
  sets `pitch_st`, and sets `excerpt`/`check_grid` to cover the new stretch. The input spec is untouched.
- CLI: `passage.py find-bed <spec> [--max-shift 2] [--top 10] [--no-grid] [--write <new spec> [--pick N]]`.
  It never overwrites an existing file.
- Tests (`FindBed`, synthetic chords):
  - finds the fitting stretch;
  - prefers no shift over a shift;
  - never exceeds the shift limit, and says when nothing fits;
  - keeps candidates inside the file;
  - fails a candidate on key share even when no bar clashes;
  - moves every bar reference and leaves the input spec unchanged.
- Draft-Trio-01 rev 4 (`spec-v4.json`, run d666035b79d1):
  - The top pick moves the bed 43 bars earlier, to 332.7-421.6 s, at 0 st. It has 0 of 22 sung bars clashing,
    bed key share 0.977 and grid drift 2 ms.
  - `check`: 0 of 18 bed bars clash.
  - Scorecard PASSED: verse key share 0.96/0.91 (rev 2 0.78/0.76; rev 3 0.46/0.51).
  - Caveat: the stretch is a sustained, drumless passage. The beat tracker found 0-4 beats there, and the
    scorecard's beat offset in the intro and verses is a warning (36-50 ms, with no clear pulse to lock to).
  - Pete listened: "Sounds very good", rated 5/5 (2026-12-04). A rating, not an approval.
- Open: find-bed searches one recording. Searching other library songs for a bed is the next slice. Its judged
  bar count (22) includes the build bars where the drop also plays, which `check` files under "drop".
