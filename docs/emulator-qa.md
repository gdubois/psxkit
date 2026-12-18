# PS1 emulator QA — driving an emulator in code

How to boot, drive, observe and debug a patched PS1 build headless and
deterministically, so a build can be QA'd without a human playing it first.
This is the PS1-side reliability reference for this toolkit. The generic
multi-platform harness (route format, contact sheets, visual-QA gate, playtest
subagents) lives in the `translate-retro-game` skill's
`references/emulator-qa.md`; this document is PS1-specific: the PCSX-Redux
backend, what it has been proven to do, where it is limited, and the traps that
have produced wrong conclusions in this project. The DuckStation backend — the
ship target in ffvii-shinra — is covered in its own reference,
`duckstation-qa.md`; the two backends fail in different places.

Every claim below marked **proven** was observed in the ffvii-shinra QA runs
(PCSX-Redux on Windows, PS1 builds patched by `psxkit.iso`/`psxkit.cave`).

## Verdict at a glance

| Capability | Reliable? | Mechanism |
|---|---|---|
| Boot a build headless, no window/focus | **yes** | `emu.py` → `pcsx-redux.main -no-ui` |
| Inject controller input | **yes — deterministic** | route file; byte-identical shots across sessions |
| See the screen | **yes** | `--shots` / `--sheet` / `final.png` |
| Read RAM (watch a variable) | **yes**, with the r32 caveat below | `PCSX.getMemPtr()` probe |
| Dump RAM | **yes** | `L.dump_ram`, `ramdump.lua` |
| Control the run, detect failure | **yes** | `--frames`, `--timeout`, exit codes |
| Savestates / memory card | **yes** | `--state-*`, `--sav` |
| Breakpoints / watchpoints | **limited** | `--debugger` interpreter, region-dependent; no hardware watchpoints under dynarec |

Short answer: **input, screen, RAM reads, run control and savestates are
reliable and proven.** Debugging (breakpoints, watchpoints, single-step) works
only in specific game regions and has hard limits; treat it as a scalpel, not a
routine tool.

## The harness

`emu.py` (from the skill: `python3 tools/skill.py` prints the skill folder)
boots the image, runs a scripted route, takes shots and exits with a real code:

```
python3 -X utf8 $SKILL/scripts/emu.py "Disc 1.cue" --out work/qa/run \
    --route tools/routes/boot.txt --frames 700 --timeout 150 \
    --script tools/qa/probe.lua
```

- **Image:** a `.cue` (preferred; AGENTS.md boot QA uses it) or the `.bin`. The
  whole disc set must be present beside it.
- **Emulator lookup:** `--emu`, then `tools/**/` in the repo (each project
  builds its own — see the skill's `setup.md`), then env `PCSX_REDUX`. On
  Windows run `pcsx-redux.main` directly: `pcsx-redux.exe` is a launcher that
  drops the stdout pipe, so `-no-ui` opens a console window instead.
- **Speed is SPU-paced.** The driver sets `PCSX.settings.spu.Mute = true` and
  `spu.Speed = 8`, so ~2,100 frames take ~6 s instead of ~40 s. A run that
  looks "stuck" may just be SPU-paced and slow — check CPU before calling a hang.
- **Determinism (proven):** the same route on the same build produces
  byte-identical deep screenshots across sessions; route-driven taps land
  reliably (menu → New Game → prologue reproduced exactly). This is what makes
  route-based QA trustworthy.

## Capabilities

### Input

A route file is one step per line, `FRAMES BUTTONS`; `-` is no press. PS1
buttons: `cross circle square triangle l1 r1 l2 r2 start select up down left
right`. Hold a press 4–6 frames — a 1-frame tap is often missed. Japanese games
confirm with **circle** and cancel with cross, and `--mash` defaults to cross, so
pass `--mash-key circle` for them. Wait on a screen condition (a RAM flag or
pixel), not on a frame count you hope is right.

### Screen

`--shots 120,600`, `--shot-every N`, `--sheet`, and always `final.png`. Shots are
written as `.psx` (5-byte header + raw pixels) and converted to PNG. Resolution
follows the game mode (320×240 or 640×480); while the display is off a shot is
0×0 (stored as one black pixel), so `sheet.py` handles mixed sizes. Read the
contact sheet, not individual frames.

### RAM read and dump

Read main RAM (2 MB) from a probe with `PCSX.getMemPtr()`:

```lua
local ffi = require("ffi")
local mem = ffi.cast("uint8_t*", PCSX.getMemPtr())
local function off(a) return a - 0x80000000 end   -- KSEG0 main RAM
```

`off(a)` and `a & 0x1FFFFF` are equivalent for a KSEG0 address. `L.dump_ram(path)`
writes the whole 2 MB; `ramdump.lua` dumps every `RAM_EVERY` frames for
`ramsearch.py`. **Reading a 32-bit word has a trap — see pitfall 1.**

Reads are reliable. **Writes/pokes are possible but their observed effect under
PCSX-Redux's dynarec has been unreliable** in this project (the ffwd investigation
records "poke evidence is void"); prefer read-only probes plus static analysis for
hypothesis testing, and treat a poke that "does nothing" as unproven until
re-checked another way.

### Breakpoints and debugging — limited, know the walls

`--debugger` switches PCSX-Redux to the interpreter and enables `L.on_exec`,
`L.on_read`, `L.on_write` and `PCSX.addBreakpoint`. Constraints, all measured:

