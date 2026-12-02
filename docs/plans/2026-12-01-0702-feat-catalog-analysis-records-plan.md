---
title: Catalog Analysis Records - Plan
type: feat
date: 2026-12-01
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# Catalog Analysis Records - Plan

## Goal Capsule

- **Objective:** When Pete or an agent starts a new song, everything already measured or estimated about each recording (tempo, beats, key, chords, sections, stems, lyrics) is found in one catalog with its source and certainty, so nothing is re-analysed by accident and no estimate is presented as fact.
- **Means:** extend the score-video catalog with analysis, observation, transcript, stem and candidate records keyed by recording SHA-256, payloads in a content-addressed file store (KTD1, KTD2, KTD3).
- **Authority:** Pete's DJ Lab brief (Phase 2) and the settled decisions in Key Technical Decisions; this plan's R-IDs govern product behavior, KTDs govern mechanism.
- **Execution profile:** one PR on `feat/dj-speech`; units in order U1 to U6; tests with the DJ env interpreter.
- **Stop conditions:** stop if an import would modify or delete an existing cache, spec, render or the dj-mix database; stop if a write would need a schema change to the score-video `tracks`, `vectors` or `paths` tables.
- **Finishes and ships:** `ce-work` implements; the calling `lfg` run reviews and opens the PR. Merging stays with Pete.

---

## Product Contract

### Summary

Add a `catalog` module to dj-poc that records versioned analyses per recording in the existing score-video SQLite catalog, with every stored claim labelled by kind. Import the analyses, beat caches, stems and transcripts already on disk without re-running anything, and make `automix draft` record its own analyses and stems there. A single query returns what is known about a recording, including its feedback history.

### Problem Frame

Analysis results sit in four unconnected places: per-job `draft/` JSON caches (21 analysis and 21 beat files on D:, plus 5 older name-keyed files), the dj-mix `analysis.sqlite3` (34 rows, only 5 of them library recordings), score-video's `tracks` table (85 rows), and ElevenLabs transcripts in job `words/transcripts/` folders named by file stem. Each new job re-analyses because nothing finds the earlier result, and the archive move on 2026-11-30 showed that path-keyed files are lost when folders move. Key, meter and section values are stored as bare numbers, so a later phase cannot tell an estimate from a measurement. Phases 3 and 4 (phrase alignment, passage discovery) need this history to rank passages and avoid repeating backings.

### Requirements

**Recording facts**
- R1. Every analysis is stored against the recording's SHA-256 with its analyzer name, version and settings; a second file with the same bytes finds the same analyses.
- R2. Every stored claim carries one kind: `measured`, `model_estimate`, `human_annotation` or `agent_hypothesis`; key, chord, meter, tempo, beat and section values are never `measured`.
- R3. Claims that depend on a time span (harmonic windows, sections, phrases, transcript lines) store their span in seconds on the recording's own clock.
- R4. A human annotation never overwrites an estimate; both are kept and the annotation is returned first.

**Existing evidence**
- R5. Existing automix draft caches, dj-mix analyses, score-video tracks, stem receipts and transcripts on disk are imported or linked without re-running analysis and without modifying their source files.
- R6. An imported item whose recording cannot be verified by content is reported and skipped, never attached to a similarly named recording.

**Ongoing capture**
- R7. `automix draft` records each new analysis and each new stem set in the catalog as it produces them.
- R8. Candidate pairings proposed for a brief can be recorded with their passages, roles and reason, and a recording's pairing history combines these with rendered pairings and their feedback.

**Retrieval**
- R9. One query, by file path or SHA-256, returns a recording's kind (original, generated, derived), locations, analyses, claims grouped by kind, stems, transcripts, pairing history and latest feedback, in a later session with no job folder needed.

### Acceptance Examples

- AE1. **Covers R1, R9.** Given two copies of one MP3 in different folders, when either is queried, the same analyses are returned and the result lists both locations.
- AE2. **Covers R2.** Given an imported dj-mix analysis with `key_confidence` 0.74, when it is queried, the key appears as a `model_estimate` with confidence 0.74, not as a measured fact.
- AE3. **Covers R9.** Given a DJ-Blends export, when it is queried, its kind is `generated` and it does not appear in a query for original sources.
- AE4. **Covers R6.** Given a transcript named `vocal_vocals.json` whose job stem no longer exists or whose duration differs from the candidate audio by more than 0.1 s, when transcripts are imported, it is reported as unlinked.

