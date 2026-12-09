"""Acceptance tests for passage checks (DJ Lab Phase 3a timing, 3b phrases).

The regression cases are real failures, kept as timings only (no lyrics) in fixtures/passage_regressions.json:
  - The xx "Intro": its beat grid is broken for the first ~37 s. Al Green v1 was warped onto it and Pete heard
    "two separate recordings". The check must call that span unreliable and the rest reliable.
  - We Coming: the renders Pete called "cut awkwardly" (3b5fc233f3) and "not natural" (b1da477e07), and the
    next revision (fa585fc96a), cut through sung lines. The word-placed render he rated 4/5 (68d6179d87) did not.
  - We Coming: a Deion "closing line" slot held 2.6 s of speech and then 8 s of nothing.
"""
import json
import unittest
import unittest.mock
from pathlib import Path

import numpy as np

import automix_words as aw
import passage as ps

FIX = json.loads((Path(__file__).parent / "fixtures" / "passage_regressions.json").read_text())


def grid(bpm, seconds, start=0.0, per_bar=4):
    beats = list(np.arange(start, seconds, 60.0 / bpm))
    return beats, beats[::per_bar]


class Timing(unittest.TestCase):
    def test_the_xx_intro_opening_is_unreliable_and_its_body_is_reliable(self):
        b, d = FIX["xx_intro"]["beats"], FIX["xx_intro"]["downbeats"]
        head = ps.timing(b, d, 0.0, 37.0)
        body = ps.timing(b, d, 40.0, 120.0)
        self.assertFalse(head["reliable"])
        self.assertTrue(any("irregular" in r for r in head["reasons"]), head["reasons"])
        self.assertTrue(body["reliable"], body["reasons"])
        self.assertAlmostEqual(body["bpm"], 100.0, delta=0.5)

    def test_nine_balls_opening_is_flagged(self):
        t = ps.timing(FIX["nine_ball"]["beats"], FIX["nine_ball"]["downbeats"], 0.0, 37.0)
        self.assertFalse(t["reliable"])

    def test_a_steady_grid_is_reliable_and_a_half_time_target_picks_the_half_reading(self):
        b, d = grid(120, 60)
        t = ps.timing(b, d, 5, 55, target_bpm=60)
        self.assertTrue(t["reliable"], t["reasons"])
        self.assertAlmostEqual(t["drift_pct"], 0.0, delta=0.2)
        self.assertEqual(t["reading"]["name"], "half")
        self.assertAlmostEqual(t["reading"]["stretch_pct"], 0.0, delta=0.2)

    def test_tempo_drift_is_reported(self):
        # 120 -> 126 BPM across 60 s: each interval a little shorter than the last
        ibis = np.linspace(0.5, 60 / 126, 124)
        b = list(np.concatenate([[0.0], np.cumsum(ibis)]))
        t = ps.timing(b, b[::4], 0, b[-1])
        self.assertGreater(abs(t["drift_pct"]), 4.0)
        self.assertTrue(any("drift" in w for w in t["warnings"]), t["warnings"])

    def test_meter_comes_from_the_downbeats_and_mixed_bars_are_unreliable(self):
        b, _ = grid(120, 60)
        t3 = ps.timing(b, b[::3], 1, 59)
        self.assertEqual(t3["meter"]["beats_per_bar"], 3)
        mixed = sorted(set(b[::3][:10] + b[::4][8:]))
        t = ps.timing(b, mixed, 1, 59)
        self.assertFalse(t["reliable"])
        self.assertTrue(any("meter" in r for r in t["reasons"]), t["reasons"])

    def test_too_few_beats_is_unreliable_not_a_guess(self):
        b, d = grid(120, 60)
        t = ps.timing(b, d, 10.0, 11.0)
        self.assertFalse(t["reliable"])
        self.assertIsNone(t["bpm"])


