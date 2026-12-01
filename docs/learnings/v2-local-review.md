# Reviewing alternate video cuts locally

The November 29, 2026 trial used v2 v0.11.3 in Ubuntu under WSL 2. The Windows browser played both 720p previews side by side and served the final 1080p master at its original SHA-256. The viewer address and restart command are in the project handoff.

- When an edit depends on a particular frame, include its number and the frame rate in the comment. The viewer saved a note placed at frame 125 at 30 fps (4.1667 seconds) as 4.2 seconds. The CLI returned the same value.
- To verify a restore, compare the restored MP4 with the first version's recorded hash. A restore creates a new version and preserves access to the previous ones.
- Measure storage on the working filesystem. The second 15.6-second preview increased this ext4 project by 4.3 MiB. The stored media did not grow when the first version was restored.