### Key Decisions

- **One catalog, not a new database.** Governs R1, R9. (session-settled: user-directed — chosen over a new database service or second catalog: Pete's brief requires one connected catalog.)
- **Kinds are explicit and estimates never become facts.** Governs R2, R4. (session-settled: user-directed — chosen over a single confidence number per value: Pete's brief forbids storing uncertain key, chord, meter or section estimates as facts.)
- **Foundation only; no new processing tools.** Governs R5, R7. (session-settled: user-directed — chosen over adding faster-whisper wiring, BS-RoFormer or new trackers now: Pete's brief says complete and validate the foundation before adding processing tools.)

### Scope Boundaries

- Not built: re-analysis of the library, new trackers or separators, local transcription (Phase 3 and 6).
- Not built: passage scoring or discovery ranking (Phase 4); this plan only stores the history those phases read.
- Not built: a UI. Retrieval is a CLI and a Python function.
- Considered and not built: a background sync that watches job folders. Imports are explicit commands; a missed import is visible in `catalog.py status` counts. Would change if Pete starts jobs outside automix often enough that manual import is forgotten.
- Considered and not built: copying dj-mix's `analysis.sqlite3` rows out of that database's control. Payloads are copied into the store; the dj-mix database is read only and stays the dj-mix skill's cache.

#### Deferred to Follow-Up Work

- Indexing the 5 Haligan EP tracks with score-video (needs that indexer's CPU time, not code).

### Assumptions

- Score-video's `tracks.data` JSON is linked in place (row reference) rather than copied, because it already lives in the same database and its readers depend on it.
- Old name-and-size keyed caches (`analysis_<name>_<size>_x.json`) are imported only when their recorded `file` path resolves by content through `recordings.resolve`, and are marked with an identity basis of `legacy name/size cache`.
- ElevenLabs Scribe transcripts are `model_estimate`; word timing for sung lyrics is uncertain until checked.
- A job's transcript is linked to audio by file stem inside the same job folder or `D:\Music`, accepted only when `audio_duration_secs` matches the candidate within 0.1 s; this is a name-plus-duration check, recorded as such.

---

## Planning Contract

### Key Technical Decisions

- KTD1. **Tables live in `library.sqlite3` beside `recordings`, `feedback` and score-video's tables; score-video's own tables are not altered.** Instantiates the one-catalog Key Decision (Governs R1, R9). (session-settled: user-directed — chosen over a new database service or second catalog: Pete's brief requires one connected catalog.)
- KTD2. **Arrays live in a content-addressed JSON store next to the catalog (`%LOCALAPPDATA%\score-video\store\<sha256[:2]>\<sha256>.json`); rows hold the file's SHA-256 and the reader verifies it.** The one exception is a score-video analysis (KTD6): its row holds a reference to the `tracks (hash, version)` row instead of a store hash, because that payload already lives in the catalog. Beat lists, chroma frames and word lists are thousands of values; the store survives job-folder moves, which path references did not on 2026-11-30. (session-settled: user-directed — chosen over arrays or blobs inside SQLite: Pete's brief says keep large arrays outside SQLite and store references and hashes.)
- KTD3. **Two record levels: `analyses` (one run of an analyzer on a recording: analyzer, version, settings, payload hash, source of import) and `claims` (small queryable values or spans: field, value, kind, confidence, span, analysis id or author).** Phases 3 and 4 query claims (key, BPM, meter, sections) without loading payloads; payloads keep the full arrays. A per-field table design (one table for beats, one for chords, ...) was rejected because every analyzer reports different fields and each new one would need a migration.
- KTD4. **Kind is assigned by a code table keyed on analyzer field, not by the importer case by case.** Unknown fields default to `model_estimate`, so a new field can never silently become `measured` (R2). Measured: duration, loudness, true peak, sample rate, channels, bar levels computed from samples.
- KTD5. **Recording identity comes from `recordings.py` (SHA-256); an import whose recording is not registered is skipped and reported.** (session-settled: user-directed — chosen over path or filename keys: the library moved from C: to D: and names collide.) Instantiates R6.
- KTD6. **Existing CLAP embeddings, `tracks`, `vectors` and `paths` stay untouched; score-video analyses are linked by `(hash, version)` and their claims extracted read-only.** (session-settled: user-directed — chosen over rebuilding retrieval: Pete's brief says preserve existing embeddings and semantic retrieval.)
- KTD7. **Candidate history is its own table (`candidates`, `candidate_members`), and pairing history is a query that unions it with `render_sources` plus feedback.** Rendered pairings are already recorded by `feedback.py`; copying them would create two owners of the same fact.
- KTD8. **`automix_draft` records into the catalog through one call after each cache write; a catalog failure prints a warning and the draft continues.** The JSON cache is still written first, so a failed catalog write loses nothing that `catalog.py import` cannot recover later. Draft tests point the catalog at a temporary database through `DJ_LIBRARY_DB`.

### High-Level Technical Design

```mermaid
flowchart TB
  subgraph Existing["Existing evidence (read only)"]
    A[draft/analysis_*.json and beats_*.json]
    B[dj-mix analysis.sqlite3]
    C[score-video tracks]
    D[stem manifests and stems.json receipts]
    E[words/transcripts/*.json]
  end
  subgraph Catalog["library.sqlite3"]
    R[recordings + locations]
    AN[analyses]
    CL[claims]
    ST[stems]
    TR[transcripts]
    CA[candidates + candidate_members]
    FB[renders + render_sources + feedback]
  end
  S[(content-addressed store)]
  A --> AN
  B --> AN
  C -. linked by hash,version .-> AN
  D --> ST
  E --> TR
  AN --> CL
  AN --> S
  TR --> S
  TR --> CL
  R --- AN
  R --- ST
  R --- TR
  R --- CA
  R --- FB
  Q[catalog.py show] --> R
  Q --> CL
  Q --> FB
```

### Sequencing

U1 creates the schema, store and kind table that every other unit uses. U2 and U3 import existing evidence and can be built in either order after U1. U4 adds candidates and the history query. U5 hooks automix draft. U6 adds the CLI, runs the real import and records results.

---

## Implementation Units

### U1. Catalog schema, payload store and claim kinds

- **Goal:** create the tables, the content-addressed store and the field-to-kind table, with record and read functions.
- **Requirements:** R1, R2, R3, R4; KTD1 to KTD4.
- **Dependencies:** none.
- **Files:** `dj-poc/catalog.py` (new), `dj-poc/test_catalog.py` (new).
- **Approach:**
  1. Tables `analyses`, `claims`, `stems`, `transcripts` created through `recordings.connect`, following how `feedback.connect` extends the same database.
  2. Store writes are atomic (temp file then rename) and idempotent by hash; reads verify the hash and raise on mismatch.
  3. `record_analysis` takes recording id, analyzer, version, settings, payload, source label; it stores the payload, inserts the analysis once per `(recording, analyzer, version, settings hash)`, and derives claims through the kind table.
  4. `annotate` adds a `human_annotation` claim with author and span; `facts` returns claims ordered annotation, measured, estimate, hypothesis.
- **Patterns to follow:** `dj-poc/feedback.py` (connect, append-only rows, `_row`), `dj-poc/recordings.py` (`file_sha256`, `_put_location`), atomic write in `automix_draft._write_atomic`.
- **Test scenarios:**
  - Recording an analysis twice with identical inputs leaves one analysis row and one store file.
  - Two files with identical bytes registered at different paths return the same analysis (Covers AE1).
  - A `key` field with confidence 0.74 is stored as `model_estimate` with that confidence (Covers AE2).
  - An unknown field `foo` is stored as `model_estimate`.
  - `duration` and `lufs` are stored as `measured`.
  - A tampered store file raises on read instead of returning data.
  - A human annotation on `downbeat_offset` is returned before the estimate and the estimate is still present.
  - A section claim keeps its start and end seconds.
- **Verification:** all scenarios pass; score-video `tracks`, `vectors` and `paths` row counts are unchanged by the test database setup.

### U2. Import analyses and stems already on disk

- **Goal:** bring existing analyses and stem sets into the catalog without re-running analysis.
- **Requirements:** R5, R6; KTD5, KTD6.
- **Dependencies:** U1.
- **Files:** `dj-poc/catalog.py`, `dj-poc/test_catalog.py`.
- **Approach:**
  1. Draft caches: content-keyed `analysis_*`/`beats_*` files carry `source_sha256`, analyzer and tracker; import as-is. Older `*_x.json` files resolve their `file` field through `recordings.resolve` and carry identity basis `legacy name/size cache`.
  2. dj-mix: read `analysis.sqlite3` read only; one analysis per row with analyzer `dj-mix` and its version string; rows whose hash is not a registered recording are counted and skipped.
  3. score-video: one analysis row per `tracks (hash, version)` that points at the row instead of copying the payload; claims extracted from its JSON.
  4. Stems: automix `draft/stems/*/manifest.json` and dj-mix `stems/*/stems.json` receipts become `stems` rows (source recording, stem name, stem recording hash, separator identity, receipt hash); stem files are registered as `derived` recordings with `parent` set to the source.
  5. Every import is idempotent and reports imported, already present and skipped with reason.
- **Patterns to follow:** `feedback.import_ratings_log` (idempotent by source, report counts), dj-mix `_stem_cache_hit` for the receipt fields.
- **Test scenarios:**
  - A content-keyed draft cache imports once; importing again adds nothing.
  - A legacy `*_x.json` whose `file` resolves imports with the legacy identity basis.
  - A legacy cache whose `file` cannot be resolved is reported skipped and nothing is attached to a same-named recording.
  - A dj-mix row for an unregistered hash is skipped and counted.
  - A score-video track row is linked and its key appears as a `model_estimate` claim, with the `tracks` row unchanged.
  - A stem receipt creates stem rows whose stem recordings have the source as parent.
  - Source cache files, the dj-mix database and score-video tables have identical bytes or row contents before and after import.
- **Verification:** scenarios pass; a dry count on the real archive matches the number of cache files found.

### U3. Import transcripts with word timing

- **Goal:** link the ElevenLabs transcripts on disk to verified audio and store their words and lines.
- **Requirements:** R3, R5, R6.
- **Dependencies:** U1.
- **Files:** `dj-poc/catalog.py`, `dj-poc/test_catalog.py`.
- **Approach:**
  1. For each `words/transcripts/<stem>.json`, candidate audio is `<job>/draft/<stem>.*`, `<job>/<stem>.*` or `D:\Music\<stem>.*`; accept only a candidate whose duration matches `audio_duration_secs` within 0.1 s.
  2. Store the full payload in the store; add a `transcripts` row (recording, engine `elevenlabs-scribe`, language, identity basis `name + duration`) and line claims from `automix_words.sentences` as `model_estimate` spans with their text.
  3. Unlinked transcripts are listed with the reason.
- **Patterns to follow:** `automix_words.sentences` and `load_lines` for line grouping.
- **Test scenarios:**
  - A transcript with matching name and duration links and produces line claims with start, end and text.
  - A transcript whose candidate duration differs by 0.5 s is reported unlinked (Covers AE4).
  - A transcript with no candidate audio is reported unlinked.
  - Re-importing does not duplicate rows.
- **Verification:** scenarios pass; every transcript found on the real archive is either linked or listed with a reason.

### U4. Candidate pairings and pairing history

- **Goal:** record proposed pairings and answer "how has this recording been paired before, and what did Pete think".
- **Requirements:** R8; KTD7.
- **Dependencies:** U1.
- **Files:** `dj-poc/catalog.py`, `dj-poc/test_catalog.py`.
- **Approach:**
  1. `candidates` (brief text, created, proposer, reason, status proposed/previewed/dropped, render artifact when previewed) and `candidate_members` (recording, role, passage start and end).
  2. `pairing_history(recording)` returns candidates containing it and rendered pairings from `render_sources`, each with the latest feedback state from `feedback.latest`.
- **Patterns to follow:** `feedback.rejected_pairings` for walking renders and pairing keys.
- **Test scenarios:**
  - A recorded candidate with two members and passages is returned by `pairing_history` for either member.
  - A rendered pairing with a rejection shows status `rejected` and Pete's wording in the history.
  - A recording used as the bed in three renders appears three times with role `bed`.
- **Verification:** scenarios pass.

### U5. Automix draft records its analyses and stems

- **Goal:** new drafts add their analyses and stems to the catalog as they are produced.
- **Requirements:** R7; KTD8.
- **Dependencies:** U1, U2.
- **Files:** `dj-poc/automix_draft.py`, `dj-poc/test_automix_draft.py`, `dj-poc/AUTOMIX.md`.
- **Approach:**
  1. After `analyze` writes its cache and after `separate` writes its manifest, call the catalog with the same record; a catalog error prints one warning line and the draft continues.
  2. The draft has the source file in hand and its hash verified, so it registers the file through `recordings.py` first when the catalog has never seen it (kind stays `unclassified` until a library scan classifies it); the KTD5 skip applies to imports of old caches, not to live drafts. Stem hashes come from the manifest rather than re-hashing the stems.
  3. `test_automix_draft` sets `DJ_LIBRARY_DB` to a temporary file for the whole module so tests never touch the real catalog.
  4. `AUTOMIX.md` gains a short note on the catalog and the `--revisit` flag.
- **Execution note:** another session edited `automix_draft.py` earlier today; re-read the file and `git status` before editing.
- **Patterns to follow:** existing cache-write sites in `automix_draft.analyze` and `automix_draft.separate`.
- **Test scenarios:**
  - Drafting with the stub tracker records one analysis for each of the three songs in the temporary catalog.
  - A second draft of the same songs adds no analysis rows.
  - A catalog pointed at an unwritable path prints a warning and the draft still returns a spec.
  - Drafting a song the catalog has never seen registers it and records its analysis.
- **Verification:** scenarios pass; full `test_automix_draft` suite passes; the real catalog file is unchanged by the test run.

### U6. CLI, real import and status

- **Goal:** make the catalog usable from the command line and load the real evidence.
- **Requirements:** R5, R9.
- **Dependencies:** U2, U3, U4.
- **Files:** `dj-poc/catalog.py`, `dj-poc/test_catalog.py`, `docs/plans/2026-11-30-dj-lab-production-system.md`.
- **Approach:**
  1. Commands: `import <roots>` (draft caches, stems, transcripts), `import-djmix`, `link-scorevideo`, `show <file|sha>`, `list --kind <kind>`, `status`. `list` and its Python function return recordings of one kind with a current location; it is the source query AE3 refers to.
  2. `show` prints kind, locations, analyses, claims grouped by kind, stems, transcripts, pairing history and latest feedback.
  3. Back up `library.sqlite3` before the first real import, run it on `D:\Videos\DJ-Blend-PoC-from-C-20261130` and `D:\Videos\DJ-Blend-PoC`, and record counts in the production-system plan.
- **Test scenarios:**
  - `show` on a generated DJ-Blends file reports kind `generated`, and `list --kind original` does not include it (Covers AE3).
  - `show` on a path that is not registered says so and exits non-zero.
  - `status` reports counts per table and per claim kind.
- **Verification:** scenarios pass; `show` on Zach Bryan "Nine Ball" lists its analyses, the rejected Tsunami pairing and its feedback; status counts match the import report.

---

## Verification Contract

| Check | Command or method | Applies to |
|---|---|---|
| Unit and acceptance tests | `%LOCALAPPDATA%\dj-mix\venv\Scripts\python.exe -m unittest test_catalog test_automix_draft test_feedback` in `dj-poc` | U1 to U6 |
| Full dj-poc suite | same interpreter, `-m unittest discover -p "test_*.py"` in `dj-poc` | before commit |
| Lint on changed files | `ruff check dj-poc/catalog.py dj-poc/test_catalog.py`; changed existing files must not gain findings over HEAD | before commit |
| Real data | catalog backup taken; `catalog.py status` after import; source caches, dj-mix DB and score-video tables unchanged (hash or row comparison) | U6 |

No repo-wide `scripts/check.py` gate exists; the commands above are the gate for this work.

## Definition of Done

- R1 to R9 each have a passing test or a recorded real-data check.
- The real catalog holds the imported analyses, stems, transcripts and links, with a backup taken first and counts recorded in `docs/plans/2026-11-30-dj-lab-production-system.md`.
- No existing cache, spec, render, dj-mix row or score-video row was modified.
- Abandoned or experimental code is removed from the diff.
- Listening approval remains only in `feedback.py`; nothing in this work reports musical quality.