class Phrases(unittest.TestCase):
    def setUp(self):
        self.lines = aw.sentences({"words": FIX["higher_love_words"]})

    def test_the_renders_pete_called_awkward_cut_through_lines_and_the_word_placed_one_does_not(self):
        # Each slot is judged by the cut it really makes, pads included, and must keep its last line's tail.
        for rid, expect_flag in (("3b5fc233f3", True), ("b1da477e07", True), ("fa585fc96a", True), ("68d6179d87", False)):
            rows = ps.check_slots(self.lines, FIX["we_coming_slots"][rid]["vocal"])
            issues = [i for r in rows for i in r["issues"]]
            self.assertEqual(bool(issues), expect_flag, (rid, issues))

    def test_completing_a_cut_takes_whole_lines_and_a_tail_up_to_the_next_words(self):
        line = self.lines[10]
        nxt = self.lines[11]
        got = ps.complete(self.lines, line["start"] + 0.5, line["end"] - 0.5)
        self.assertEqual(got["start"], line["start"])
        self.assertGreater(got["end"], line["end"])
        self.assertLessEqual(got["end"], nxt["start"])
        self.assertEqual(ps.check_cut(self.lines, got["start"], got["end"])["issues"], [])

    def test_a_speech_slot_that_runs_on_past_its_words_is_dead_air(self):
        words = FIX["deion_words"]
        closing = ps.dead_air(words, 32.64, 43.37)
        self.assertTrue(closing)
        self.assertGreater(closing[0]["seconds"], 7.0)
        self.assertEqual(ps.dead_air(words, 32.64, 35.8), [])

    def test_without_words_a_cut_is_unverified_rather_than_trusted(self):
        r = ps.check_cut(None, 10.0, 14.0)
        self.assertEqual(r["status"], "unverified")
        self.assertIn("silence", r["reason"])


