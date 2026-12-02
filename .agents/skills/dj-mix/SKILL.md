---
name: dj-mix
description: Plan and render offline DJ sets, open-format mixes, song remixes, vocal mashups, and original beats or loops from local audio on Windows.
---

# DJ mixes and beats

Before source selection or a revision, read [Arrangement and listening review](references/arrangement-review.md). Apply it to manual renders too; changing rendering tools does not bypass the review.

Use this skill when the user asks for rendered DJ audio. Work with input files or a folder the user identifies. Use `scripts/dj.ps1` from this skill directory. See [Windows setup](references/windows.md) for setup, commands, and troubleshooting.

1. Translate the direction into a mode and options. Use `club` for longer beatmatched blends, `open-format` for quick tempo or key changes, `remix` for a new arrangement of one song, `mashup` for vocals over a different instrumental, and `beat` for original production. Choose a new job directory outside the input folders.
2. Run the `plan` command first. Read `mix-plan.md` and inspect timing, harmony, grid confidence, and warnings in `mix-plan.json`. Tell the user the order, major transitions and any assumptions before rendering. If the user wants to review first, stop after the plan. Otherwise render when the plan is viable. Preserve requested omissions, order, duration and tempo.
3. Resolve weak joins where possible. If beat detection loses bar phase, enter a known downbeat or provide grid anchors. If overlap harmony clashes, try a limited pitch adjustment when allowed or use a short cut, echo exit, or drums between songs. If a source sounds damaged or has unreliable separation, prefer a cleaner source, supplied stem or alternate passage. Describe the change in the plan.
4. For mashups, render a focused `preview` around the first overlap. Review phrase timing and chord movement against the analysis. Report vocal bleed and timbre as listening questions when you cannot audition audio. Keep the planned roles. If the mashup cannot work with the available stems, explain what would let it proceed.
5. Render from the saved plan and read `render-report.json`. Deliver the 24-bit stereo WAV, optional aligned stems and loops, the reviewed plan, and useful audition timestamps. Use numeric checks for file integrity, timing and levels. Listen for groove, harmony and stem cleanliness.

For manual annotations, duration, beat creation, and mix options, see [Planning and rendering](references/workflow.md).
