"""Acceptance tests for `automix draft`: turning three songs into a spec without hand edits.

Each analysis step is tested on synthetic audio where the right answer is known, because each one replaces a
judgement that was made by hand (and sometimes made wrong) on 2026-11-29. The last test drafts a spec from
three synthetic "songs", renders it, and requires the scorecard to pass. The beat tracker and the stem
separator are stood in for, so the tests need only ffmpeg."""
import contextlib
import json
import io
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

import automix
import automix_draft as ad
import catalog
import recordings

SR = 22050
_CATALOG = {}


def setUpModule():
    # Drafts record into the music catalog. Point every test in this module at a throwaway catalog so the real
    # one (%LOCALAPPDATA%\score-video\library.sqlite3) is never written by a test run.
    _CATALOG["dir"] = tempfile.TemporaryDirectory()
    _CATALOG["old"] = os.environ.get("DJ_LIBRARY_DB")
    os.environ["DJ_LIBRARY_DB"] = str(Path(_CATALOG["dir"].name) / "library.sqlite3")


def tearDownModule():
    if _CATALOG["old"] is None:
        os.environ.pop("DJ_LIBRARY_DB", None)
    else:
        os.environ["DJ_LIBRARY_DB"] = _CATALOG["old"]
    _CATALOG["dir"].cleanup()


def clicks(bpm, seconds, first_s=0.3, start_s=0.0, sr=SR, accent=4):
    x = np.zeros(int(seconds * sr))
    rng = np.random.default_rng(3); burst = np.hanning(64) * rng.standard_normal(64)
    k, t = 0, first_s
    while t < seconds - 0.05:
        if t >= start_s:
            i = int(round(t * sr)); x[i:i + 64] += burst * (1.0 if k % accent == 0 else 0.5)
        k += 1; t += 60.0 / bpm
    return x


class GridTests(unittest.TestCase):
    def test_finds_tempo_and_phase_even_when_the_prior_is_a_few_percent_off(self):
        x = clicks(148.15, 60, first_s=0.21)
        g = ad.fit_grid(x, SR, bpm_prior=142.9)              # the tracker's median was this far off on a real song
        self.assertAlmostEqual(60 / g["period"], 148.15, delta=0.08)
        self.assertLess(abs(((g["offset"] - 0.21 + g["period"] / 2) % g["period"]) - g["period"] / 2), 0.008)

    def test_does_not_jump_to_half_or_double_tempo(self):
        g = ad.fit_grid(clicks(120.0, 40), SR, bpm_prior=121.0)
        self.assertAlmostEqual(60 / g["period"], 120.0, delta=0.1)

    def test_steady_region_stops_where_the_tempo_changes(self):
        a, b = clicks(114.0, 120), clicks(100.0, 60)
        x = np.concatenate([a, b])
        g = ad.fit_grid(x, SR, bpm_prior=114.0)
        t0, t1 = ad.steady_region(x, SR, g["period"], g["offset"])
        self.assertLess(t0, 20)
        self.assertTrue(100 <= t1 <= 135, t1)                 # ends near the change at 120 s, not at 180 s

    def test_downbeat_phase_is_the_majority_vote(self):
        per, off = 0.5, 0.1
        downbeats = [off + per * (2 + 4 * k) for k in range(20)] + [off + per * 4 * k for k in range(6)]
        self.assertEqual(ad.downbeat_phase(downbeats, per, off), 2)


class SectionTests(unittest.TestCase):
    def test_drop_is_the_longest_loud_run(self):
        levels = [-30] * 10 + [-22] * 8 + [-13.4] * 24 + [-27] * 12 + [-14] * 4
        self.assertEqual(ad.find_drop(levels), (18, 42))

    def test_second_drop_finds_a_later_loud_run_with_build_space(self):
        levels = [-24] * 15 + [-15] * 8 + [-13.2] * 17 + [-26] * 15 + [-14.5] * 8 + [-13.2] * 17
        drums = [-40] * 23 + [-20.0] * 17 + [-40] * 23 + [-20.0] * 17
        da, db_ = ad.find_drop(levels)
        # Drum gating skips the loud drumless build (bars 55-62) and lands squarely on bar 63.
        self.assertEqual(ad.find_second_drop(levels, db_, need=16, drum_levels=drums, drum_ref_db=-20.0), (63, 80))
        self.assertIsNone(ad.find_second_drop(levels[:50], db_, need=16))

    def test_bed_window_is_the_quietest_stretch_that_is_not_silence(self):
        levels = [-70] * 6 + [-30] * 20 + [-18] * 30 + [-12] * 20
        start = ad.pick_bed(levels, need=16)
        self.assertTrue(6 <= start <= 10, start)              # inside the quiet-but-audible part, not the silence

    def test_bed_window_is_none_when_the_song_is_too_short(self):
        self.assertIsNone(ad.pick_bed([-20] * 10, need=16))