class SpecCheck(unittest.TestCase):
    """check_spec judges each slot against the transcript of the voice it actually plays."""

    def test_a_slot_naming_another_speaker_is_judged_by_that_speakers_words(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            tr = d / "words" / "transcripts"
            tr.mkdir(parents=True)
            say = lambda s, e: {"type": "word", "text": "x.", "start": s, "end": e}   # noqa: E731
            (tr / "one.json").write_text(json.dumps({"words": [say(1.0, 2.0), say(10.0, 11.0)]}))
            (tr / "two.json").write_text(json.dumps({"words": [say(5.0, 6.0)]}))
            spec = {"out_dir": str(d), "sources": {"speech": {"file": "one.wav"}, "speech2": {"file": "two.wav"}},
                    "speech": {"source": "speech", "slots": [
                        {"at_bar": 0, "start": 1.0, "end": 2.0},
                        {"at_bar": 8, "start": 5.0, "end": 6.0, "source": "speech2"}]}}
            (d / "spec.json").write_text(json.dumps(spec))
            r = ps.check_spec(d / "spec.json", beats_for=lambda f: ([], [], ""))
            self.assertEqual(r["problems"], 0, ps.format_report(r))

    def test_a_transcript_of_the_original_recording_is_used_for_its_stem(self):
        # PR #3 review: draft accepts a transcript of the original song for its separated vocal; check must too.
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            tr = d / "words" / "transcripts"
            tr.mkdir(parents=True)
            (tr / "The Song.json").write_text(json.dumps({"words": [{"type": "word", "text": "x.", "start": 1.0, "end": 2.0}]}))
            spec = {"out_dir": str(d), "sources": {"vox": {"file": str(d / "draft" / "vocal_vocals.wav")}},
                    "notes": {"drafted_from": {"vocal": str(d / "The Song.mp3")}},
                    "vocal": {"source": "vox", "slots": [{"at_bar": 0, "start": 1.0, "end": 2.0, "pad_after_s": 1.5}]}}
            (d / "spec.json").write_text(json.dumps(spec))
            r = ps.check_spec(d / "spec.json", beats_for=lambda f: ([], [], ""))
            self.assertTrue(r["voices"]["vocal"]["transcript"])
            self.assertEqual(r["problems"], 0, ps.format_report(r))

    def test_a_source_in_three_four_used_as_four_four_is_flagged(self):
        # PR #3 review: a steady 3/4 grid passed because only tempo was compared; the renderer counts 4 per bar.
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            beats, _ = grid(120, 120)
            spec = {"out_dir": str(d), "beats_per_bar": 4,
                    "sources": {"bed": {"file": "bed.wav", "beat_s": 0.5, "offset_s": 0.0, "downbeat_index": 0}},
                    "beds": [{"sources": ["bed"], "at_bar": 0, "from_bar": 2, "bars": 16}]}
            (d / "spec.json").write_text(json.dumps(spec))
            r = ps.check_spec(d / "spec.json", beats_for=lambda f: (beats, beats[::3], "test"))
            self.assertFalse(r["timing"][0]["reliable"])
            self.assertTrue(any("3 beats" in x for x in r["timing"][0]["reasons"]), r["timing"][0]["reasons"])


def chord(*pcs, n=12):
    v = np.full(n, 0.02)
    for p in pcs:
        v[p % 12] = 1.0
    return v


C, G, AM, F = chord(0, 4, 7), chord(7, 11, 2), chord(9, 0, 4), chord(5, 9, 0)


class Harmony(unittest.TestCase):
    """Phase 3c: the same key is not the same chords at the same time."""

    def test_the_same_progression_in_step_is_compatible(self):
        r = ps.harmony([C, G, AM, F] * 2, [C, G, AM, F] * 2)
        self.assertTrue(r["compatible"], r["reasons"])
        self.assertEqual(r["clashing_bars"], [])

    def test_chords_with_their_own_seconds_do_not_clash_with_themselves(self):
        # Found on The xx "Intro": several bars' strongest pitch classes hold a minor second (C-E-F, E-G#-A, from
        # passing notes), and the passage scored 9 of 16 bars "clashing" against itself because a bar's own
        # seconds were counted as a clash with the other passage.
        real = [chord(4, 9, 11), chord(0, 4, 5), chord(0, 5, 7), chord(4, 8, 9)]
        self.assertTrue(ps.harmony(real * 2, real * 2)["compatible"])

    def test_same_key_with_the_chords_a_bar_apart_is_not_accepted(self):
        # Both passages are plainly C major; the second moves one bar late (F-C-G-Am against C-G-Am-F).
        r = ps.harmony([C, G, AM, F] * 2, [F, C, G, AM] * 2)
        self.assertFalse(r["compatible"])
        self.assertTrue(any("clash" in x for x in r["reasons"]), r["reasons"])

    def test_the_planned_transposition_is_applied_before_comparing(self):
        d_major = [np.roll(x, 2) for x in (C, G, AM, F)]           # the same progression a tone higher
        self.assertFalse(ps.harmony([C, G, AM, F], d_major)["compatible"])
        self.assertTrue(ps.harmony([C, G, AM, F], d_major, shift_b=-2)["compatible"])

    def test_silent_bars_are_not_judged(self):
        quiet = np.zeros(12)
        r = ps.harmony([C, quiet, AM], [C, G, quiet])
        self.assertEqual(r["judged_bars"], 1)
        self.assertIsNone(r["compatible"])                          # too little evidence to call it either way


SR = 22050
HZ = {p: 261.63 * 2 ** (p / 12) for p in range(12)}          # C4 .. B4


def tones(pcs_per_bar, bar_s, sr=SR, amp=0.15):
    """A synthetic part: one chord (or note) per bar, sustained."""
    t = np.arange(int(bar_s * sr)) / sr
    return np.concatenate([amp * sum(np.sin(2 * np.pi * HZ[p % 12] * t) for p in pcs) / len(pcs) for pcs in pcs_per_bar])


class OverlapHarmony(unittest.TestCase):
    """The vocal line against what actually plays under it, bar by bar, with each source's planned pitch shift."""

    BAR = 2.0                                                    # 120 BPM, 4/4

    def make(self, bed_bars, pitch_st=0.0):
        import soundfile as sf
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        sf.write(d / "vocal.wav", tones([[0, 4, 7]] * 8, self.BAR), SR)           # sings C-E-G for 8 bars
        sf.write(d / "bed.wav", tones(bed_bars, self.BAR), SR)
        return {"bpm": 120.0, "beats_per_bar": 4,
                "sources": {"vox": {"file": str(d / "vocal.wav")},
                            "bed": {"file": str(d / "bed.wav"), "beat_s": 0.5, "offset_s": 0.0, "downbeat_index": 0, "pitch_st": pitch_st},
                            "drop_drums": {"file": str(d / "bed.wav"), "beat_s": 0.5, "offset_s": 0.0, "downbeat_index": 0}},
                "beds": [{"sources": ["bed"], "at_bar": 0, "from_bar": 0, "bars": 8},
                         {"sources": ["drop_drums"], "at_bar": 0, "from_bar": 0, "bars": 8}],
                "vocal": {"source": "vox", "slots": [{"at_bar": 0, "start": 0.0, "end": 8 * self.BAR, "offset_beats": 0.0}]}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_vocal_over_its_own_chord_is_compatible(self):
        r = ps.overlap_harmony(self.make([[0, 4, 7]] * 8))
        self.assertTrue(r["bed"]["compatible"], r)

    def test_a_bed_that_moves_to_a_clashing_chord_every_other_bar_is_not(self):
        r = ps.overlap_harmony(self.make([[0, 4, 7], [6, 10, 1]] * 4))   # C major / F# major
        self.assertFalse(r["bed"]["compatible"], r)

    def test_the_sources_planned_pitch_shift_is_applied(self):
        d_major = [[2, 6, 9]] * 8
        self.assertFalse(ps.overlap_harmony(self.make(d_major))["bed"]["compatible"])
        self.assertTrue(ps.overlap_harmony(self.make(d_major, pitch_st=-2.0))["bed"]["compatible"])

    def test_drums_are_not_judged_for_harmony(self):
        r = ps.overlap_harmony(self.make([[0, 4, 7]] * 8))
        self.assertNotIn("drop", r)


class FindBed(unittest.TestCase):
    """Phase 4: the same placed voice against every whole-bar stretch of the bed recording, at small shifts.

    Why: Draft-Trio-01's Rio Grande bed clashed with the vocal where the draft had put it. Fixing it by pitch
    instead (-5 st) cleared the clash and Pete heard it as "processed"; +4 st failed the key check. The search
    looks for a stretch of the same song that already fits, so the bed needs little or no shift."""

    BAR = 2.0                                                    # 120 BPM, 4/4

    def make(self, bed_bars, scale=(0, 2, 4, 5, 7, 9, 11), pitch_st=0.0):
        import soundfile as sf
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        sf.write(d / "vocal.wav", tones([[0, 4, 7]] * 8, self.BAR), SR)           # sings C-E-G for 8 bars
        sf.write(d / "bed.wav", tones(bed_bars, self.BAR), SR)
        return {"bpm": 120.0, "beats_per_bar": 4, "scale_pcs": list(scale),
                "sources": {"vox": {"file": str(d / "vocal.wav")},
                            "bed": {"file": str(d / "bed.wav"), "beat_s": 0.5, "offset_s": 0.0, "downbeat_index": 0,
                                    "pitch_st": pitch_st, "excerpt": [0.0, 16.0], "check_grid": [0.0, 16.0]}},
                "levels": [{"sources": ["bed"], "ref_bars": [2, 6], "rms_db": -22.0}],
                "beds": [{"sources": ["bed"], "lane": "music", "at_bar": 0, "from_bar": 0, "bars": 8}],
                "vocal": {"source": "vox", "slots": [{"at_bar": 0, "start": 0.0, "end": 8 * self.BAR, "offset_beats": 0.0}]}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_the_stretch_that_fits_without_a_shift(self):
        # Bars 0-7 move C major / F# major (clash every other bar); bars 8-15 hold C major under the C-E-G voice.
        r = ps.find_bed(self.make([[0, 4, 7], [6, 10, 1]] * 4 + [[0, 4, 7]] * 8), grid=False)
        best = r["candidates"][0]
        self.assertEqual((best["delta_bars"], best["shift_st"]), (8, 0), best)
        self.assertTrue(best["passes"], best)
        self.assertFalse(r["current"]["passes"], r["current"])           # where the draft put it does not fit

    def test_prefers_no_shift_to_a_shift_when_both_fit(self):
        # Bars 0-7 in D major fit only at -2 st; bars 8-15 in C major fit as they are.
        r = ps.find_bed(self.make([[2, 6, 9]] * 8 + [[0, 4, 7]] * 8), grid=False)
        best = r["candidates"][0]
        self.assertEqual((best["delta_bars"], best["shift_st"]), (8, 0), best)
        self.assertTrue(any(c["delta_bars"] == 0 and c["shift_st"] == -2 and c["passes"] for c in r["candidates"]))

    def test_never_shifts_more_than_allowed(self):
        # Only E major is on offer: it needs -4 st, beyond the 2 st limit, so nothing passes and it says so.
        r = ps.find_bed(self.make([[4, 8, 11]] * 16), max_shift=2, top=50, grid=False)
        self.assertTrue(all(abs(c["shift_st"]) <= 2 for c in r["candidates"]))
        self.assertFalse(any(c["passes"] for c in r["candidates"]), r["candidates"][:3])
        self.assertTrue(r["reasons"])

    def test_candidates_stay_inside_the_recording(self):
        r = ps.find_bed(self.make([[0, 4, 7]] * 16), top=50, grid=False)
        self.assertEqual(sorted({c["delta_bars"] for c in r["candidates"]}), list(range(0, 9)))

    def test_key_share_follows_the_specs_scale(self):
        # A G major voice over a G major bed: the bar-by-bar fit is perfect, but the spec's key is F# major, which
        # holds only B of the G-B-D triad. The key share must fail it.
        spec = self.make([[7, 11, 2]] * 16, scale=(6, 8, 10, 11, 1, 3, 5))
        import soundfile as sf
        sf.write(spec["sources"]["vox"]["file"], tones([[7, 11, 2]] * 8, self.BAR), SR)
        r = ps.find_bed(spec, grid=False)
        self.assertTrue(r["current"]["compatible"], r["current"])
        self.assertLess(r["current"]["key_share"], ps.KEY_SHARE_MIN)
        self.assertFalse(r["current"]["passes"])

    def test_apply_moves_every_bar_reference_and_leaves_the_spec_untouched(self):
        spec = self.make([[0, 4, 7], [6, 10, 1]] * 4 + [[0, 4, 7]] * 8)
        before = json.dumps(spec, sort_keys=True)
        r = ps.find_bed(spec, grid=False)
        new = ps.apply_bed(spec, r["candidates"][0])
        self.assertEqual(json.dumps(spec, sort_keys=True), before)
        self.assertEqual(new["beds"][0]["from_bar"], 8)
        self.assertEqual(new["levels"][0]["ref_bars"], [10, 14])
        self.assertEqual(new["sources"]["bed"]["pitch_st"], 0.0)
        ex = new["sources"]["bed"]["excerpt"]
        self.assertLessEqual(ex[0], 16.0)                         # bar 8 starts at 16 s and must be inside
        self.assertGreaterEqual(ex[1], 32.0 - 1e-6)
        self.assertEqual(new["sources"]["bed"]["check_grid"], ex)
        self.assertTrue(ps.overlap_harmony(new)["bed"]["compatible"])

    def test_grid_drift_demotes_among_passing_but_never_ranks_a_failing_stretch_first(self):
        # PR #8 review: bars 0-7 clash (F# major) and bars 8-15 pass (C major). Even if the passing stretch has
        # excessive grid drift and every failing stretch has a steady grid, --top 1 must still keep the passing pick.
        spec = self.make([[6, 10, 1]] * 8 + [[0, 4, 7]] * 8)

        def fake_drift(x, sr, beat_s, offset_s, t0, t1):
            # offset_s = 0 - a, where a = max(0, starts_s - 1). Passing stretch starts at 16 s (a = 15 s).
            drifting = offset_s < -10.0
            return [{"on_beat": 2.0, "off_beat": 1.0, "best_shift_ms": 60.0 if drifting else 2.0}]

        with unittest.mock.patch("automix_scorecard.grid_drift", side_effect=fake_drift):
            r = ps.find_bed(spec, max_shift=0, top=1, grid=True)
        best = r["candidates"][0]
        self.assertTrue(best["passes"], best)
        self.assertFalse(best["grid_ok"], best)
        self.assertEqual(best["delta_bars"], 8, best)

        # When a second passing stretch has a steady grid (here bars 0-7 at -2 st in D major), it beats the
        # drifting passing stretch, while both stay ahead of failing stretches.
        spec2 = self.make([[2, 6, 9]] * 8 + [[0, 4, 7]] * 8)
        with unittest.mock.patch("automix_scorecard.grid_drift", side_effect=fake_drift):
            r2 = ps.find_bed(spec2, max_shift=2, top=10, grid=True)
        self.assertEqual((r2["candidates"][0]["delta_bars"], r2["candidates"][0]["shift_st"]), (0, -2), r2["candidates"][:3])
        self.assertTrue(r2["candidates"][0]["passes"] and r2["candidates"][0]["grid_ok"])
        passing_idx = [i for i, c in enumerate(r2["candidates"]) if c["passes"]]
        failing_idx = [i for i, c in enumerate(r2["candidates"]) if not c["passes"]]
        if failing_idx:
            self.assertLess(max(passing_idx), min(failing_idx), r2["candidates"])

    def test_ref_bars_outside_the_played_span_stay_in_recording_bounds_and_excerpt(self):
        # PR #8 review: level-normalization ref_bars can lie before or after the played bed span.
        # Case 1: ref_bars [14, 16] after played bars [4, 12] in a 20-bar recording -> max delta is +4, not +8.
        spec_after = self.make([[6, 10, 1]] * 8 + [[0, 4, 7]] * 12)
        spec_after["beds"][0]["from_bar"] = 4
        spec_after["levels"][0]["ref_bars"] = [14, 16]
        r_after = ps.find_bed(spec_after, max_shift=0, top=50, grid=False)
        self.assertEqual(sorted({c["delta_bars"] for c in r_after["candidates"]}), list(range(-4, 5)))
        best_after = r_after["candidates"][0]
        self.assertEqual(best_after["delta_bars"], 4, best_after)
        new_after = ps.apply_bed(spec_after, best_after)
        self.assertEqual(new_after["levels"][0]["ref_bars"], [18, 20])
        self.assertLessEqual(new_after["sources"]["bed"]["excerpt"][0], 16.0)        # played starts at bar 8 (16 s)
        self.assertGreaterEqual(new_after["sources"]["bed"]["excerpt"][1], 40.0)     # ref_bars ends at bar 20 (40 s)
        self.assertEqual(new_after["sources"]["bed"]["check_grid"], [14.0, 34.0])    # played stretch [16, 32] +- 2 s

        # Case 2: ref_bars [2, 6] before played bars [8, 16] in a 20-bar recording -> min delta is -2, not -8.
        spec_before = self.make([[0, 4, 7]] * 20)
        spec_before["beds"][0]["from_bar"] = 8
        spec_before["levels"][0]["ref_bars"] = [2, 6]
        r_before = ps.find_bed(spec_before, max_shift=0, top=50, grid=False)
        self.assertEqual(sorted({c["delta_bars"] for c in r_before["candidates"]}), list(range(-2, 5)))
        cand_neg2 = [c for c in r_before["candidates"] if c["delta_bars"] == -2][0]
        new_before = ps.apply_bed(spec_before, cand_neg2)
        self.assertEqual(new_before["levels"][0]["ref_bars"], [0, 4])
        self.assertEqual(new_before["sources"]["bed"]["excerpt"][0], 0.0)            # ref_bars starts at bar 0 (0 s)
        self.assertGreaterEqual(new_before["sources"]["bed"]["excerpt"][1], 28.0)    # played ends at bar 14 (28 s)


class SlotPickups(unittest.TestCase):
    """A beat-locked sung line that starts before its downbeat must have that downbeat land on a mix bar line."""

    def spec(self, offset_beats):
        # Source and mix both 120 BPM (beat 0.5 s, bar 2 s). Source downbeats at 0.25 + 2n. The line starts at
        # 1.75 s, one beat before the downbeat at 2.25 s.
        return {"bpm": 120.0, "beats_per_bar": 4,
                "sources": {"vox": {"file": "vocal.wav", "beat_s": 0.5, "offset_s": 0.25}},
                "notes": {"drafted_from": {"vocal": "song.mp3"}},
                "vocal": {"source": "vox", "slots": [{"at_bar": 3, "offset_beats": offset_beats, "start": 1.75, "end": 5.0}]}}

    def downbeats(self, f):
        b = list(np.arange(0.25, 60, 0.5))
        return b, b[::4], "test"

    def test_a_pickup_placed_a_beat_early_lands_its_downbeat_on_the_bar(self):
        rows = ps.slot_pickups(self.spec(3.0), beats_for=self.downbeats)
        self.assertEqual(rows["slots"][0]["issues"], [])
        self.assertAlmostEqual(rows["slots"][0]["pickup_beats"], 1.0)

    def test_a_pickup_placed_on_the_bar_line_lands_its_downbeat_a_beat_late(self):
        rows = ps.slot_pickups(self.spec(0.0), beats_for=self.downbeats)
        self.assertTrue(any("1.00 beat" in i for i in rows["slots"][0]["issues"]), rows)

    def test_a_vocal_that_is_not_beat_locked_is_not_judged(self):
        s = self.spec(0.0)
        del s["sources"]["vox"]["beat_s"]
        self.assertEqual(ps.slot_pickups(s, beats_for=self.downbeats)["status"], "not beat-locked")


class CompetingLead(unittest.TestCase):
    """Phase 3d, judged on a rendered run's own lanes: is anything in the music fighting the voice?"""

    BAR = 2.0

    def run_dir(self, music):
        import soundfile as sf
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        t = np.arange(int(8 * self.BAR * SR)) / SR
        voice = 0.2 * np.sin(2 * np.pi * 440 * t) * (t > 4.0)                  # sung from bar 2 on
        sf.write(d / "lane-vocals.wav", np.stack([voice, voice], 1), SR)
        sf.write(d / "lane-music.wav", np.stack([music(t), music(t)], 1), SR)
        (d / "render_info.json").write_text(json.dumps({"bar_s": self.BAR, "beat_s": self.BAR / 4}))
        return d

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_quiet_low_pad_leaves_the_voice_clear(self):
        r = ps.competing_lead(self.run_dir(lambda t: 0.02 * np.sin(2 * np.pi * 130.81 * t)))
        self.assertTrue(r["clear"], r)
        self.assertEqual(r["sung_bars"], 6)

    def test_a_loud_moving_line_in_the_voices_range_competes(self):
        notes = [523.25, 659.25, 783.99, 659.25]                                 # a new note every half bar

        def melody(t):
            f = np.array([notes[int(x / (self.BAR / 2)) % 4] for x in t])
            return 0.2 * np.sin(2 * np.pi * np.cumsum(f) / SR)
        r = ps.competing_lead(self.run_dir(melody))
        self.assertFalse(r["clear"])
        self.assertTrue(r["masked_bars"] and r["melody_bars"], r)

    def test_music_answering_between_sung_phrases_is_not_competing(self):
        # PR #4 review: the voice sings the first half of each bar, the music answers in the second half at the
        # same level. They never overlap, so nothing is covered.
        import soundfile as sf
        d = self.run_dir(lambda t: 0.0 * t)
        t = np.arange(int(8 * self.BAR * SR)) / SR
        first, second = (t % self.BAR) < self.BAR / 2, (t % self.BAR) >= self.BAR / 2
        voice = 0.2 * np.sin(2 * np.pi * 440 * t) * first
        answer = 0.2 * np.sin(2 * np.pi * 659.25 * t) * second
        sf.write(d / "lane-vocals.wav", np.stack([voice, voice], 1), SR)
        sf.write(d / "lane-music.wav", np.stack([answer, answer], 1), SR)
        r = ps.competing_lead(d)
        self.assertTrue(r["clear"], r)
        self.assertEqual(r["masked_bars"], [])

    def test_a_line_that_changes_note_on_each_bar_line_is_seen_moving(self):
        # PR #4 review: one held note per bar, a new note at every bar line, 5 dB under the voice. Judged bar by
        # bar in isolation it never moved.
        notes = [523.25, 587.33, 659.25, 698.46]

        def melody(t):
            f = np.array([notes[int(x / self.BAR) % 4] for x in t])
            return 0.2 * 10 ** (-5 / 20) * np.sin(2 * np.pi * np.cumsum(f) / SR)
        r = ps.competing_lead(self.run_dir(melody))
        self.assertEqual(r["masked_bars"], [])
        self.assertGreaterEqual(len(r["melody_bars"]), 4, r)

    def test_check_on_a_rendered_run_includes_the_lead_check(self):
        d = self.run_dir(lambda t: 0.02 * np.sin(2 * np.pi * 130.81 * t))
        (d / "spec.json").write_text(json.dumps({"out_dir": str(d), "sources": {}}))
        r = ps.check_spec(d / "spec.json", beats_for=lambda f: ([], [], ""))
        self.assertTrue(r["lead"]["clear"])
        self.assertIn("competing lead: clear", ps.format_report(r))

    def test_a_loud_held_chord_masks_but_is_not_a_competing_line(self):
        # three notes, together as loud as the voice in its band
        r = ps.competing_lead(self.run_dir(lambda t: 0.35 * sum(np.sin(2 * np.pi * f * t) for f in (523.25, 659.25, 783.99)) / 3))
        self.assertTrue(r["masked_bars"])
        self.assertEqual(r["melody_bars"], [])


XX = Path(r"D:\Music\The xx - Intro.mp3")


@unittest.skipUnless(XX.is_file(), "needs the local music library (D:\\Music)")
class HarmonyOnRealAudio(unittest.TestCase):
    """The same 16 bars of The xx "Intro" against themselves: in step, out of step, and transposed."""

    @classmethod
    def setUpClass(cls):
        d = [x for x in FIX["xx_intro"]["downbeats"] if x > 40][0]
        cls.A = ps.bar_chroma(str(XX), d, 2.4, 16)
        cls.up2 = [np.roll(x, 2) for x in cls.A]

    def test_in_step_is_compatible(self):
        self.assertEqual(ps.harmony(self.A, self.A)["clashing_bars"], [])

    def test_two_semitones_off_is_not_compatible_until_the_shift_is_applied(self):
        self.assertFalse(ps.harmony(self.A, self.up2)["compatible"])
        self.assertTrue(ps.harmony(self.A, self.up2, shift_b=-2)["compatible"])


class Pickups(unittest.TestCase):
    def test_a_line_starting_half_a_beat_early_is_a_pickup_into_the_next_downbeat(self):
        downbeats = [0.0, 2.0, 4.0, 6.0]
        p = ps.pickup(3.75, downbeats, beat_s=0.5)
        self.assertEqual(p["downbeat"], 4.0)
        self.assertAlmostEqual(p["pickup_beats"], 0.5)

    def test_a_line_on_the_downbeat_has_no_pickup(self):
        p = ps.pickup(4.0, [0.0, 2.0, 4.0, 6.0], beat_s=0.5)
        self.assertEqual((p["downbeat"], p["pickup_beats"]), (4.0, 0.0))

    def test_a_line_starting_late_in_a_bar_is_measured_against_that_bars_downbeat(self):
        p = ps.pickup(5.0, [0.0, 2.0, 4.0, 6.0], beat_s=0.5)       # 2 beats after 4.0, 2 beats before 6.0
        self.assertEqual(p["downbeat"], 6.0)
        self.assertAlmostEqual(p["pickup_beats"], 2.0)


class TranscriptConfidence(unittest.TestCase):
    def test_faster_whisper_probabilities_and_scribe_logprobs_both_read_as_0_to_1(self):
        fw = {"words": [{"type": "word", "probability": 0.9}, {"type": "word", "probability": 0.5}]}
        sc = {"words": [{"type": "word", "logprob": np.log(0.8)}, {"type": "spacing", "logprob": -9.0}]}
        self.assertAlmostEqual(ps.transcript_confidence(fw), 0.7)
        self.assertAlmostEqual(ps.transcript_confidence(sc), 0.8, places=5)
        self.assertIsNone(ps.transcript_confidence({"words": []}))


class WordsCommandStaysLocal(unittest.TestCase):
    """Review finding: a mistyped flag became a file name and the audio went to the cloud service by default."""

    def run_words(self, *args):
        import automix
        calls = []
        real = (aw.transcribe, aw.transcribe_local)
        aw.transcribe = lambda f, d: calls.append(("upload", f)) or Path("x")          # noqa: E731
        aw.transcribe_local = lambda f, d: calls.append(("local", f)) or Path("x")     # noqa: E731
        try:
            with unittest.mock.patch("pathlib.Path.read_text", return_value='{"words": []}'):
                code = automix.main(["words", "out", *args])
        finally:
            aw.transcribe, aw.transcribe_local = real
        return code, calls

    def test_transcription_is_local_unless_upload_is_asked_for(self):
        self.assertEqual(self.run_words("a.wav")[1], [("local", "a.wav")])
        self.assertEqual(self.run_words("a.wav", "--upload")[1], [("upload", "a.wav")])

    def test_an_unknown_flag_stops_the_command_instead_of_becoming_a_file(self):
        code, calls = self.run_words("a.wav", "--locl")
        self.assertEqual((code, calls), (2, []))


class LocalTranscription(unittest.TestCase):
    def test_faster_whisper_segments_become_a_transcript_the_line_finder_reads(self):
        import fw_transcribe
        def W(w, s, e, p):
            return type("W", (), {"word": w, "start": s, "end": e, "probability": p})
        segs = [type("S", (), {"words": [W(" Look", 1.0, 1.3, 0.9), W(" inside.", 1.35, 1.9, 0.8)]}),
                type("S", (), {"words": [W(" Higher", 4.0, 4.4, 0.7)]})]
        out = fw_transcribe.to_transcript(segs, duration=10.0, language="en", model="medium", source="x.wav")
        self.assertEqual(out["audio_duration_secs"], 10.0)
        self.assertEqual([w["text"] for w in out["words"]], ["Look", "inside.", "Higher"])
        self.assertEqual([ln["text"] for ln in aw.sentences(out)], ["Look inside.", "Higher"])
        self.assertIn("local", out["engine"])


if __name__ == "__main__":
    unittest.main()
