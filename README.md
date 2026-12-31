# hololive-Dreams Daily

**Park gifts and lottery** collects character gifts before scratching one card. Each location and the lottery keep separate daily records. Entry checks visit both without claiming rewards.

## Holodori-Auto v1.4.2 integration

Daily 1.4.2 pins the five minigame components to `4b1beb1`, adding High & Low multi-frame flipped-card verification, pre-slide stacking protection, and safe cash-out when a newly flipped card cannot be read clearly in the normal Conservative branch (including One hand), while keeping existing daily-limit, Aggressive, HDR capture, accounting and Cooking transition behavior. Jump Rope and Cooking report the diagnostic ZIP path in each worker's result. Both Live modes use the game's built-in Auto.

High & Low now checks the playing-card icon and the animated next prompt across consecutive frames. It can advance multiple dialogue pages without reading a character's name or dialogue. If the table stays unconfirmed, entry times out without placing a wager. Choice clicks land beside the arrow so the pointer leaves it visible if a tie repeats the same choice. The standalone **One hand (conservative)** option stops after the first win or loss. It keeps the coin record and leaves the daily strategy available.

Park navigation uses icon shapes and localized OCR on a 1280×720 frame. When the moving background obscures labels, the program cross-checks the gamepad, music note and mission icons. It separates the white speaker and notification title from the background. Stripes on both borders, the central emblem and the caption region provide another way to recognize park travel. Mission clicks avoid covering the label and verify the selected tab against its neighbors.

The team leader sets the Live setup colors. The program blocks a solo start when all five card slots are empty and checks the shape of the Include AUTO tick before multiplayer matchmaking. Reward buttons use their label, position and brightness. Live Auto requires a white knob on the right of a colored track and a valid remaining count. The minigame menu checks the current page and advances through the carousel to find Cooking, Jump Rope or Raft Chess.

On Dec 19, 2026, recorded tests on the Traditional Chinese client covered one High & Low hand, one Jump Rope round, one practice-bait catch, one Raft Chess challenge, one solo Auto Live and one five-player GRADE Auto Live. Jump Rope and solo Live resumed from their event reward screens after a fix for the cursor covering **Next**. No extra round was required. The Jump Rope worker's `tap_count` counts inputs. The game reports successful jumps on the results screen.

On Dec 13, 2026 a recorded English-client test verified the park, portal and Raft Chess hub, then one challenge victory (46 to 47 wins, 100 to 80 energy). A separate zero-budget check rejected continuation at a cost of 20. Other game modes have not been revalidated end to end on v1.4.0.

Earlier gameplay results below refer to the previous integration. Run `python tools/check_upstream.py --compare v1.4.2` to inspect the pinned tree. Initialize the submodule and run its `tools/fetch_models.py` with Python 3.13. Use separate agent and module environments pinned by `runtime-packages.lock.json`. Build fresh portable runtimes with `tools/prepare_portable_runtime.py`. Bundle checks cover all five components.

Keep the 16:9 game client in the foreground on one display (primary for Jump Rope). Navigation, recording and minigames use DXGI. Start from MFAAvalonia. Workers read the Holodori stop shortcut (Insert by default). Jump Rope requires GPU inference. Cooking can fall back to CPU. Optional TensorRT files belong under `upstream/holodori/accelerators/tensorrt`.

Raft Chess is a standalone task. The program checks the carousel for its card and can also start from the hub or board. Entry verification on a board shows a suggested move without playing. Normal play uses the selected number of rounds and available energy, never refills, and supports an optional budget from the hub or challenge continuation screen. A budget requires two matching cost reads before each round. Daily navigation still targets Traditional Chinese.

A Windows daily-routine program built with MaaFramework, MFAAvalonia and isolated Holodori-Auto modules. Live gameplay is restricted to the game's built-in Auto. Resource consumption is configurable; automatic replenishment is disabled.

When a required control or resource value is temporarily unreadable, the program waits for a new frame and rechecks it before acting. Use Stop to cancel while it waits. Confirmed constraints, game countdowns and worker failures still apply.