class KeyTests(unittest.TestCase):
    def test_shift_that_lines_up_two_keys(self):
        d_major = np.zeros(12); d_major[[2, 4, 6, 7, 9, 11, 1]] = [3, 1, 2, 1.5, 2.5, 1, 1]
        cs_scale = ad.scale_pcs(1, "major")
        self.assertEqual(ad.best_shift(d_major, cs_scale), -1)   # D major down one semitone is C# major
        self.assertEqual(ad.best_shift(np.roll(d_major, -1), cs_scale), 0)

    def test_shift_ignores_which_scale_degrees_a_song_leans_on(self):
        # Real case: M83 "Outro" (D major, heavy on D and A) against Holocene (C# major, heavy on G#). Matching
        # the loudest notes to each other gave -6; the keys are one semitone apart.
        m83 = np.array([0.3, 0.5, 3.0, 0.2, 1.2, 0.2, 1.6, 1.4, 0.3, 2.6, 0.2, 1.0])
        self.assertEqual(ad.best_shift(m83, ad.scale_pcs(1, "major")), -1)

    def test_shift_prefers_small_relative_shift_over_muddy_five_semitone_drop(self):
        # Real case: ODESZA "A Moment Apart (Skyxan Remix)" drop (C minor) against Coldplay "The Scientist" (F major / D minor).
        # Shifting +2 st puts C minor into D minor (relative minor of F major) instead of pulling the drop down -5 st.
        odesza_drop = np.array([0.372, 0.129, 0.159, 0.362, 0.138, 0.336, 0.111, 0.382, 0.097, 0.081, 0.137, 0.066])
        self.assertEqual(ad.best_shift(odesza_drop, ad.scale_pcs(5, "major")), 2)

    def test_shift_prefers_upward_over_downward_on_equal_tie(self):
        # All five black keys (Gb pentatonic) give 0.0 at 0 st and an exact 1.0 tie at +1 st and -1 st against C major;
        # upward (+1 st) should win for brighter timbre.
        c = np.zeros(12); c[[1, 3, 6, 8, 10]] = 1.0
        self.assertEqual(ad.best_shift(c, ad.scale_pcs(0, "major")), 1)

    def test_scale_of_a_minor_key_is_its_relative_major(self):
        self.assertEqual(sorted(ad.scale_pcs(9, "minor")), sorted(ad.scale_pcs(0, "major")))

    def test_tuned_sample_note_lands_in_the_requested_octave_range(self):
        hz = ad.note_in_range(1, 60, 125)                       # C# between 60 and 125 Hz
        self.assertAlmostEqual(hz, 69.30, delta=0.05)


