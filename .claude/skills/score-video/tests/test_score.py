import json
import os
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import library
from delivery import duck, validate
from media import frame_sample, tc_frames, timecode
from planning import playback, slice_pieces
from spotting import Observation, chapters, spot, watch


class ClockTests(unittest.TestCase):
    def test_drop_frame_at_minute_and_ten_minute_boundaries(self):
        for rate in (Fraction(30000, 1001), Fraction(60000, 1001)):
            clock = {"rate": str(rate), "start_frame": 0, "drop_frame": True}
            for n in (0, 1798, 1799, 1800, 17982, 3599, 3600, 35964, 107892, 215784):
                self.assertEqual(tc_frames(timecode(n, clock), rate), n)
        with self.assertRaises(ValueError):
            tc_frames("00:01:00;00", Fraction(30000, 1001))
        self.assertEqual(frame_sample(720, {"rate": "30000/1001"}), 1153152)

    def test_long_chapters_cover_once_with_context(self):
        self.assertEqual(chapters(601.25), [(0, 601.25, 0, 600), (598, 601.25, 600, 601.25)])


class IndexTests(unittest.TestCase):
    def test_score_replacement_excludes_sources_before_shortlisting(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "music"
            root.mkdir()
            db = Path(d) / "library.sqlite3"
            songs = [root / f"song-{i}.wav" for i in range(15)]
            for i, song in enumerate(songs):
                song.write_bytes(bytes([i]))
            (root / "temp-copy.wav").write_bytes(songs[-1].read_bytes())

            def analyze(song):
                return {"windows": [{"embedding": [float(song.read_bytes()[0])]}]}

            with patch.object(library, "analyze", side_effect=analyze):
                library.index_library(root, db)
            blocked = library.digest(songs[-1])
            sheet = {"exclude_track_ids": [blocked.upper()], "regions": [{"search": "pulse"}]}
            with patch.object(library, "encode_text", return_value=np.array([[1.0]])):
                eligible = {row["id"] for row in library.load_tracks(root, db, sheet)}
            self.assertEqual(eligible, {library.digest(s) for s in songs[2:-1]})
            sheet["regions"][0]["track_id"] = blocked
            with self.assertRaisesRegex(ValueError, "locks an excluded"):
                library.load_tracks(root, db, sheet)

    def test_render_rejects_an_excluded_source_and_its_instrumental(self):
        blocked = "d" * 64
        clock = dict(
            sha256="picture", rate="24", frames=24, start_tc="00:00:00:00",
            start_frame=0, drop_frame=False,
        )
        cue = dict(track=blocked, first=0, last=24, bindings=[])
        plan = dict(
            format=1, picture_hash="picture", clock=clock,
            exclude_track_ids=[blocked.upper()], cues=[cue],
        )
        with self.assertRaisesRegex(ValueError, "excluded recording"):
            validate(plan, clock)
        cue.update(track="a" * 64, original_track=blocked)
        with self.assertRaisesRegex(ValueError, "excluded recording"):
            validate(plan, clock)

    def test_resume_rename_replace_duplicates_and_failed_decode(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "library"
            root.mkdir()
            db = Path(d) / "cache.sqlite"
            first = root / "one.wav"
            first.write_bytes(b"first")
            with patch.object(
                library, "analyze", return_value={"windows": [{"embedding": [0.3, 0.4]}]}
            ) as analyze:
                self.assertEqual(library.index_library(root, db)["analyzed"], 1)
                self.assertEqual(library.index_library(root, db)["reused"], 1)
                second = first.rename(root / "renamed.wav")
                duplicate = root / "copy.wav"
                duplicate.write_bytes(b"first")
                moved = library.index_library(root, db)
                self.assertEqual((moved["reused"], moved["retired"]), (2, 1))
                self.assertEqual(len(library.load_tracks(root, db)), 1)
                second.write_bytes(b"replacement")
                self.assertEqual(library.index_library(root, db)["analyzed"], 1)
                self.assertEqual(analyze.call_count, 2)
                self.assertEqual(len(library.load_tracks(root, db)), 2)
                second.write_bytes(b"broken replacement")
                analyze.side_effect = ValueError("decoder failure")
                self.assertEqual(len(library.index_library(root, db)["errors"]), 1)
                self.assertEqual(len(library.load_tracks(root, db)), 1)


class EditorialTests(unittest.TestCase):
    def test_loop_ranges_map_back_to_source_and_cover_requested_duration(self):
        track = {"duration": 5, "loops": [{"start": 1, "end": 3.0}]}
        ranges = playback(track, 8.4)
        pieces = slice_pieces(ranges, 0.4, 8.4)
        self.assertGreater(len(pieces), 1)
        self.assertAlmostEqual(sum(p["out"] - p["in"] for p in pieces), 8.4)
        self.assertTrue(all(0 <= p["in"] < p["out"] <= 5 for p in pieces))

    def test_overlapping_dialogue_rides_apply_gain_once(self):
        audio = np.ones((48000, 2), np.float32)
        duck(audio, 0, [(0.3, 0.65), (0.48, 0.8)])
        self.assertAlmostEqual(float(audio[24000, 0]), 10 ** (-7 / 20), places=5)
        self.assertAlmostEqual(float(audio[0, 1]), 1)

    def test_soft_action_does_not_snap_to_nearest_cut(self):
        scene = dict(
            start=0,
            end=4,
            observation="hand opens",
            purpose="hold",
            search="light pad",
            alternative="uncertain",
            energy_in=0.2,
            energy_out=0.4,
            protect_speech=True,
            music=True,
            hits=[dict(start=1, end=2, kind="action", description="hand opens")],
        )
        report = Observation.model_validate(dict(arc="hold", scenes=[scene]))
        clock = dict(rate="24", frames=96, sha256="picture")
        local = dict(cuts=[30], transients=[1.3], speech=[])
        with tempfile.TemporaryDirectory() as d:
            args = (clock, Path(d), [(0, 0, 4, report, "fixture")], local)
            sheet = spot(*args, [], "fixture")
            self.assertFalse(sheet["hits"][0]["hard"])
            revised = spot(*args, [dict(frame=32, description="director mark")], "fixture")
            self.assertEqual([(x["frame"], x["hard"]) for x in revised["hits"]], [(32, True)])


class GeminiBoundaryTests(unittest.TestCase):
    def test_sdk_serializes_video_and_schema_to_generate_content(self):
        import httpx
        from google import genai
        from google.genai import types

        seen = []

        def respond(req):
            seen.append(json.loads(req.content))
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"text": '{"arc":"test","scenes":[]}'}],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "modelVersion": "offline-test",
                    "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 5},
                },
            )

        client = genai.Client(
            api_key="synthetic-test-only",
            http_options=types.HttpOptions(
                client_args={"transport": httpx.MockTransport(respond)},
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, {"GEMINI_API_KEY": "synthetic-test-only"}),
            patch("google.genai.Client", return_value=client),
            patch.object(
                client.files,
                "upload",
                return_value=types.File(
                    name="files/synthetic", uri="https://test.invalid/synthetic", state="ACTIVE"
                ),
            ),
            patch.object(client.files, "delete"),
        ):
            media = Path(d) / "video.mp4"
            media.write_bytes(b"synthetic")
            receipt = Path(d) / "response.json"
            watch(media, "editor intent", "gemini-3.5-flash-lite", 1, receipt)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0]["generationConfig"]["mediaResolution"], "MEDIA_RESOLUTION_HIGH")
            self.assertIn("scenes", seen[0]["generationConfig"]["responseSchema"]["properties"])
            self.assertEqual(
                seen[0]["contents"][0]["parts"][0]["fileData"]["fileUri"],
                "https://test.invalid/synthetic",
            )
            self.assertEqual(json.loads(receipt.read_text())["model_version"], "offline-test")

    def test_upload_generate_receipt_cleanup_and_retry_guard(self):
        # Uses the real SDK input/config types and a local fake transport boundary.
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch("google.genai.Client") as constructor,
        ):
            path = Path(d) / "clip.mp4"
            path.write_bytes(b"synthetic")
            raw = Path(d) / "receipt.json"
            client = constructor.return_value.__enter__.return_value
            client.files.upload.return_value = SimpleNamespace(
                name="files/test", state=SimpleNamespace(name="ACTIVE"), uri="https://test.invalid/file"
            )
            response = SimpleNamespace(
                text='{"arc":"fixture","scenes":[]}', model_version="model-v", usage_metadata=MagicMock()
            )
            response.usage_metadata.model_dump.return_value = {
                "prompt_token_count": 100,
                "candidates_token_count": 20,
            }
            client.models.generate_content.return_value = response
            watch(path, "test", "gemini-3.5-flash-lite", 1, raw)
            self.assertEqual(json.loads(raw.read_text())["usage"]["prompt_token_count"], 100)
            args = client.models.generate_content.call_args.kwargs
            self.assertEqual(args["contents"][0].parts[0].video_metadata.fps, 1)
            self.assertEqual(args["config"].response_mime_type, "application/json")
            client.files.delete.assert_called_once_with(name="files/test")
            raw.unlink()
            client.models.generate_content.side_effect = TimeoutError("uncertain response")
            with self.assertRaises(TimeoutError):
                watch(path, "test", "gemini-3.5-flash-lite", 1, raw)
            with self.assertRaisesRegex(ValueError, "unresolved receipt"):
                watch(path, "test", "gemini-3.5-flash-lite", 1, raw)
            self.assertEqual(client.models.generate_content.call_count, 2)


if __name__ == "__main__":
    unittest.main()