Development is in progress. The current source includes the task configuration interface, recording-based recognition, Auto checks, result journals, navigation primitives and isolated worker supervision. Local Windows bundles include the agent and module runtimes. The complete daily routine still needs an uninterrupted validation run on this version. Only Connect is selected by default.

Select **Daily routine** to collect and dispatch holoWork, collect park character gifts, play the scratch card and High & Low, complete three Cooking rounds with a listed cost of 30 energy each, and drain up to 10 available Solo Live energy using the game's Auto. The program verifies a zero balance from the Live setup screen after settlement and then collects regular mission and menu gift-box rewards. Its day records prevent repeating completed or unconfirmed daily-limited attempts and Cooking rounds. Event rewards are collected manually. Fishing and Jump Rope are separate tasks.

New-profile configuration disables continuing after a failed task. Existing profiles keep their settings. Recorded recovery verified a failed fishing result, two-digit energy editing, event Live result navigation and an expired-item conversion notice. The Holo House handover with a symbolic speaker name now passes offline replay.

Cooking and Jump Rope can award items at low or zero energy. For a positive multiplier and an insufficient balance, the program verifies the shortage notice, balance and cost before starting. It reserves up to the remaining balance against the budget. The actual deduction can be zero. The result screen confirms completion. The program does not refill energy.

Cooking and Jump Rope are connected to their isolated gameplay modules. Turn off entry-only mode and enter the round count for gameplay tests. A blank resource budget adds no session spending limit; a budget of0 permits only an observed zero-cost start. Both minigames support an explicit multiplier of0. A game skipped before starting because of its resource budget no longer passes the GUI task; its journal retains the actual cost, balance and budget. Leave the optional Jump Rope stop score blank to use the module's normal ending condition.

Login rewards can be dismissed through their login-reward heading and footer continuation/blank-area instruction, independent of character artwork, event illustrations or UI colours. After verified login or date reset, a clear continuation footer also handles new illustrations with unreadable headings; this fallback does not apply to arbitrary unknown game scenes. Different reward pages of the same layout are distinguished by their text; an unchanged page is not clicked again, and recovery stops after12 pages. The new generic recognition passed offline tests; native startup across different login layouts remains for user testing.

Cooking, solo Live and multiplayer Live each require a user-entered round count. Fishing is an optional task and uses the second location shown in the reference recording. Once-daily features can be validated at their interaction entry without consuming a play.

When connecting, the program checks the full other-device login notice and its OK button before dismissing it. During scheduled login it retries a confirmed tap-to-start screen at 10% from the left and 80% from the top, at least two seconds apart, until the park is verified or the deadline expires. Taps do not extend the deadline. Login allows 150 seconds, with 15 minutes after update confirmation and no taps during downloads. If the notice appears while opening holoWork, scheduled runs reconnect once and check notifications again only if collection or dispatch has not started. If the notice interrupts gameplay or settlement, the task stops and preserves its progress.

The local Windows schedule starts `tools/run_cycle.ps1` with an interactive, unlocked desktop. It follows the active Daily shortcut and calls `agent/scheduled.py --cycle --at <ISO time with offset>`. This mode always records. It checks holoWork each round, runs daily steps once per game day and drains available energy with in-game Auto and Jump Rope. An unresolved last result blocks a new cycle. Use `-Check` on the launcher to check the installed entry without controlling the game.

Open **Traditional Chinese → Record gameplay (this session)** before starting tasks. The desktop shortcut resets the switch to off on launch. Scheduled runs also default to off. Use `agent/scheduled.py --record` only for a run that needs video, including live validation of changed code. Action logs and results are always kept. The legacy `video` key is ignored. A capture failure in recorded mode stops further actions and releases held keys. Video and logs stay local. Once-daily full tests use fresh attempts from 04:01 UTC+8 after the 04:00 game-day reset. If the local test restriction is enabled and the routine starts during that minute, it waits before sending any game input.

Recorded recovery checks have verified the date-change notice, standard login bonuses, and received-reward pages. Each recognized page is confirmed once before waiting for its next state. Expired Halloween and November membership popup handlers were removed; other announcement layouts stop for validation.