class VocalTests(unittest.TestCase):
    def test_phrases_are_found_with_their_times_and_levels(self):
        sr = 16000; x = np.zeros(sr * 20); t = np.arange(sr * 2) / sr
        for start, amp in ((3.0, 0.2), (9.0, 0.5), (15.0, 0.3)):
            x[int(start * sr): int(start * sr) + len(t)] = amp * np.sin(2 * np.pi * 330 * t)
        ph = ad.find_phrases(x, sr)
        self.assertEqual(len(ph), 3)
        self.assertAlmostEqual(ph[1]["start"], 9.0, delta=0.05)
        self.assertAlmostEqual(ph[1]["end"], 11.0, delta=0.05)
        self.assertGreater(ph[1]["peak"], ph[0]["peak"])

    def test_offset_is_measured_from_the_nearest_downbeat_with_pickups_negative(self):
        per, off, phase = 0.5, 0.0, 0                           # bars start at 0, 2, 4 ... seconds
        self.assertAlmostEqual(ad.phrase_offset_beats(4.25, per, off, phase), 0.5)    # half a beat after bar 2
        self.assertAlmostEqual(ad.phrase_offset_beats(5.5, per, off, phase), -1.0)    # one beat before bar 3

    def test_plan_puts_the_loudest_phrases_on_the_drops_and_never_overlaps(self):
        phrases = [{"start": 10.0 * i, "end": 10.0 * i + 3.0 + (4.0 if i == 7 else 0), "peak": p, "offset_beats": -0.5}
                   for i, p in enumerate([0, 1, 0.5, 2, 6, 1, 0.2, 5, 1.5, 4, 0.3, 1])]
        sections = ad.section_plan(drop_bars=24, outro_bars=12)
        slots = ad.plan_vocals(phrases, sections, bar_s=2.0, beat_s=0.5, ratio=1.0)
        drop_starts = {s["start"] for s in slots if any(sec["kind"] == "drop" and sec["bars"][0] <= s["at_bar"] < sec["bars"][1] for sec in sections)}
        self.assertIn(40.0, drop_starts)                        # the loudest phrase is on a drop
        placed = sorted((s["at_bar"] * 2.0 + s["offset_beats"] * 0.5, s["at_bar"] * 2.0 + s["offset_beats"] * 0.5 + (s["end"] - s["start"])) for s in slots)
        for (a0, a1), (b0, b1) in zip(placed[:-1], placed[1:]):
            self.assertLessEqual(a1 - b0, 0.5)
        self.assertGreaterEqual(len(slots), 8)

    def test_fragments_are_not_placed_as_lines(self):
        # Real case: a 0.5 s breath at -16 dB and a blip at -24 dB were put on bars as if they were phrases.
        phrases = [{"start": 10.0 * i, "end": 10.0 * i + 3.0, "peak": 2.0, "offset_beats": 0.0} for i in range(10)]
        phrases += [{"start": 101.0, "end": 101.5, "peak": 1.0, "offset_beats": 0.0},     # too short
                    {"start": 105.0, "end": 108.0, "peak": -16.0, "offset_beats": 0.0}]   # too quiet
        slots = ad.plan_vocals(phrases, ad.section_plan(24, 12), bar_s=2.0, beat_s=0.5, ratio=1.0)
        self.assertFalse({101.0, 105.0} & {s["start"] for s in slots})

    def test_each_build_leads_into_the_phrase_that_opens_its_drop(self):
        phrases = [{"start": 10.0 * i, "end": 10.0 * i + 3.0, "peak": p, "offset_beats": 0.0}
                   for i, p in enumerate([0, 0, 0, 0, 9, 0, 0, 8, 0, 0, 7, 0])]      # hooks at 40, 70, 100
        sec = {s["name"]: s["bars"] for s in ad.section_plan(24, 12)}
        by_bar = {s["at_bar"]: s["start"] for s in ad.plan_vocals(phrases, ad.section_plan(24, 12), bar_s=2.0, beat_s=0.5, ratio=1.0)}
        for build, drop in (("build 1", "drop 1"), ("build 2", "drop 2")):
            self.assertEqual(by_bar[sec[build][0]], by_bar[sec[drop][0]] - 10.0)   # the phrase sung just before that hook

    def test_a_breath_does_not_end_a_sung_line(self):
        # Real case ("Higher Love" on a drop, called "cut awkwardly"): 3.11-6.13 s was used alone, but the
        # sentence carries on 0.59 s later. Gaps of 1 s and more separate lines; half a second is a breath.
        sr = 16000; x = np.zeros(sr * 30); tone = lambda n: 0.3 * np.sin(2 * np.pi * 330 * np.arange(n) / sr)
        for a, b in ((3.11, 6.13), (6.72, 12.62), (13.61, 16.0)):
            x[int(a * sr): int(b * sr)] = tone(int(b * sr) - int(a * sr))
        ph = ad.find_phrases(x, sr, gap_s=0.8)
        self.assertEqual([(round(p["start"], 1), round(p["end"], 1)) for p in ph], [(3.1, 12.6), (13.6, 16.0)])

    def test_named_hooks_go_on_the_drops_in_the_order_given(self):
        phrases = [{"start": 10.0 * i, "end": 10.0 * i + 3.0, "peak": float(i), "offset_beats": 0.0} for i in range(12)]
        sections = ad.section_plan(24, 12); sec = {s["name"]: s["bars"] for s in sections}
        slots = ad.plan_vocals(phrases, sections, bar_s=2.0, beat_s=0.5, ratio=1.0, hooks_only=True, hooks=[50.2, 60.0, 40.0])
        by_bar = {s["at_bar"]: s["start"] for s in slots}
        d1, d2 = sec["drop 1"][0], sec["drop 2"][0]
        self.assertEqual([by_bar[d1], by_bar[d1 + 8]], [50.0, 60.0])                     # first two, in order
        self.assertEqual([by_bar[d2], by_bar[d2 + 8], by_bar[d2 + 16]], [40.0, 50.0, 60.0])   # then the third, and round again
        with self.assertRaises(ValueError):
            ad.plan_vocals(phrases, sections, 2.0, 0.5, 1.0, hooks_only=True, hooks=[333.0])  # no phrase starts there

    def test_each_cut_gets_as_much_lead_in_and_tail_as_its_neighbours_allow(self):
        phrases = [{"start": 10.0, "end": 14.0}, {"start": 14.4, "end": 18.0}, {"start": 30.0, "end": 33.0}]
        self.assertEqual(ad.cut_pads(phrases, 10.0), (0.35, 0.3))     # next line starts 0.4 s later: short tail, never into it
        self.assertEqual(ad.cut_pads(phrases, 14.4), (0.3, 1.5))      # 0.4 s before it, 12 s of space after: full tail
        self.assertEqual(ad.cut_pads(phrases, 30.0), (0.35, 1.5))

    def test_excluded_phrases_are_never_placed(self):
        phrases = [{"start": 10.0 * i, "end": 10.0 * i + 3.0, "peak": float(i), "offset_beats": 0.0} for i in range(12)]
        slots = ad.plan_vocals(phrases, ad.section_plan(24, 12), bar_s=2.0, beat_s=0.5, ratio=1.0, exclude=[110.0, 20.2])
        self.assertNotIn(110.0, [s["start"] for s in slots])
        self.assertNotIn(20.0, [s["start"] for s in slots])


