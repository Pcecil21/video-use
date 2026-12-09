# Arrange for the requested sound

Pete wants distinctive, emotionally convincing music with memorable electronic hooks and powerful drops. "Sounds like a commercial hit" is a sonic brief, not a request for market predictions or licensing analysis.

## Before rendering

- Read the job's feedback and relevant HANDOFF checkpoints. Keep rejected, unreviewed, and approved versions distinct. Record exact feedback against the actual file/run; never invent a rating or generalize one approval to a new cut.
- For a new pairing, compare a few plausible local candidates using the intended passages. Record why the chosen source fits rhythm, meter, chord movement, vocal phrasing, timbre and the requested mood. Cached stems are a convenience, never a musical reason. Do not default to Offshore/Beyond Beliefs for a new song.
- Choose the complete sung passage and identify its role before choosing a drop. Pause detection does not verify words. Use existing transcripts or authorized local listening/transcription; keep unresolved lyric boundaries explicit. Do not upload audio for transcription without authorization.
- Preserve the vocal's pickup relative to its source downbeat when placing it. Moving a cut to a bar line does not make the phrase bar-aligned. Verify the actual excerpt, not a whole-track average, especially for live or drifting sources. Do not override uncertain meter/grid estimates merely to make a planner accept a pair.
- Define the musical payoff: a memorable motif, harmonic arrival, rhythmic change, or instrumental response. Volume, an impact sample, distortion and a riser alone do not establish a new drop. Keep speech brief and connected to the song's meaning; do not use motivational dialogue as a default substitute for emotion.
- Make a short preview covering the lead-in, full vocal phrase, transition and payoff. Honor the requested style and sources. Use existing local tools unless a specific missing capability justifies a new service; a service failure is not proof that production cannot continue.

## After rendering

- For FFmpeg excerpts, check the requested start against the duration of the actual input file. Render with `-abort_on empty_output` and check the exit code. Before opening a preview in a chat, decode the complete output with `ffmpeg -nostdin -v error -xerror -abort_on empty_output -i "$preview" -map 0:a:0 -f null -`. A seek past the end of a short stem can leave an MP3 containing only a header.
- Verify the exported audio: phrase/pickup timing, competing voices, transitions, clipping, levels, duration and ending. Report assumptions separately. A numerical pass or aesthetics-model score is not a listening verdict.
- Audition when a real listening capability is available. Otherwise identify the preview as unreviewed and ask one focused listening question. Do not claim warmth, emotion, commercial polish, naturalness, or a successful drop from the script or measurements alone.
- Before extending a new direction, use Pete's response to the short preview. This is a creative review, not a new permission requirement; an explicit request for a full render still controls scope, with uncertainty disclosed.
- If Pete rejects the pairing, stop cosmetic iteration. State the cause hypothesis and change the musical relationship (source passage, backing, rhythm, harmonic fit or structure). A specifically requested small edit can still be made, but do not claim that it repairs the broader rejection.
- Deliver the artifact and only material listening cues. Do not substitute a production description for a result. Preserve the previous cut.

## Current precedent: Zach Bryan, November 30, 2026

- `Zach-28-Inner-Voice-01` runs `0b2f296871` and `b276fbb4c8`: Pete rejected the sound. The Pacino swap did not fix the unchanged music. Do not reuse this combination as an approved baseline.
- `Nine-Ball-Preview-01`: percussion replacement test; no approval recorded. Pete then specified unique sound, unreal drops and emotion.
- `Nine-Ball-Emotion-02`: unapproved production study. Its second impact is not a developed second drop. Source cut 16.05 seconds was placed at a downbeat although the assumed source grid's downbeat is about 15.855 seconds. Any correction must remain labeled a timing repair, not proof of artistic success.
- `Nine-Ball-Record-03`: generation request failed for missing ElevenLabs permission; no audio exists. ElevenLabs is optional.
