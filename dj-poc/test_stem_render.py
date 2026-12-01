import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

from dj_blend import RATE
from stem_render import _warp, render_stem_blend


class StemRenderTests(unittest.TestCase):
    def test_stretch_uses_shared_headroom_and_restores_the_original_level(self):
        frames = 2400
        incoming = tuple(np.full((frames, 2), value, dtype="float32") for value in (0.3, 1.2))

        def passthrough(*args):
            before, after = args[-2:]
            audio, rate = sf.read(before, dtype="float32")
            self.assertEqual(rate, RATE)
            self.assertEqual(float(np.max(np.abs(audio))), 0.5)
            sf.write(after, audio, rate, subtype="FLOAT")

        with tempfile.TemporaryDirectory() as path, patch("stem_render.command", side_effect=passthrough):
            vocal, backing, *_ = _warp(incoming, [(0, 0), (frames, frames)], frames, "rubberband", Path(path))
        np.testing.assert_allclose(vocal, incoming[0], atol=1e-7)
        np.testing.assert_allclose(backing, incoming[1], atol=1e-7)

    def test_only_backing_crossfades_and_vocals_switch_at_resolution(self):
        lead, overlap, tail = 4800, 9600, 4800
        plan = {
            "sample_rate": RATE,
            "outgoing_lead_samples": lead,
            "overlap_samples": overlap,
            "incoming_tail_samples": tail,
            "track1": {},
            "track2": {"end": 0.2, "context": 0.3},
            "map": [[0, 0], [overlap, overlap]],
        }
        first = tuple(np.full((lead + overlap, 2), value, dtype="float32") for value in (0.1, 0.2))
        second = tuple(np.full((overlap + tail, 2), value, dtype="float32") for value in (-0.12, 0.3))
        with tempfile.TemporaryDirectory() as path:
            output = Path(path)
            with (patch("stem_render._warp", return_value=(*second, "R3", 0.0, 0)),
                  patch("stem_render.need_tool"), patch("stem_render.command")):
                metrics = render_stem_blend(plan, output, first, second, "rubberband")
            vocal, _ = sf.read(output / "vocal-lane.wav")
            backing, _ = sf.read(output / "instrumental-lane.wav")
            boundary = lead + overlap
            np.testing.assert_allclose(vocal[lead:boundary - 384], 0.1, atol=2 ** -23)
            np.testing.assert_allclose(vocal[boundary + 384:-576], -0.12, atol=2 ** -23)
            np.testing.assert_array_equal(vocal[boundary - 1:boundary + 1], 0)
            self.assertAlmostEqual(backing[lead, 0], 0.2, places=6)
            self.assertAlmostEqual(backing[boundary - 1, 0], 0.3, places=6)
            self.assertLessEqual(metrics["lane_sum_error_lsb"], 1)
            self.assertEqual(metrics["vocal_handoff"]["switch_seconds"], boundary / RATE)


if __name__ == "__main__":
    unittest.main()