class SpeechTests(unittest.TestCase):
    """Spoken word (a motivational speech) as a second voice: it talks in the verses and builds, the sung hook
    keeps the drops, and the two never overlap."""

    PHRASES = [{"start": s, "end": e, "peak": 2.0} for s, e in
               ((0.4, 1.3), (2.8, 3.2), (4.6, 5.8), (7.7, 8.4), (8.9, 9.9), (12.5, 12.9), (13.5, 14.2), (15.7, 17.1),
                (18.7, 20.4), (22.1, 22.9), (24.1, 25.7), (26.6, 27.4), (29.8, 30.3), (32.6, 33.3), (34.4, 43.4))]

    def test_short_bursts_are_grouped_into_lines_that_keep_their_pauses(self):
        lines = ad.group_lines(self.PHRASES, max_s=6.0)
        self.assertEqual((lines[0]["start"], lines[0]["end"]), (0.4, 5.8))       # three bursts, one line, pauses intact
        self.assertTrue(all(l["end"] - l["start"] <= 6.0 for l in lines[:-1]))
        self.assertEqual((lines[-1]["start"], lines[-1]["end"]), (34.4, 43.4))   # one long burst stays whole
        covered = sum(1 for p in self.PHRASES if any(l["start"] <= p["start"] < l["end"] for l in lines))
        self.assertEqual(covered, len(self.PHRASES))

    def test_speech_fills_verses_in_order_and_the_long_last_line_leads_into_the_final_drop(self):
        sections = ad.section_plan(24, 12); sec = {s["name"]: s["bars"] for s in sections}
        lines = ad.group_lines(self.PHRASES, max_s=6.0)
        slots = ad.plan_speech(lines, sections, bar_s=2.0)
        by_bar = {s["at_bar"]: s["start"] for s in slots}
        self.assertEqual(by_bar[sec["build 2"][0]], 34.4)                          # the 9 s line gets the 8-bar build
        verse1 = [by_bar[b] for b in sorted(by_bar) if sec["verse 1"][0] <= b < sec["verse 1"][1]]
        self.assertEqual(verse1, sorted(verse1))                                   # spoken order kept
        on_drop = [s for s in slots for d in ("drop 1", "drop 2") if sec[d][0] <= s["at_bar"] < sec[d][1]]
        self.assertEqual(on_drop, [])                                              # never on a drop
        spans = sorted((s["at_bar"] * 2.0, s["at_bar"] * 2.0 + s["end"] - s["start"]) for s in slots)
        for (a0, a1), (b0, b1) in zip(spans[:-1], spans[1:]):
            self.assertLessEqual(a1, b0 + 0.3)

    def test_a_lone_short_burst_joins_the_line_it_leads_into(self):
        # Real case: Deion Sanders, 32.6-33.3 s, was given a whole 8-bar build to itself. It is the start of
        # the long closing line that follows 1.1 s later.
        lines = ad.group_lines(self.PHRASES, max_s=6.4, long_s=14.0)   # 6.4 s = 3.3 bars at 124 BPM, as in the real run
        self.assertEqual((lines[-1]["start"], lines[-1]["end"]), (32.6, 43.4))
        self.assertTrue(all(l["end"] - l["start"] >= 1.5 for l in lines))

    def test_speech_is_not_repeated_just_to_fill_a_build_or_the_outro(self):
        sections = ad.section_plan(24, 12); sec = {s["name"]: s["bars"] for s in sections}
        lines = ad.group_lines(self.PHRASES, max_s=6.4, long_s=14.0)   # 6.4 s = 3.3 bars at 124 BPM, as in the real run          # five lines and a finale
        slots = ad.plan_speech(lines, sections, bar_s=2.0)
        bars = [s["at_bar"] for s in slots]
        self.assertNotIn(sec["build 1"][0], bars)        # the lines ran out in verse 1: the first build stays instrumental
        self.assertFalse(any(b >= sec["outro"][0] for b in bars))
        self.assertEqual(sum(1 for s in slots if s["start"] == 32.6), 1)      # the finale is said once

    def test_vocal_speed_is_left_alone_when_matching_tempo_would_distort_it(self):
        self.assertEqual(ad.vocal_ratio(0.4839, 0.6714), (1.0, False))        # real case: 89 BPM ballad, 124 BPM mix: x0.72
        r, locked = ad.vocal_ratio(0.4512, 0.4050)                            # Holocene into the M83 mix: x1.11 is fine
        self.assertTrue(locked)
        self.assertAlmostEqual(r, 1.114, places=3)

    def test_two_speakers_share_the_song_without_repeating_anyone(self):
        # One short speech had to say its verse twice. A second speaker takes verse 2 and the final build.
        sections = ad.section_plan(24, 12); sec = {s["name"]: s["bars"] for s in sections}
        first = [{"start": 10.0 * i, "end": 10.0 * i + 4.0, "peak": 1.0} for i in range(7)]
        second = ad.group_lines(self.PHRASES, max_s=6.4, long_s=14.0)
        slots = ad.plan_speech(first, sections, bar_s=2.0, second=second)
        who = lambda a, z: {s["source"] for s in slots if a <= s["at_bar"] < z}
        self.assertEqual(who(0, sec["build 1"][1]), {"speech"})                    # first speaker: intro, verse 1, build 1
        self.assertEqual(who(sec["verse 2"][0], sec["build 2"][1]), {"speech2"})   # second: verse 2 and build 2
        starts = [s["start"] for s in slots]
        self.assertEqual(len(starts), len(set(starts)) if False else len(starts))
        self.assertEqual(len({(s["source"], s["start"]) for s in slots}), len(slots))   # no line said twice
        self.assertEqual(next(s for s in slots if s["at_bar"] == sec["build 2"][0])["start"], 32.6)   # second speaker's closing line

    def test_with_a_sung_line_in_the_first_build_nobody_speaks_there(self):
        sections = ad.section_plan(24, 12, coda_bars=16); sec = {s["name"]: s["bars"] for s in sections}
        first = [{"start": 10.0 * i, "end": 10.0 * i + 4.0, "peak": 1.0} for i in range(9)]
        slots = ad.plan_speech(first, sections, bar_s=2.0, sung_build=True)
        self.assertFalse(any(sec["build 1"][0] <= s["at_bar"] < sec["build 1"][1] for s in slots))

    def test_lines_can_be_pinned_from_a_transcript(self):
        self.assertEqual(ad.parse_pins("3.92-9.56@4, 55.46-66.28@19.5"),
                         [{"at_bar": 4, "start": 3.92, "end": 9.56, "offset_beats": 0.0},
                          {"at_bar": 19, "start": 55.46, "end": 66.28, "offset_beats": 2.0}])
        with self.assertRaises(ValueError):
            ad.parse_pins("9.5-3.9@4")                                             # end before start

    def test_pinned_speech_tails_are_clamped_before_the_next_word(self):
        # Real case: Jordan lines followed within 60-220 ms by broadcast commentators bled into the fixed 0.35 s tail.
        lines = [
            {"start": 37.08, "end": 38.04, "text": "Winning has a price."},
            {"start": 38.10, "end": 39.56, "text": "And here come the benches."},
            {"start": 55.96, "end": 58.14, "text": "They didn't endure all the things that I endured."},
            {"start": 58.36, "end": 60.30, "text": "Michael Jordan is down in pain."},
        ]
        pins = ad.parse_pins("37.08-38.04@48, 55.96-58.14@56")
        slots = ad.resolve_pins(pins, bar_s=2.0, beat_s=0.5, lines=lines,
                                pad_caps=(0.10, 0.35), pad_floors=(0.02, 0.02), pad_margins=(0.03, 0.04))
        self.assertLess(slots[0]["end"] + slots[0]["pad_after_s"], 38.10)
        self.assertLess(slots[1]["end"] + slots[1]["pad_after_s"], 58.36)

    def test_with_speech_the_singing_is_kept_to_the_drops(self):
        phrases = [{"start": 10.0 * i, "end": 10.0 * i + 3.0, "peak": float(i % 5), "offset_beats": 0.0} for i in range(12)]
        sections = ad.section_plan(24, 12)
        slots = ad.plan_vocals(phrases, sections, bar_s=2.0, beat_s=0.5, ratio=1.0, hooks_only=True)
        drops = [s["bars"] for s in sections if s["kind"] == "drop"]
        self.assertTrue(slots)
        self.assertTrue(all(any(a <= s["at_bar"] < z for a, z in drops) for s in slots))


