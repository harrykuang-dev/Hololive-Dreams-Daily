# Development

- Windows x64, MaaFramework pipelines, Project Interface V2 and Python agent.
- Every Live must verify the game-provided Auto before starting. Never synthesize rhythm note input.
- Keep minigame implementations in pinned upstream repositories and execute each in its own child process.
- Never replenish game resources automatically. User-entered counts for cooking, solo Live and multiplayer Live must not have a fixed initial value.
- Every action must check its scene and verify its result. The only unknown-state recovery input is one blank-area click during park or login recovery; continue only after recognizing the resulting scene. Never apply that fallback during active gameplay or settlement.
- Foreground execution is the initial support target. Release all held inputs on cancellation and failures.
- Daily limited features may be validated at their interaction entry. Fresh-day full tests are authorized from 04:01 UTC+8 (daily reset 04:00); never repeat exhausted attempts before the next reset. Report entry-only and complete-run evidence separately.
- Record live validation of changed code before its first game input through success, failure or cancellation. Routine runs may use local timestamped action logs without video. For recorded runs, capture failure must prevent further input except release of owned keys. Keep videos and logs locally.
- Keep English and Traditional Chinese documentation aligned. Preserve upstream source, notices, models, settings and records.
- Commit and push source checkpoints to the independent GitHub repository after relevant checks pass and before quota pauses. Keep progress claims accurate and local recordings, settings, logs and diagnostics out of commits. Binary releases require a separate request.
- Standard delivery workflow for every completed change:
  1. Push the verified commit to `origin/master` and record its version (`daily/__init__.py`) and 7-char commit hash.
  2. Preserve the active bundle's private `config/` (`config.json`, `game-window.json`, `recording.json`, `maa_option.json`, `instances/`) and `userdata/` before deleting anything.
  3. Build and verify the latest runnable bundle directly under `D:\Codex\Hololive-Dreams-Daily\outputs\` (e.g. `D:\Codex\Hololive-Dreams-Daily\outputs\Daily-v<version>-<short-sha>`) using `tools/build_development_bundle.py`, then migrate the preserved `config/` and `userdata/` into it.
  4. Delete unused local programs and superseded old-version bundles (such as old `Daily-*` bundles, `work/dev-app`, and superseded temp/runtime copies), while keeping canonical source (`outputs/HololiveDreamsDaily`), active build toolchains/archives (`work/downloads`, `work/portable-runtimes/agent140`, `work/portable-runtimes/modules140`, `work/maa-venv`, `work/module-venv`), and user records (`work/daily-attempts`, `work/recordings`).
  5. Create a Desktop shortcut named `v<version>(<short-sha>).lnk` pointing to the new bundle's `runtime\python\pythonw.exe` with `-I -B -X utf8 "<bundle>\agent\desktop.py"`, working directory `<bundle>`, and icon `<bundle>\MFAAvalonia.exe,0`; delete old Hololive-Dreams-Daily Desktop shortcuts without touching unrelated shortcuts (such as Holodori-Auto's `1.4.1 (66e7b6d).lnk`).