The game must already be open. Its Login and TAP TO START title steps have passed separate recorded checks; TAP TO START has led through park navigation to a complete Auto Live run. An uninterrupted run through both title steps remains pending.

Live preview and automatic connection after device refresh are off in new profiles. After **Start tasks**, the program tries to bring the game forward once and waits up to 15 seconds before stopping without input. If Windows does not switch automatically, click the game window during that time. MFAAvalonia's “Starting Agent” message refers to the local Python process that runs the task rules; it does not use an AI model.

Keep the game in the foreground and unobstructed. The program and recorder use foreground capture, which avoids MaaFramework's transparent-window workaround for minimized games. During park or login recovery, an unknown overlay can get one click in a visually blank area; navigation resumes only if the next scene is recognized.

Live testing has verified map selection, teleport, bounded approach and the fishing setup entry at the second site, 菈米的冰天雪堡. A recorded foreground test from that setup caught three fish with infinite practice bait. A subsequent uninterrupted test navigated from the park, caught one fish at that site, stopped at the configured target and returned to the park. Other bait remains disabled. Navigation verifies the place name before teleporting and handles the player marker covering the fishing icon.

Cooking has passed an uninterrupted recorded round consuming energy and an uninterrupted two-round zero-energy run with isolated DirectML inference, separate fresh resource authorization, stable score and dish-count confirmation, reward collection and return to setup. The round consuming energy confirmed7,210 points and nine dishes; the two free rounds confirmed9,240/8,160 points and eleven/ten dishes. The internal order counter is not treated as the result. Jump Rope has passed an uninterrupted recorded round with a ten-point stop score, fresh resource authorization, score and reward confirmation, the additional event page and return to setup. A following reward task verified returning directly from the minigame to the park. An uninterrupted recorded two-round zero-energy run also verified separate worker authorizations and return after each round. User settings are stored in independent Maa nodes; native integration checks verify that round counts and budgets survive multiple UI option overrides.

Minigame navigation can verify the park's gamepad icon when its small text label is unreadable against changing scenery. The park scene must be confirmed first; ambiguous text does not permit a fallback click.

Cooking and Jump Rope accept an explicit zero-energy setting. The actual widget and setup cost must both read zero, and the remaining resource balance must still be valid. Cooking's recorded two-round run used a zero resource budget with nonzero energy remaining. This option is separate from Live's positive consumption multiplier.

High & Low verifies the table and its 50-coin wager before handing play to the pinned module in a separate process. Conservative uses the module's original strategy with multi-frame flipped-card confirmation and safe cash-out on unreadable flips in the normal branch. Aggressive uses its three-stage strategy. An Aggressive run confirmed three settlements totaling 31,200 coins and returned to the park. The standalone one-hand option uses Conservative play. A full run to the daily cap remains unverified on this version.

Each verified increase in credited coins restarts the High & Low timer. After 27 minutes without a credit, the program stops before the next wager. The worker times out after 30 minutes without a credit.

Solo Live has passed recorded single-round foreground tests with one-energy, nine-energy and zero-energy consumption, plus an uninterrupted two-round test with separate Auto, resource and remaining-budget checks before each song. A zero resource budget permits play only when the observed effective cost is zero; it does not replenish energy or waive Auto-use checks. The game's consumption multiplier remains positive. The current song, difficulty and team must be retained. Multiplayer uses GRADE mode and the game’s automatic song setting. Set the energy multiplier in the game before the run and leave **Include AUTO** checked. The runner selects EXPERT on every multiplayer round, checks the selection on a fresh frame, keeps the existing team, verifies the actual cost and built-in Auto on the ready screen, then advances through the result pages and rematches with **Play again** until the requested round count or resource limit is reached. A recorded one-round test verified matchmaking, automatic song selection, difficulty confirmation, the AUTO LIVE result and the replay menu. Multi-round rematching has only been tested in simulation.