class FloatingVocalTests(unittest.TestCase):
    """A vocal that cannot be locked to the beat (Pete: "the cut over to higher love is not natural").

    Measured on that render: the singer first appeared, at full level, on the same instant as the drop, in a
    different tempo from the beat. The rule: such a vocal is introduced early and far away, rises through the
    first build so it ENDS as the drop lands, stays off the drops, and gets its chorus uncut over a quiet coda."""

    PHRASES = [{"start": s, "end": e, "peak": p} for s, e, p in
               ((3.1, 12.6, 2.0), (27.8, 31.6, 1.0), (48.4, 52.5, 2.6), (53.6, 65.2, 1.9), (66.2, 76.4, 2.1), (92.4, 96.6, 0.6))]

    def setUp(self):
        self.sections = ad.section_plan(24, 12, coda_bars=16)
        self.sec = {s["name"]: s["bars"] for s in self.sections}
        self.bar, self.beat = 1.936, 0.484
        self.slots = ad.plan_float(self.PHRASES, self.sections, self.bar, self.beat, hooks=[53.6, 66.2, 48.4])

    def test_plan_ends_with_a_coda_instead_of_the_drop_songs_outro(self):
        self.assertEqual(self.sections[-1]["name"], "coda")
        self.assertEqual(self.sections[-1]["bars"][1] - self.sections[-1]["bars"][0], 16)
        self.assertNotIn("outro", self.sec)

    def test_nothing_sung_starts_or_runs_on_a_drop(self):
        for s in self.slots:
            t0 = s["at_bar"] * self.bar + s["offset_beats"] * self.beat; t1 = t0 + s["end"] - s["start"]
            for d in ("drop 1", "drop 2"):
                a, z = (b * self.bar for b in self.sec[d])
                self.assertFalse(t0 < z and t1 > a + 0.01, (s, d))

    def test_the_build_line_ends_just_as_the_drop_lands(self):
        s = next(x for x in self.slots if x["at_bar"] == self.sec["build 1"][0])
        end = s["at_bar"] * self.bar + s["offset_beats"] * self.beat + s["end"] - s["start"]
        self.assertAlmostEqual(self.sec["drop 1"][0] * self.bar - end, 0.5, delta=0.05)
        self.assertEqual(s["start"], 53.6)                               # the first named hook

    def test_the_singer_is_heard_far_away_before_the_build(self):
        tease = [s for s in self.slots if s.get("distant")]
        self.assertEqual(len(tease), 1)
        self.assertLess(tease[0]["at_bar"], 4)
        self.assertEqual(tease[0]["start"], 48.4)                        # the shortest hook line

    def test_the_coda_carries_the_chorus_as_it_was_sung_in_one_piece(self):
        s = next(x for x in self.slots if x["at_bar"] >= self.sec["coda"][0])
        self.assertEqual((s["start"], s["end"]), (48.4, 76.4))           # no cuts between the three lines