- The interpreter is several times slower than dynarec.
- It **hard-freezes in some game states** (a Junon battle state froze at ~f2200;
  the Disc 1 opening-battle region traced 1590+ frames clean). Region-dependent —
  confirm a trace works in the target region before trusting a "never fired".
- It **can stall CD loads** (a battle hung on "Now Loading" only with it). For a
  long draw log, prefer a debug build that appends to a RAM ring buffer read from
  `L.on_frame` with `getMemPtr` — no debugger, full speed.
- **Hardware watchpoints are unavailable under dynarec** (JIT). Per-frame
  watchpoints drop throughput to ~1.3 fps. Reach-the-code and watch-a-word are
  mutually exclusive modes.
- `L.on_exec`/`on_read`/`on_write` call `PCSX.resumeEmulator()` and return
  `true`; a raw `PCSX.addBreakpoint` invoker returning `false` deletes the
  breakpoint after that one hit. Register exec hooks at script load, not from
  `L.on_frame` (the driver rejects late registration without `--debugger`).

### Run control and failure taxonomy

- `--frames N` stops after N frames or the end of the route.
- `--timeout SEC` is **wall clock** (default 300). On timeout `emu.py` kills the
  whole process tree and exits **124**. It kills the tree because an orphaned
  `pcsx-redux.main` blocks the next run.
- Exit codes: **0** ok, **2** Lua error (message printed), **3** smoke failed,
  **124** timeout. Both emulators swallow Lua errors silently; the driver
  pcall-wraps every callback so they surface.

Tell the three failure modes apart before "fixing" anything:

| Symptom | Reading |
|---|---|
| Exit 124, log stops mid-run | timeout kill — raise `--timeout` or shorten the route |
| Frames stop advancing, CPU ~0% | **freeze/hang** in the game or a hook |
| Frames advance slowly, CPU high | **crawl** — host contention or SPU pacing, not a hang |
| Exit 2 | Lua error in a probe/driver |
| Exit 3 | smoke test failed (flat-colour final frame) |

A probe that logs a heartbeat each frame is the cheapest hang detector: if the
heartbeat stops, frames stopped.

### Savestates and memory card

`--state-out` / `--state-in` / `--state-every N`. PS1 states are uncompressed
(~21 MB). **Take them on a quiet screen** (title, field, menu): a state taken
during boot, or with an FMV loaded, hangs on black after the next input. States
keep the old VRAM and code — regenerate them after font/graphics/code edits.
`--sav card.mcd` boots with a fresh memory card copy (the user's file is never
written); without `--sav` the portable card beside the exe persists between runs,
so a title menu may open on LOAD GAME. DuckStation savestates cannot be loaded
here — ask for a `.mcd` or a screenshot instead.

### BIOS

`--bios`, env `PSX_BIOS`, or `tools/bios/scph*.bin` (the skill's
`fetch_emu.py psx-bios` saves SCPH-5500, right for Japanese games). Without one
the bundled OpenBIOS is used — fine for a smoke test, but use the real BIOS when
checking a scene.

## Traps that have produced wrong conclusions

1. **LuaJIT integers are 32-bit signed — word reads overflow.** Combining bytes
   with `mem[o+3] << 24` (or `* 16777216`) overflows int32 when the top byte is
   ≥ `0x80`, and `string.format("%08X", …)` then sign-extends it, printing
   `FFFFFFFFxxxxxxxx` for a perfectly valid word. This silently corrupted probe
   output (a cave word `8F191568` logged as `FFFFFFFF8F191568`). **Combine bytes
   as Lua numbers (doubles), never as cdata int32:**

   ```lua
   local function r32(a)
     local o = off(a)
     return tonumber(mem[o]) + tonumber(mem[o+1]) * 256
          + tonumber(mem[o+2]) * 65536 + tonumber(mem[o+3]) * 16777216
   end
   ```

   The same signed-32-bit rule bites bit tests: `x & 0xFFE00000 ~= 0x80000000`
   is always true. Shift the bits down and compare small values.
2. **Never pipe `emu.py` through `| tail`.** The pipe hides the exit code (a
   failed build got tested anyway) and `| tail -0` has killed a run before it
   started. Redirect emu.py and build output to a file.
3. **Stray emulator processes.** On timeout `emu.py` kills the tree; check for
   orphaned `pcsx-redux` processes if the next run misbehaves.
4. **`--debugger` can stall CD loads and freeze some states** (above) — a "hang"
   under `--debugger` may be the debugger, not the build.
5. **Watchpoints under dynarec are a dead end** (above) — do not burn emulator
   hours trying to set one in JIT mode.
6. **Savestate timing** — boot/FMV states hang on black; retake on a quiet screen.
7. **The Windows launcher drops stdout** — run `pcsx-redux.main`, not
   `pcsx-redux.exe`.

## A pinned reliable invocation

The shape that has run clean and fast on the retail/translated sets (adjust
`--out`, image and probe):

```
python3 -X utf8 $SKILL/scripts/emu.py "<Disc 1>.cue" --out work/qa/baseline \
    --route tools/routes/boot.txt --frames 3000 --timeout 90 \
    --script $SKILL/scripts/lua/probes/watch.lua
```

Success criteria: exit 0, a `final frame` line in `log.txt`, and a `final.png`
that matches the expected screen. Raise `--timeout` for long routes (a
~30,000-frame run hit 124 at the 300 s default).