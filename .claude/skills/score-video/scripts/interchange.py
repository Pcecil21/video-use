"""Read back the exported XML independently and compare its placed channels with the master."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
import soundfile as sf

from media import SR, frame_sample


def verify_interchange(staging, destination, clock):
    seq = ET.parse(staging / "timeline.xml").getroot().find("sequence")
    if (
        int(seq.findtext("duration")) != clock["frames"]
        or seq.findtext("timecode/string") != clock["start_tc"]
    ):
        raise ValueError("XML timeline length or timecode mismatch")
    files = {}
    for f in seq.findall(".//file[pathurl]"):
        uri = urlsplit(f.findtext("pathurl"))
        expected = unquote(urlsplit(destination.as_uri()).path).rstrip("/") + "/"
        path = unquote(uri.path)
        if uri.scheme != "file" or not path.startswith(expected):
            raise ValueError("XML media path does not point into the delivery")
        rel = Path(path[len(expected) :])
        files[f.attrib["id"]] = staging / rel
    with ExitStack() as stack:
        available = {key: stack.enter_context(sf.SoundFile(path)) for key, path in files.items()}
        edits = []
        for t in seq.findall("media/audio/track"):
            out_ch = int(t.findtext("outputchannelindex")) - 1
            for clip in t.findall("clipitem"):
                f = available[clip.find("file").attrib["id"]]
                ch = int(clip.findtext("sourcetrack/trackindex")) - 1
                start, end = (frame_sample(int(clip.findtext(k)), clock) for k in ("start", "end"))
                offset = frame_sample(int(clip.findtext("in")), clock)
                if f.channels != 2 or f.samplerate != SR or len(f) - offset < end - start:
                    raise ValueError("XML edit is outside its stereo source")
                edits.append((start, end, offset, ch, out_ch, f))
        master = stack.enter_context(sf.SoundFile(staging / "score.wav"))
        error = 0.0
        for pos in range(0, len(master), SR):
            block = master.read(min(SR, len(master) - pos), always_2d=True)
            timeline = np.zeros_like(block)
            for start, end, offset, ch, out_ch, f in edits:
                a, b = max(pos, start), min(pos + len(block), end)
                if b > a:
                    f.seek(offset + a - start)
                    timeline[a - pos : b - pos, out_ch] += f.read(b - a, always_2d=True)[:, ch]
            error = max(error, float(np.abs(block - timeline).max()))
        if error > 2 / 8388608:
            raise ValueError("The XML placements do not reconstruct the master")
    return round(error * 8388608, 3)