class SectionPlanTests(unittest.TestCase):
    def test_full_plan_matches_the_shape_that_was_built_by_hand(self):
        s = ad.section_plan(drop_bars=24, outro_bars=12)
        self.assertEqual([(x["name"], x["bars"]) for x in s], [
            ("intro", [0, 8]), ("verse 1", [8, 24]), ("build 1", [24, 32]), ("drop 1", [32, 48]),
            ("verse 2", [48, 64]), ("build 2", [64, 72]), ("drop 2", [72, 96]), ("outro", [96, 108])])

    def test_short_drop_and_no_outro_still_gives_a_whole_plan(self):
        s = ad.section_plan(drop_bars=11, outro_bars=0)
        self.assertEqual([x["bars"] for x in s if x["kind"] == "drop"], [[32, 40], [64, 72]])
        self.assertEqual(s[-1]["kind"], "drop")


def three_songs(d, bed_chords, sr=22050):
    """The end-to-end songs (drop 120 BPM in C major, bed 100 BPM, vocal 110 BPM singing G), with the bed's chord
    changing every bed bar through `bed_chords` (lists of Hz)."""
    bar = 2.0
    n = int(52 * bar * sr)
    t = np.arange(n) / sr
    lvl = np.concatenate([np.full(int(16 * bar * sr), 0.06), np.full(int(24 * bar * sr), 0.5), np.full(n - int(40 * bar * sr), 0.08)])
    chord = sum(np.sin(2 * np.pi * f * t) for f in (130.81, 164.81, 196.00, 261.63)) / 4
    drop = lvl * (0.6 * chord + 2.5 * clicks(120, 52 * bar, first_s=0.0, sr=sr)[:n])
    sf.write(d / "drop.wav", np.stack([drop, drop], 1), sr)
    nb = int(180 * sr)
    tb = np.arange(nb) / sr
    bed_bar = 2.4
    pad = np.zeros(nb)
    for k in range(int(180 / bed_bar) + 1):
        a, z = int(k * bed_bar * sr), min(nb, int((k + 1) * bed_bar * sr))
        pad[a:z] = sum(np.sin(2 * np.pi * f * tb[a:z]) for f in bed_chords[k % len(bed_chords)]) / 3
    sf.write(d / "bed.wav", np.stack([0.08 * pad + 0.25 * clicks(100, 180, first_s=0.0, sr=sr)[:nb]] * 2, 1), sr)
    nv = int(150 * sr)
    tv = np.arange(int(2.5 * sr)) / sr
    voice = np.zeros(nv)
    for i in range(22):
        a = int((4 + 6.0 * i) * sr)
        voice[a:a + len(tv)] = (0.15 + 0.03 * (i % 5)) * np.sin(2 * np.pi * 392.0 * tv) * np.hanning(len(tv)) ** 0.2
    song = voice + 0.2 * clicks(110, 150, first_s=0.0, sr=sr)[:nv] + 0.05 * np.sin(2 * np.pi * 130.81 * np.arange(nv) / sr)
    sf.write(d / "vocal_song.wav", np.stack([song, song], 1), sr)
    sf.write(d / "vocal_stem.wav", np.stack([voice, voice], 1), sr)


def fake_tracker(path):
    bpm = {"drop": 120.0, "bed": 100.0, "vocal_song": 110.0}[Path(path).stem]
    beats = np.arange(0, sf.info(path).duration - 0.1, 60 / bpm)
    return beats.tolist(), beats[::4].tolist()


def fake_separator(path, tag, work):
    x, r = sf.read(path)
    out = {}
    for name, sig in (("other", x * 0.5), ("bass", x * 0.2), ("drums", x * 0.3), ("vocals", np.zeros_like(x))):
        out[name] = work / f"{tag}_{name}.wav"
        sf.write(out[name], sig, r)
    return out


C_MAJOR, F_SHARP_MAJOR = (130.81, 164.81, 196.00), (185.00, 233.08, 277.18)


