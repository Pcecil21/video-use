"""Reconcile picture events with the musical action that should land on them."""

NO_OBSERVATION = "No observation covers this interval"


def deliberate_silence(region):
    return not region["music"] and not region.get(
        "unobserved", region.get("observation") == NO_OBSERVATION
    )


def musical_action(hit):
    action = hit.get("musical_action", "attack")
    if action == "music out":  # Spelling used in the first manually edited pilot.
        return "music_out"
    if action not in ("attack", "music_out"):
        raise ValueError("musical_action must be attack or music_out")
    return action


def align_music_outs(regions, hits, rate):
    """Mutate a working sheet. Require one cut for one observed entrance to silence."""
    entrances = {
        i: right["first"]
        for i, (left, right) in enumerate(zip(regions, regions[1:]), start=1)
        if left["music"] and deliberate_silence(right)
    }
    proposals = {}
    for hit in hits:
        frame = hit["frame"]
        offset = hit.setdefault("offset_frames", 0)
        if not isinstance(frame, int) or not isinstance(offset, int):
            raise ValueError("Hit frame and musical offset must be integers")
        target = frame + offset
        if not (0 <= frame < regions[-1]["last"] and 0 <= target < regions[-1]["last"]):
            raise ValueError("Hit and its musical offset must lie inside the picture")
        explicit = "musical_action" in hit
        action = hit["musical_action"] = musical_action(hit)
        left, right = hit.get("window", (frame, frame))
        confirmed_cut = (
            hit.get("kind") == "cut"
            and hit.get("evidence") == [frame]
            and left <= frame <= right
            and right - left <= 2 * rate
        )
        if not hit["hard"] or (action == "attack" and (explicit or not confirmed_cut)):
            continue
        # An editor's explicit stop can identify a nearby entrance without a Gemini window.
        matches = [
            i
            for i, boundary in entrances.items()
            if (action == "music_out" and target == boundary)
            or (
                abs(boundary - frame) <= rate / 2
                and (
                    left <= boundary <= right or (action == "music_out" and hit.get("kind") == "editor")
                )
            )
        ]
        if len(matches) == 1:
            proposals.setdefault(matches[0], []).append(hit)

    for i, marks in proposals.items():
        # Adjacent Gemini scenes can both describe the same physical cut.
        if len({(h["frame"], h["offset_frames"]) for h in marks}) != 1:
            continue
        for hit in marks:
            hit["musical_action"] = "music_out"
        target = marks[0]["frame"] + marks[0]["offset_frames"]
        before, after = regions[i - 1], regions[i]
        if (
            not before.get("lock_bounds")
            and not after.get("lock_bounds")
            and before["first"] < target < after["last"]
        ):
            before["last"] = after["first"] = target


def bind_music_outs(cue, previous):
    """Recompute the release frame, including when rendering a hand-edited plan."""
    boundary = None
    if (
        previous
        and previous["track"]
        and not cue["track"]
        and not cue.get("gap")
        and cue.get("intentional_silence", True)
    ):
        boundary = cue["first"]
    for hit in cue["bindings"]:
        hit["musical_action"] = musical_action(hit)
        if hit["musical_action"] == "music_out":
            hit["musical_frame"] = boundary
            hit["error_frames"] = (
                boundary - hit["frame"] - hit["offset_frames"] if boundary is not None else None
            )
