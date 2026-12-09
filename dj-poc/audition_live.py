"""Write a portable Arrangement View set using the user's installed Live 12 factory templates."""

import gzip
import itertools
import os
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

import soundfile as sf


LANES = {
    "Voice": 13,
    "Guitar or hook": 9,
    "Drums": 18,
    "Build instruments": 26,
    "Hook bass": 4,
}
SECOND_TAKE_BEAT = 48


@dataclass(frozen=True)
class Clip:
    lane: str
    name: str
    media: str
    beat: float
    annotation: str


def live_resources(custom=None):
    if custom:
        candidates = [Path(custom)]
    else:
        base = Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "Ableton"
        candidates = sorted(base.glob("Live 12*/Resources"), reverse=True)
        candidates.extend(
            sorted(
                Path("/Applications").glob(
                    "Ableton Live 12*.app/Contents/App-Resources"
                )
            )
        )
    for p in candidates:
        if (p / "Builtin/Templates/DefaultLiveSet.als").is_file():
            return p
    raise ValueError(
        "Point --live-resources to the Resources directory of an installed Ableton Live 12."
    )


def _value(node, path, value):
    element = node.find(path)
    if element is None:
        raise ValueError(f"Live template lacks {path}")
    element.set("Value", str(value))


def _load(path):
    with gzip.open(path) as f:
        return ET.parse(f).getroot()


def _clip_model(resources):
    # Use native clip defaults from the installed edition, without distributing a factory set or samples.
    demos = resources / "Core Library/Lessons/Demo Songs"
    for p in sorted(
        demos.glob("*Live 12*.als"), key=lambda s: ("Intro Demo" not in s.name, s.name)
    ):
        for clip in _load(p).iter("AudioClip"):
            if (
                clip.find("IsWarped").get("Value") == "false"
                and clip.find("SampleRef/FileRef") is not None
            ):
                return clip
    raise ValueError(
        "A Live 12 Core Library demo containing an unwarped audio clip is required."
    )


def _track(model, lane, number, ids):
    tr = deepcopy(model)
    tr.set("Id", str(number))
    reset = {}
    for e in tr.iter():
        if "Id" in e.attrib and (e.tag == "Pointee" or e.tag.endswith("Target")):
            old, new = e.get("Id"), str(next(ids))
            reset[old] = new
            e.set("Id", new)
    for e in tr.iter("PointeeId"):
        if e.get("Value") in reset:
            e.set("Value", reset[e.get("Value")])
    for field in ("EffectiveName", "UserName", "MemorizedFirstClipName"):
        _value(tr, "Name/" + field, lane)
    _value(tr, "Color", LANES[lane])
    _value(tr, "DeviceChain/Mixer/Volume/Manual", 1)
    _value(tr, "DeviceChain/MainSequencer/MonitoringEnum", 2)
    _value(tr, "IsContentSelectedInDocument", "true" if lane == "Voice" else "false")
    tr.find("DeviceChain/Mixer/Sends").clear()
    return tr


def _audio_clip(model, clip, media, final_folder, bpm, at, gain, number):
    c = deepcopy(model)
    info = sf.info(media)
    seconds = info.frames / info.samplerate
    c.attrib.update(Id=str(number), Time=str(at))
    for path, value in {
        "Name": clip.name,
        "Annotation": clip.annotation,
        "Color": LANES[clip.lane],
        "CurrentStart": at,
        "CurrentEnd": at + seconds * bpm / 60,
        "Loop/LoopStart": 0,
        "Loop/LoopEnd": seconds,
        "Loop/StartRelative": 0,
        "Loop/LoopOn": "false",
        "Loop/OutMarker": seconds,
        "Loop/HiddenLoopStart": 0,
        "Loop/HiddenLoopEnd": seconds,
        "SampleVolume": gain,
        "Fade": "false",
        "Fades/FadeInLength": 0,
        "Fades/FadeOutLength": 0,
        "PitchCoarse": 0,
        "PitchFine": 0,
        "IsWarped": "false",
        "IsSongTempoLeader": "false",
        "TakeId": -1,
        "ScrollerTimePreserver/LeftTime": 0,
        "ScrollerTimePreserver/RightTime": seconds,
        "TimeSelection/AnchorTime": 0,
        "TimeSelection/OtherTime": 0,
        "SampleRef/DefaultDuration": info.frames,
        "SampleRef/DefaultSampleRate": info.samplerate,
        "SampleRef/LastModDate": int(media.stat().st_mtime),
        "SampleRef/FileRef/RelativePathType": 3,
        "SampleRef/FileRef/RelativePath": clip.media,
        "SampleRef/FileRef/Path": str(final_folder / clip.media),
        "SampleRef/FileRef/OriginalFileSize": media.stat().st_size,
        "SampleRef/FileRef/OriginalCrc": 0,
        "SampleRef/FileRef/LivePackName": "",
        "SampleRef/FileRef/LivePackId": "",
    }.items():
        _value(c, path, value)
    for field in (
        "Envelopes/Envelopes",
        "WarpMarkers",
        "SavedWarpMarkersForStretched",
        "Onsets/UserOnsets",
    ):
        c.find(field).clear()
    _value(c, "Onsets/HasUserOnsets", "false")
    for i in (0, 1):
        ET.SubElement(
            c.find("WarpMarkers"),
            "WarpMarker",
            Id=str(i),
            SecTime=str(i * 60 / bpm),
            BeatTime=str(i),
        )
    return c