Live result handling checks received GET pages and achievement details before advancing, and waits through transient frames without speculative input. The recorded two-round run verified both extra reward types. Next-button stability is measured on the control itself so continuing character and rank animations do not block progression.

holoWork has passed an uninterrupted recorded collection-to-redispatch test, including reward confirmation, retained team settings and fresh countdowns while existing work continues. Built-in team recommendation is available for fully empty assignments; partially filled visible teams stop for review. The task is skipped when no completed-work notification is available.

Park gifts passed one uninterrupted recorded run covering all three GET rewards and return. The route waits through teleport fades and brief marker animation, and supports changing daily characters. Camera corrections calibrate the observed marker response, remain bounded to40pixels per move and12moves, and stop if fresh marker evidence moves in the wrong direction. A fresh-day lottery run also passed uninterrupted recorded entry, dialogue, one scratch, GET confirmation and return to the park.

Once-daily attempts are recorded before the first interaction. A failed lottery attempt can resume its verified, still-open introduction once after checking the finalized original recording and a new active recording. Holo House recovery additionally requires the same game window and matching handover text, nameplate and surroundings. The gift recovery guard has passed offline tests. Attempts with no verified open dialogue stay locked for the game day and are excluded from remaining gift locations.

Reward collection checks daily, weekly and season missions, the pass, achievements and the gift box. Event missions are left for manual collection. The program clicks each claim once and checks that the reward was received or the button was disabled before continuing.

An optional local `config/game-window.json` stores the game window placement. Set `left` and `top` to the outer window origin and `width` and `height` to the client size, all in physical pixels. Each task checks the placement before gameplay. An invalid or unreachable placement stops the task before input.

Development and test copies can share daily-attempt records by setting the same absolute `attempt_directory` in their local `config/recording.json`. Preserve and merge existing records before enabling this setting. Without the setting, the original per-application data directory remains in use; records are not moved automatically.

## Development

On Windows, open the daily program via its desktop launcher (`runtime/python/pythonw.exe -I -B -X utf8 agent/desktop.py` from the bundle directory). Before matchmaking or choosing Play again, the multiplayer runner starts an independent supervisor for that round. It allows up to one minute for matchmaking plus a short capture allowance. Only fresh recognized preparation frames can extend the preparation window. Cancellation, timeout or loss of the parent stops the program's input and releases held controls. The game continues its own countdown.

With enough time on the difficulty page, the program presses **Confirm** only after checking in-game Auto, remaining Auto uses and the energy cost. When the countdown is nearly over, the game starts the song itself. The program proceeds to settlement only with verified Auto and cost, and counts the round only after recognizing the **AUTO LIVE** result.

Four recorded multiplayer frames passed actual Maa OCR replay for ready-page recognition and countdown values 30, 27, 25 and 21. Fixed heading, Auto text and difficulty labels distinguish the page from song selection when shared artwork confuses the template. Countdown evidence alone never authorizes a start; an obscured Auto switch or unreadable resource balance prevents the program from pressing **Confirm**.

The independent supervisor owns a dedicated click process. A native readiness check acquired a 1280×720 frame without dispatching clicks. Simulated tests check that timed-out or interrupted runs clean up the click process while leaving the game open, and that a successful **Confirm** requires the exact click sequence and a released-input acknowledgement. The updated countdown flow still awaits in-game validation.

`runtime-packages.lock.json` pins the CPython embeddable archive and the exact package metadata versions used by the separate agent and minigame interpreters. `tools/prepare_portable_runtime.py` validates installed distribution file hashes before copying, excludes local metadata and bytecode, and checks imports without game input. Its explicit module paths keep user packages outside the runtime.

`tools/build_development_bundle.py` accepts the pinned GUI archive and both prepared runtimes. It requires clean committed source, preserves pinned upstream code and model identities, and creates a file-hash inventory. Output must be a new directory. Use `--verify --output <bundle>` before first launch; runtime settings and logs generated later change that pristine inventory. The resulting local development bundle still requires .NET10 and the Microsoft Visual C++ runtime. It is not a binary release or acceptance of the full daily flow.

