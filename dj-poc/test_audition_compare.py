import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from audition_compare import _live_frame, _mix, grid_note, render, select
from audition_live import Clip
from dj_blend import RATE


class CompareCues(unittest.TestCase):
    def test_selects_one_index_result_and_identifies_ambiguous_times(self):
        rows = [
            dict(title="Same tune", file="song.wav", start=s) for s in (0.26, 162.82)
        ]
        with self.assertRaisesRegex(ValueError, "Same tune@2:42.820"):
            select(rows, "same tune")
        self.assertIs(select(rows, "tune@0:00.260"), rows[0])
        self.assertIs(select(rows, "same tune@162.820"), rows[1])
        with self.assertRaisesRegex(ValueError, "found 0"):
            select(rows, "missing")
        line = dict(
            title="Speech", file="voice.wav", start=2, text="Come out the other side."
        )
        self.assertIs(select([line], "other SIDE"), line)

    def test_downbeat_and_source_number_warnings_are_distinct(self):
        cue = dict(uncertain=False, approximate=True, note="timing was interpolated")
        self.assertIn("approximate source bar", grid_note(cue))
        cue["uncertain"] = True
        self.assertIn("UNCERTAIN DOWNBEAT: timing was interpolated", grid_note(cue))

    def test_previews_use_lives_absolute_sample_clock_for_each_take(self):
        # This voice placement falls just past an integer in the Live Set's floating-point timeline.
        self.assertEqual(_live_frame(25.025133333333336, 136), 529945)
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            hit = np.array([[0.5, -0.25]], dtype="float32")
            sf.write(folder / "impulse.wav", hit, RATE, subtype="FLOAT")
            clip = Clip("Drums", "Drop", "impulse.wav", 32, "")
            # At 136 BPM the same drop in the two Arrangement ranges rounds differently.
            for start, expected in [(0, 677648), (48, 677647)]:
                mix = _mix(folder, [clip], 136, start)
                np.testing.assert_array_equal(np.flatnonzero(mix[:, 0]), [expected])
                np.testing.assert_array_equal(mix[expected], hit[0])
                self.assertEqual(
                    len(mix), _live_frame(start + 40, 136) - _live_frame(start, 136)
                )

    def test_existing_project_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            saved = out / "Edited.als"
            saved.write_bytes(b"existing edit")
            with self.assertRaises(FileExistsError):
                render(None, {}, out, None)
            self.assertEqual(saved.read_bytes(), b"existing edit")


if __name__ == "__main__":
    unittest.main()