def write_set(folder, final_folder, resources, bpm, takes):
    """The same clip start beats, local media and gains drive the Live Set and the WAV mixer."""
    doc = _load(resources / "Builtin/Templates/DefaultLiveSet.als")
    root = doc.find("LiveSet")
    tracks = root.find("Tracks")
    model = tracks.find("AudioTrack")
    clip_model = _clip_model(resources)
    tracks.clear()
    root.find("SendsPre").clear()
    ids = itertools.count(int(root.find("NextPointeeId").get("Value")))
    clip_ids = itertools.count(100)
    locators = root.find("Locators/Locators")
    locators.clear()
    for n, lane in enumerate(LANES, 50):
        tr = _track(model, lane, n, ids)
        events = tr.find("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events")
        events.clear()
        for take in takes:
            for c in take["clips"]:
                if c.lane == lane:
                    at = take["beat"] + c.beat
                    events.append(
                        _audio_clip(
                            clip_model,
                            c,
                            folder / c.media,
                            final_folder,
                            bpm,
                            at,
                            take["gain"],
                            next(clip_ids),
                        )
                    )
        tracks.append(tr)
    for take in takes:
        for offset, name in ((0, take["label"]), (32, take["drop_label"])):
            loc = ET.SubElement(locators, "Locator", Id=str(len(locators)))
            for field, val in (
                ("LomId", 0),
                ("Time", take["beat"] + offset),
                ("Name", name),
                ("Annotation", take["annotation"]),
                ("IsSongStart", "false"),
            ):
                ET.SubElement(loc, field, Value=str(val))
    end = SECOND_TAKE_BEAT + 40
    for key, val in {
        "NextPointeeId": next(ids),
        "Transport/CurrentTime": 0,
        "Transport/LoopStart": 0,
        "Transport/LoopLength": 40,
        "Transport/LoopOn": "false",
        "HighlightedTrackIndex": 0,
        "SelectedDocumentViewInMainWindow": 0,
        "ViewStateMainWindowDeviceDetailOpen": "false",
        "TimeSelection/AnchorTime": 0,
        "TimeSelection/OtherTime": 0,
        "SequencerNavigator/BeatTimeHelper/CurrentZoom": (end + 4) / 745,
        "MainTrack/DeviceChain/Mixer/Volume/Manual": 1,
    }.items():
        _value(root, key, val)
    tempo = root.find("MainTrack/DeviceChain/Mixer/Tempo")
    _value(tempo, "Manual", bpm)
    for env in root.findall(
        "MainTrack/AutomationEnvelopes/Envelopes/AutomationEnvelope"
    ):
        if env.find("EnvelopeTarget/PointeeId").get("Value") == tempo.find(
            "AutomationTarget"
        ).get("Id"):
            for point in env.findall("Automation/Events/FloatEvent"):
                point.set("Value", str(bpm))
    (folder / "Ableton Project Info").mkdir()
    (folder / "First drop comparison.als").write_bytes(
        gzip.compress(
            ET.tostring(doc, xml_declaration=True, encoding="utf-8"),
            compresslevel=6,
            mtime=0,
        )
    )