Add `--check-modules` to build or pristine verification on a Windows DirectML machine to load the copied Cooking and Jump Rope dependencies and warm up their models without game input. Both copied-module checks have passed. The rebuilt development bundle passed one native round each of Cooking and Jump Rope, with both videos fully decoded and recording readiness preceding game input. Two catches at the second fishing location also passed. Event-home recognition for reward collection now uses fixed control labels rather than changing artwork or task badges. A recorded native run verified daily/free task navigation, empty reward checks and return home; the updated path with claimable rewards remains pending.

Use Python 3.13 x64 and .NET 10. Install `requirements-dev.txt`, then run:

```powershell
python tools/build_resources.py
python tools/validate_resources.py
python -m pytest -q
```

Clone with submodules. `dependencies.lock.json` records the selected upstream commits. Upstream modules require their own runtime dependencies and models; the Maa agent environment is kept separate. See `THIRD_PARTY_NOTICES.md` and `upstream/holodori/LICENSES.md` for component notices.

For the separate Jump Rope interpreter, install `requirements-modules-jump.txt` and run `python tools/check_jump_runtime.py`. This performs DirectML model warmup without game input; optional `--sample` arguments verify rope and player-marker detection on local game-only frames. Fifteen warmup frames and three reference frames passed on the development machine. This does not validate gameplay timing or enable the task's worker.

In the prepared module environment, install the additional High & Low dependencies with `python -m pip install --no-deps -r requirements-modules-high-low.txt`. Its OCR uses the ONNX Runtime supplied by `onnxruntime-directml`.

The Jump Rope worker requests a separate parent authorization for each round after its first captured frame. The parent rechecks the actual cost, resource balance and budget before starting. Adapter tests cover readiness, cancellation and stale authorization; the native test verified the handshake and the configured stop score. The optional stop score accepts1–999. An uninterrupted two-round zero-energy Jump Rope run has also passed native acceptance.

Cooking model preparation uses the pinned `models-manifest.json`. Run `tools/prepare_cooking_models.py --source <directory-containing-models>` to verify every file before copying it into the ignored module asset directory. The isolated interpreter can install `requirements-modules-cooking.txt` and run `tools/check_cooking_runtime.py`. Ten cached model files matched the manifest; DirectML warmup of the four selected models and inference on three recording frames passed without game input. Each gameplay worker accepts one separately authorized round after warmup and capture readiness, and requires a natural end with stable result digits. Cancellation and parent loss set the upstream stop file.


## Scheduled startup

From the bundle directory run `runtime\python\python.exe -I -B -X utf8 agent\scheduled.py --at 2027-01-01T04:10:00+08:00 --selected` with the intended date and time. This is a one-time foreground run. Keep the process and desktop available. Omit `--at` to start immediately or omit `--selected` to connect to the home screen only. The program opens the game through Steam when needed and taps the start screen at 10% from the left and 80% from the top.

Save the default profile first. Tasks run sequentially with the saved selections and parameters. Avoid concurrent runs. A scheduled queue cannot start twice for the same time. Check the records after partial completion and resume only unfinished tasks.

The following verification modes run separately from `--selected`. Keep the game in the foreground.

- `--park-catalog` scans the park list and records visible names without selecting anyone.
- `--park-role 彗星` locates a short name by group and scrolling, checks the preview and reopens the list to confirm the saved character. The Live leader stays unchanged.
- `--check-park-ui 彗星` also opens notifications, the minigame list, the Live portal and the multiplayer menu, then returns home.
- `--live-leader "Bijou,Shiori"` switches leaders in solo setup, reopens the selection menu to verify each change and leaves the last selection active. Each leader loads a separate team that may be empty. The program does not fill teams or start a round in this mode.

Use `--afternoon-work` to connect and run only holoWork from 16:00 to 03:59 UTC+8. Collection and dispatch share one attempt per slot, with independent records for the morning and afternoon.

For a recurring check, use `--work-round --at <ISO-8601 timestamp with UTC offset>`. Reuse the same scheduled timestamp on retries. Each round checks for completed work, collects and redeploys available teams, and returns home. Active assignments are preserved.