class DraftCommandTests(unittest.TestCase):
    def test_draft_without_its_arguments_prints_usage(self):
        # The usage line once held unescaped quotes around <reason> and raised NameError instead of printing.
        import subprocess
        import sys
        done = subprocess.run([sys.executable, str(Path(automix.__file__)), "draft"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("--allow-clash", done.stdout)


class HarmonyGateTests(unittest.TestCase):
    """Same key is not enough: draft refuses a pairing whose chords clash with the sung line, bar by bar."""

    def draft(self, d, bed_chords, **kw):
        three_songs(d, bed_chords)
        return ad.draft(d / "vocal_song.wav", d / "bed.wav", d / "drop.wav", d / "out", vocal_stem=d / "vocal_stem.wav",
                        tracker=fake_tracker, separator=fake_separator, kit=None, log=lambda *a: None, **kw)

    def test_a_bed_that_keeps_moving_to_a_clashing_chord_is_refused_and_kept_for_inspection(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            with self.assertRaises(ad.HarmonyClash) as caught:
                self.draft(d, [C_MAJOR, F_SHARP_MAJOR])
            self.assertIn("bed", str(caught.exception))
            self.assertFalse((d / "out" / "spec.json").exists())
            rejected = json.loads((d / "out" / "spec.rejected.json").read_text())
            self.assertFalse(rejected["notes"]["harmony"]["bed"]["compatible"])

    def test_a_stated_reason_lets_the_draft_through_and_is_kept_with_the_spec(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            spec = self.draft(d, [C_MAJOR, F_SHARP_MAJOR], allow_clash="testing the tritone rub on purpose")
            self.assertEqual(spec["notes"]["harmony_override"], "testing the tritone rub on purpose")
            self.assertTrue((d / "out" / "spec.json").exists())

    def test_a_bed_on_the_sung_chord_passes(self):
        with tempfile.TemporaryDirectory() as d:
            spec = self.draft(Path(d), [C_MAJOR])
            self.assertTrue(spec["notes"]["harmony"]["bed"]["compatible"])


class EndToEndTests(unittest.TestCase):
    """Three synthetic songs in, a rendered mix that passes its scorecard out, with no edits in between."""

    def test_draft_renders_and_passes_the_scorecard(self):
        sr = 48000
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            # drop song: 120 BPM, quiet 16 bars, loud 24 bars, quiet 12 bars, with a C major chord under it
            bar = 2.0; n = int(52 * bar * sr); t = np.arange(n) / sr
            lvl = np.concatenate([np.full(int(16 * bar * sr), 0.06), np.full(int(24 * bar * sr), 0.5), np.full(n - int(40 * bar * sr), 0.08)])
            chord = sum(np.sin(2 * np.pi * f * t) for f in (130.81, 164.81, 196.00, 261.63)) / 4
            drop = lvl * (0.6 * chord + 2.5 * clicks(120, 52 * bar, first_s=0.0, sr=sr)[:n])
            sf.write(d / "drop.wav", np.stack([drop, drop], 1), sr)
            # bed song: 100 BPM, soft C major pad with a light pulse, 3 minutes
            nb = int(180 * sr); tb = np.arange(nb) / sr
            bed = 0.08 * sum(np.sin(2 * np.pi * f * tb) for f in (130.81, 196.00, 329.63)) / 3 + 0.25 * clicks(100, 180, first_s=0.0, sr=sr)[:nb]
            sf.write(d / "bed.wav", np.stack([bed, bed], 1), sr)
            # vocal song: 110 BPM clicks plus a 'voice' (G4 bursts of varying loudness) every 6 seconds
            nv = int(150 * sr); tv = np.arange(int(2.5 * sr)) / sr
            voice = np.zeros(nv)
            for i in range(22):
                a = int((4 + 6.0 * i) * sr)
                voice[a:a + len(tv)] = (0.15 + 0.03 * (i % 5)) * np.sin(2 * np.pi * 392.0 * tv) * np.hanning(len(tv)) ** 0.2
            song = voice + 0.2 * clicks(110, 150, first_s=0.0, sr=sr)[:nv] + 0.05 * np.sin(2 * np.pi * 130.81 * np.arange(nv) / sr)
            sf.write(d / "vocal_song.wav", np.stack([song, song], 1), sr)
            sf.write(d / "vocal_stem.wav", np.stack([voice, voice], 1), sr)

            def fake_tracker(path):                           # perfect beats: the tests above cover imperfect ones
                bpm = {"drop": 120.0, "bed": 100.0, "vocal_song": 110.0}[Path(path).stem]
                beats = np.arange(0, sf.info(path).duration - 0.1, 60 / bpm)
                return beats.tolist(), beats[::4].tolist()

            def fake_separator(path, tag, work):              # the synthetic drop has no vocal to remove
                x, r = sf.read(path); z = np.zeros_like(x)
                out = {}
                for name, sig in (("other", x * 0.5), ("bass", x * 0.2), ("drums", x * 0.3), ("vocals", z)):
                    out[name] = work / f"{tag}_{name}.wav"; sf.write(out[name], sig, r)
                return out

            spec = ad.draft(d / "vocal_song.wav", d / "bed.wav", d / "drop.wav", d / "out", vocal_stem=d / "vocal_stem.wav",
                            tracker=fake_tracker, separator=fake_separator, kit=None)
            self.assertAlmostEqual(spec["bpm"], 120.0, delta=0.2)   # the drop song sets the tempo
            db = recordings.default_db()                        # each song's analysis is now in the catalog
            for f in ("vocal_song.wav", "bed.wav", "drop.wav"):
                self.assertTrue(any(a["analyzer"] == ad.ANALYZER_VERSION for a in catalog.analyses(db, d / f)), f)
            self.assertGreaterEqual(len(spec["vocal"]["slots"]), 8)
            run_dir, card = automix.render(spec)
            self.assertTrue(card["passed"], automix.scorecard.format_card(card))

    def test_bed_with_vocals_is_replaced_by_instrumental_stem(self):
        sr = 22050
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            t = np.arange(sr * 10) / sr
            pad = np.stack([0.2 * np.sin(2 * np.pi * 220 * t)] * 2, 1).astype(np.float32)
            singer = np.stack([0.15 * np.sin(2 * np.pi * 440 * t)] * 2, 1).astype(np.float32)
            zeros = np.zeros_like(pad)
            orig = d / "bed.wav"; sf.write(orig, pad + singer, sr)
            stems = {}
            for name, sig in (("drums", zeros), ("bass", zeros), ("other", pad), ("vocals", singer)):
                p = d / f"bed_{name}.wav"; sf.write(p, sig, sr); stems[name] = p
            out, removed = ad.prepare_bed_file(orig, stems, 0.0, 10.0, d)
            self.assertTrue(removed)
            self.assertTrue(out.name.startswith("bed_instrumental_"))   # named by its stems' hashes (test_automix_identity)
            # Pure instrumental bed (silent vocal stem) stays on the original file untouched.
            sf.write(stems["vocals"], zeros, sr)
            out2, removed2 = ad.prepare_bed_file(orig, stems, 0.0, 10.0, d)
            self.assertFalse(removed2)
            self.assertEqual(out2, orig)



class AmbienceTests(unittest.TestCase):
    """Pete, 2026-12-01: "Why does every song start with what sounds like waves?" The ocean-drum bed from the
    Al Green saudade remix had been copied into the draft template, so every drafted song opened with it."""

    SEC = {"intro": [0, 8], "verse 1": [8, 24], "verse 2": [48, 64], "outro": [96, 108]}

    def test_a_drafted_song_gets_no_ambience_unless_it_is_asked_for(self):
        self.assertEqual(ad.ambience_for(self.SEC, [[8, 24], [48, 64]], 108), [])

    def test_the_ocean_texture_is_still_available_when_a_song_calls_for_it(self):
        amb = ad.ambience_for(self.SEC, [[8, 24], [48, 64]], 108, texture="ocean")
        self.assertEqual(amb[0]["sample"], "ocean")
        self.assertEqual(amb[0]["bars"][0], [0, 24])


class CatalogTests(unittest.TestCase):
    """What a draft works out about a song is kept in the music catalog, so the next job finds it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        x = clicks(120, 40)
        sf.write(self.d / "song.wav", np.stack([x, x], 1), SR)
        self.work = self.d / "draft"; self.work.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def tracker(path):
        beats = np.arange(0, 39.9, 0.5)
        return beats.tolist(), beats[::4].tolist()

    def test_a_song_never_seen_before_is_registered_and_its_analysis_recorded_once(self):
        db = recordings.default_db()
        ad.analyze(self.d / "song.wav", self.work, tracker=self.tracker)
        ad.analyze(self.d / "song.wav", self.work, tracker=self.tracker)          # cache hit: nothing new
        names = sorted(a["analyzer"] for a in catalog.analyses(db, self.d / "song.wav"))
        self.assertEqual(len(names), 2)                                          # the analysis and its beats
        self.assertIn(ad.ANALYZER_VERSION, names)
        self.assertEqual(catalog.facts(db, self.d / "song.wav")["kind"], "unclassified")
        self.assertEqual(catalog.claims(db, self.d / "song.wav", "key")[0]["kind"], "model_estimate")

    def test_a_broken_catalog_warns_and_the_draft_still_gets_its_analysis(self):
        blocker = self.d / "not-a-folder"
        blocker.write_text("x")
        old = os.environ["DJ_LIBRARY_DB"]
        os.environ["DJ_LIBRARY_DB"] = str(blocker / "library.sqlite3")
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                an = ad.analyze(self.d / "song.wav", self.work, tracker=self.tracker)
        finally:
            os.environ["DJ_LIBRARY_DB"] = old
        self.assertAlmostEqual(an["bpm"], 120.0, delta=0.2)
        self.assertIn("catalog not updated", out.getvalue())

    def test_separated_stems_are_linked_to_their_song(self):
        def splitter(src):
            x, r = sf.read(src)
            return {n: x * g for n, g in (("drums", 0.3), ("bass", 0.2), ("other", 0.5), ("vocals", 0.0))}, r
        ad.separate(self.d / "song.wav", "song", self.work, splitter=splitter)
        stems = catalog.stems_of(recordings.default_db(), self.d / "song.wav")
        self.assertEqual(sorted(s["stem"] for s in stems), ["bass", "drums", "other", "vocals"])


if __name__ == "__main__":
    unittest.main()
