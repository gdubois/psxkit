# DuckStation QA — the ship-target PS1 backend

How to boot, drive, observe and debug a patched PS1 build on DuckStation-Qt
from code, and where this backend's walls are. This is the DuckStation-side
counterpart of `emulator-qa.md` (the PCSX-Redux backend); the generic
multi-platform harness lives in the `translate-retro-game` skill's
`references/emulator-qa.md`.

DuckStation is the ship target: the user plays on it, so the final proof of
any behavior change happens here. It is not a drop-in replacement for the
PCSX-Redux harness — the two backends fail in different places, and the
division of labor below is measured, not assumed.

Every claim below marked **proven** was observed in the ffvii-shinra QA runs
(DuckStation-Qt on Windows, PS1 builds patched by `psxkit.iso`/`psxkit.cave`).

## Verdict at a glance

| Capability | Reliable? | Mechanism |
|---|---|---|
| Headless boot | **no headless mode** | GUI-only Qt window; parked offscreen and kept foreground (`dsinput.offscreen`) |
| Drive from code (QA fork) | **yes** | MCP server (Streamable HTTP): taps, speed, RAM read, screenshots - no per-session flakiness (**proven** 2026-12-18) |
| Inject controller input | **yes — but flaky per session** | PostMessageW keys; a pad-alive probe gates every run |
| See the screen | **yes** | F10 screenshot + pixel probes (`dsscreen.py`) |
| Read RAM, any address | **yes** | GDB-remote `m` packet (`dsgdb.py`) |
| Write RAM | **implemented; effect proven by behavior** | GDB `M` packet (limit-bar pokes, clock jumps) |
| Watchpoints | **dead end** | `Z2` never stops under DS's dynarec — poll the word instead |
| Savestates | **yes, with a code-carry caveat** | F1/F2 hotkeys; a state carries the capturing build's code |
| Offline state forensics | **yes** | `parse_duckstate.py` (zstd/zlib blob, marker-word RAM base) |
| Frame-counted runs | **no** | wall-clock driving; failures are log-detected, not exit-coded |

Short answer: **RAM reads, screenshots, savestates and state-resume driving
are reliable. Input works but must be gated: whole sessions go dead while
Qt hotkeys keep firing. Watchpoints are a dead end — poll words.**

## Choosing a backend

- **PCSX-Redux** (`emu.py`) for deterministic frame-counted runs,
  byte-identical screenshots and headless execution.
- **DuckStation** when PCSX-Redux is blind: credits input (PCSX-Redux honors
  no injected shape there — **proven**; DS honors the START skip),
  scratchpad/IRAM reads (no PCSX Lua API; the GDB server reads any address),
  or when the proof must happen on the ship target itself.
- Cold boot on DS at native speed is impractical - the opening movie presents
  at 14.95 fps on retail and patched builds alike, ~15 minutes boot-to-battle
  (**proven**, 2026-12-18). The QA fork's MCP `set_speed` lever collapses the
  cold path to 150 s (**proven**, 2026-12-18, `dsmcp.py`); the save-state
  entry stays the episode-QA path. (`dsepisode` carries a fast-forward lever
  for the movie - the TAB hotkey via `ff()`, `--no-ff` to disable - but its
  latch is unconfirmed on a live run, so the state path stays the reliable
  entry.)

## Setup (one time)

- **Binary:** `tools/duckstation-mcp/duckstation-qt-x64-ReleaseLTCG.exe` —
  project-local QA fork (ships the MCP server), gitignored like the disc images.
  `tools/duckstation/` holds the official build, whose auto-updater overwrites that tree in
  place (2026-12-19): `dslaunch.py` boots only the fork tree, readiness is the spawned pid
  owning the GDB port, and `[Logging] AutoUpdaterDialog = false` in the shared settings.ini
  keeps the update popup away.
- **Config:** `settings.ini` in DuckStation's data dir
  (`~/Documents/DuckStation/` in this project's runs; `screenshots/` and
  `savestates/` are siblings). Three gates, all required:
  - `[InputSources] RawInput = false` — with raw input on, Windows raw input
    never sees posted or injected keys: every pad tap is void while Qt
    hotkeys (F1-F12) still fire, so the emulator looks alive and every press
    is dead (**proven** 2026-12-17). The file is CRLF — a plain
    `s/true/false/` sed misses it.
  - `EnableGDBServer = true`, `GDBServerPort = 2345`.
  - `PauseOnFocusLoss = false` — the parked window keeps running.
- **Pad bindings (keyboard):** up/down/left/right = W/S/A/D,
  circle/cross/square/triangle = L/X/Z/C, L1/R1 = Q/E, L2/R2 = 1/3 (the
  ffwd chord), Start = RETURN, Select = BACK.
- **Save-slot discipline:** F1 load, F2 save, F3/F4 slot select. F2 writes
  the *selected* slot and slot 1 is the user's playtest save: select slot 2
  before any driver run, and verify by `savestates/` mtimes. Shared captures
  live in the repo's `save_states/` (gitignored), e.g.
  `limit available.sav` (mid-battle, LIMIT ready).
- The drivers assume DuckStation is already running with the disc loaded.
  `dslaunch.py` starts it for you: spawn with a disc or a save state, check
  the three gates above first, then block until the GDB port accepts a
  connection (a bare TCP connect, so the driver owns all emulation state).
- **Never on the user's desktop (user ruling 2026-12-19, re-asserted
  2026-12-21):** `launch()` parks the window offscreen at (-32000, -32000)
  via `park_window()` before returning — the window flashes for ~1 s
  between GUI creation and GDB readiness, then is gone. Do not launch DS
  by hand or from any path that skips `launch()`, and never minimize:
  a minimized window takes Qt hotkeys (F1-F12) but drops pad keys
  (verified 2026-12-17), so the game looks alive while every tap is void.
  Parking keeps the window restored and `PauseOnFocusLoss = false` keeps
  it running; the MCP and GDB paths never need it on-screen. If a window
  ever appears, park it immediately with
  `dsinput.offscreen(dsinput.find_hwnd(), activate=False)`.

## The components

All in the consumer repo's `tools/qa/` (ffvii-shinra):

| File | Role |
|---|---|
| `dslaunch.py` | Launch DS from code: spawn with a disc or save state, verify the settings gates, block until the GDB port is reachable |
| `dsgdb.py` | Minimal GNU remote-serial-protocol client: `m`/`M` read/write, `Z2`/`z2` watchpoints, `g` registers, hit loop |
| `dsinput.py` | Key injection (PostMessageW), mouse (SendInput), window find/foreground/offscreen parking |
| `dsscreen.py` | F10 screenshots read back as state: title-menu hand, battle-menu hand, scene class |
| `dsroute.py` | Wall-clock route player, same `<frames> <key>` format as the PCSX harness |
| `dsepisode.py` | The episode driver: prologue → bar pokes → command-menu recipe → clock sampling |
| `dsmcp.py` | MCP transport client + the cold boot-to-battle driver (reset, credits skip, menu gate, New Game confirm, intro speed-up, route cycle) over the fork's MCP server |
| `dsrestore.py` | Load a save state; verdict frozen vs live (clock word + pixel diff) |
| `dsprobe.py` | Step-verified input-liveness probe for a session |
| `dsmenu.py` | Title-menu drive to a New Game launch, screenshot-verified |
| `dslim.py` | Clock-threshold experiment (observe / jump / end) via GDB writes |
| `parse_duckstate.py` | Offline `.sav` forensics: RAM words and regions, no emulator |
| `dswin.ps1` | PowerShell `PrintWindow` capture (F10 alternative) |

## Capabilities

### MCP server (QA fork) — the reliable control plane

The QA fork ships an MCP server (Streamable HTTP on 127.0.0.1:2346) exposing
reset, set_speed, press_button, read_memory, write_memory, take_screenshot and
friends. `dsmcp.py` is the client plus the cold driver. Transport facts, all
measured 2026-12-18: `initialize` returns the session id in the
`MCP-Session-Id` response header and every later call must carry it; sessions
expire between runs, so a client re-initializes per run; `take_screenshot`
rejects relative paths with a non-JSON error body (resolve paths
client-side); each reply is JSON-RPC whose `content[0].text` is itself JSON.

Reliability: every `press_button`, `set_speed`, `read_memory` and
`take_screenshot` call landed across four cold driver runs the same day. The
per-session dead-pad flakiness above is specific to PostMessageW injection,
not to DuckStation input itself.

The cold sequence it drives, with the proven gate chain: reset, START-spam
the credits until the title menu is on screen (hand glyph **and** the sword
blade band - the boot logo's white glyphs false-positive the hand bands
alone), self-correcting New Game confirm (the menu ignores input while
fading in, so each iteration re-reads the hand and re-presses Up while it
rests on Continue; a stray Continue confirm lands on the save-select screen,
scene 'slot', and Start backs out), intro at 6x for 35 s, then the route
cycle until the battle word reads 2. Proven cold run: menu 12.4 s, confirm
15.3 s, battle at route cycle 3, 150 s total wall.

### Input — works, gated

Keys go to the window with PostMessageW, not SendInput: SendInput never
reaches DuckStation's Qt queue (**proven** 2026-12-17 — a Notepad control
accepted the same burst that DS ignored). Two measured conditions on top:

- Qt dispatches key events only to the **active** window: every tap
  re-asserts foreground first (`dsepisode.tap`), or presses drop
  intermittently (2026-12-18).
- A minimized window takes Qt hotkeys but **not** pad keys: park offscreen
  and keep it foreground instead (`dsinput.offscreen`).

Injection is flaky **per session, not per tap** (2026-12-18, three
sessions): a session whose injected keys never land reads a `0x0` pad word
for its whole life while F1-F4 hotkeys still fire, so saves and loads work
while every pad tap is void — one run aborted with a misleading "title menu
never came up". The gate: `dsepisode.pad_alive` holds Up, reads the game's
pad word, and retries until a deadline instead of giving up on the first
read: the word stays `0x0` until the game is past boot and reading port 1,
so a merely-booting session must not be called dead. It returns the instant
the word goes live; only a genuinely dead session runs out the clock. A
~60 s settle before the first tap showed a live pad word where an early
first tap left the session dead for its life.

### Screen — F10 plus pixel probes

F10 writes a PNG of the whole window to `~/Documents/DuckStation/screenshots`
(the frame moves with the window; black margins are the game's own
background). `dsscreen.py` locates the frame, then measures inside it with
frame-relative crops: which title-menu entry the hand points at, which
battle-menu row it points at, coarse scene class (slot panels / dark /
other). The crop bands are measured constants on specific window sizes —
re-measure after a resolution change. A drive loop verifies a tap landed by
probing the result, never by trusting it.

`dswin.ps1 -Mode shot` is the alternative: `PrintWindow` with
`PW_RENDERFULLCONTENT` captures the client area without a hotkey.

### RAM — the GDB server is the backbone

`dsgdb.py` speaks the GNU remote serial protocol to port 2345: `m` reads,
`M` writes, `Z2`/`z2` watchpoints, `g` registers (big-endian on the wire —
`dsgdb.bswap32` before use), `\x03` + `?` to interrupt. Reads are the
backbone of every driver: state polling, word watches, the episode recipe.
Any guest address is readable — scratchpad and IRAM included, which the
PCSX-Redux Lua API cannot reach.

FF7 words this harness keys on (game-specific):

| Word | Address | Meaning |
|---|---|---|
| battle mode | `0x800F7DAA` | 2 while a battle runs |
| command menu | `0x800F3896` | 1 once the menu is open |
| pad (port 1) | `0x80062D78` | button halfword, active-high |
| cutscene clock | `0x80051568` | the episode advances it per frame |

Writes (`M`) are implemented and used — the episode recipe pokes the three
party limit bars to `0xFF` (the command-menu builder reads the bar from RAM
every frame), and `dslim.py` advances the clock word ~4000 counts per poll
as a pure data write, no code hooked. A write's effect is proven by the
game's behavior in response, never by the write itself.

**Watchpoints are a dead end.** `Z2` arms fine but never stops under
DuckStation's dynarec: a 40 s armed window logged zero hits while the clock
advanced at full rate, measured twice (2026-12-18). Poll the word instead
(`dsepisode.sample_clock`, 2 Hz) — same measurement, no watchpoint.

### Savestates — fast entry, code-carrying

F1 load / F2 save / F3-F4 slot select. A DS state restores in seconds and
lands exactly where it was captured — the episode-QA entry point is a state
(`save_states/limit available.sav` drops into a running battle with the
command menu up; `dsepisode.py --in-battle` resumes from it without the
credits, title-menu and route phases).

Two measured caveats:

- **A state carries the capturing build's code** (full 2 MB main RAM, EXE
  text and every loaded module): restoring a state captured from build X
  onto build Y runs X's code. A hook baked into Y is invisible after any
  restore of an un-hooked capture, and a pre-hook state erases a hook on
  restore. Hook QA captures must come from the hooked build; a state is
  valid only on a build whose layout matches the capture.
- **Winning a state-resumed battle freezes the post-battle screens** (two
  independent sessions, 2026-12-18: the gained-gil screen ignores input; in
  the other the field reads a dead pad while the loop still presents). QA
  that must continue past a state-resumed battle's victory is broken on DS.

`dsrestore.py` is the frozen-vs-live verdict tool: frozen means BOTH the
clock word stays flat AND consecutive screenshots are pixel-identical
(frames alone can lie — a battle idle frame repeats; the clock alone can lie
— a cutscene hold freezes it legitimately for moments).

**State version ceiling (measured 2026-12-22):** the shipped fork exe
(`tools/duckstation-mcp/duckstation-qt-x64-ReleaseLTCG.exe`, built
2026-09-23) tops out at save-state version 87 and rejects newer
states ("Save state is incompatible: maximum version is 87 but state
is version 109" in `duckstation.log`). Two lies hide the rejection:
`-statefile` at startup leaves the system never-started (MCP binds,
`read_memory` answers "System not running"), and MCP `load_state`
returns `{'status': 'loaded'}` while MODE stays 0x0000 forever.
Gate every restore on MODE settling nonzero (`probe_slot_cast.py`),
never on the API reply. The fork source in `work/ds-mcp-src` was
ported to upstream master (SAVE_STATE_VERSION 109, commit
`3ea7b035f`) but `src/core/mcp_server.cpp` does not compile against
the new controller API (79 errors) — a rebuild is blocked on that
port. Capture QA states with the shipped fork exe, not the user's
DuckStation 1.4; a state saved by 1.4 cannot be loaded by the
harness.

`parse_duckstate.py` reads a state offline — container magic `DUCC`
(`0x43435544` LE), version, title/serial, 14 header u32s at `0xA8`, then a
zlib (type 1) or zstd (type 2) blob of host-order u32 words (version 109 as
written by DuckStation 1.4). The RAM base is not stored: locate it by
searching the blob for one known guest word (`--pattern-ram` + `--pattern`),
then dump any word or region. This is how the 2026-12-17 black-screen
freeze was proven offline.

### Run control — wall-clock, log-detected

There is no frame counter and no headless exit-code taxonomy like
PCSX-Redux's `emu.py`: drivers run against wall-clock (DuckStation presents
at ~59.82 VPS, so a frame is ~16.72 ms — `dsroute.py`'s `FRAME_MS`), and
failure surfaces in each driver's `log.txt` ("pad injection dead", "title
menu never came up; abort", ...). Read the log, not just the exit code.

`dsroute.py` plays the same `<frames> <key>` route files as the PCSX
harness, timed in wall-clock milliseconds; `--offscreen` parks the window,
`--shot-every` drops F10 checkpoints, `--dry-run` prints the schedule.

Route replay on DS must be **movie-safe**: an authored opening-battle route
written for PCSX-Redux's frame cadence from boot lands its early steps
inside the ~4-minute opening movie when replayed from prologue-done, where
the game ignores input. `dsepisode.replay_route` cycles the route until the
battle-mode word flips — movie-safe and field-safe at once.

## Traps that have produced wrong conclusions

1. **`RawInput = true` makes every injected key dead to the pad** while Qt
   hotkeys still fire (above) — the emulator looks alive, every press is
   void. First thing to check when "the keyboard is dead".
2. **SendInput never reaches the Qt queue** — PostMessageW does (above).
3. **Minimized ≠ parked**: a minimized window takes hotkeys but not pad keys.
4. **Qt dispatches keys only to the active window** — re-assert foreground
   before every tap.
5. **Pad injection is flaky per session** — gate every run on `pad_alive`;
   a dead session mimics a broken build ("title menu never came up").
6. **Cold boot is a ~15-minute movie crawl** — don't budget one; use a state.
7. **States carry loaded code** — shape bisects against a stale state measure
   the stale code, not the shapes.
8. **Post-battle freeze after a state-resumed victory** — the state route
   cannot produce a second battle.
9. **GDB watchpoints never stop under dynarec** — poll words; do not burn
   emulator hours arming `Z2`.
10. **GDB registers are big-endian on the wire** — `dsgdb.bswap32` before use.
11. **The `INPUT` struct's `cbSize` is validated against the OS's own
    `sizeof(INPUT)`** — the union must carry the largest variant (mouse), or
    SendInput fails.
12. **Window Z-order can put a secondary dialog (updater) first** —
    `dsinput.find_hwnd` prefers the window whose title names the disc.
13. **The credits-skip window is wide**: the roll can start a minute-plus
    after launch, so a fixed Start pair at +3.5/+5.5 s misses it entirely;
    tap every ~2.5 s until the menu is on screen.
14. **Credits input is backend-specific**: DS honors the START skip,
    PCSX-Redux honors no injected shape there — never build a clean-boot
    capture chain on PCSX-Redux.
15. **The boot logo false-positives the title-hand gate**: its white glyphs
    score inside the hand bands at ~10 s. Gate the menu on the hand glyph
    plus the sword-blade band (`dsscreen.menu_sword`).
16. **The title menu ignores input while fading in**: the first tap after the
    menu gate lands on nothing. Re-read the hand each iteration and re-tap.
17. **A stray Continue confirm lands on the save-select screen** (scene
    'slot', empty slots): Start backs out; treat scene 'slot' as "not the
    menu gone" in any menu-exit gate.
18. **MCP `take_screenshot` rejects relative paths** with a non-JSON error
    body, and **MCP sessions expire between runs**: resolve paths
    client-side and re-initialize per run.

## A pinned reliable invocation

The cold boot-to-battle path (MCP control plane, proven 2026-12-18):

```
# prerequisites: the QA fork running with the disc loaded (its MCP server
# on 127.0.0.1:2346; the client re-initializes the session itself).
python3 -X utf8 tools/qa/dsmcp.py --shots work/qa_mcp
```

Success criteria: the log's `menu up` line (hand + blade gate), and a timings
dict with `battle` 1.0 and `total` around 150-200 s. `battle` 0.0 with a
non-zero `total` means a gate failed: the shots dir carries the frame the
last gate saw.

The state-resume episode path (the DS entry point that works):

```
# prerequisites: DS running with the disc loaded; slot 2 selected;
# save_states/limit available.sav loaded (F1) - lands mid-battle, menu up.
python3 -X utf8 tools/qa/dsepisode.py --in-battle --out work/ds_ep --seconds 75
```

Success criteria: the log's `pad probe` lines read a non-zero pad word (the
gate), the battle-mode word reads 2, the recipe's `down`/`confirm` lines
land, and `clock samples` shows the episode advancing. Any "abort" line is
the failure; the log carries the state timeline that locates it.

Restore-safety verdict after a mid-episode save (F2):

```
python3 -X utf8 tools/qa/dsrestore.py --out work/ds_restore --seconds 30
```

Prints `frozen` or `live` from the clock word plus a pixel diff.
## Loading a user save card (2026-12-20)

- Install the `.mcr` as the DuckStation memcard: copy to `memcards/FF7-Shinra.mcd` (the game's
  memory-card path inside the DS user directory); Continue then becomes live on the title.
- Continue opens TWO slot screens with no fade between: a mini panel (full-width blue top bar with
  white text) and the full "Please select a save file" screen. The full screen's mid-frame is flat
  panel blue (16,16,166) - a scene classifier that only reads the top band sees it as dark and
  stalls. `tools/qa/dssummon.load_save` treats it as a sequence: slot-class tap, then 'other'
  straight after a slot tap is the full screen (tap, cap 2), 'other' after the load fade is the
  field.
- Open wall (measured 2026-12-20): field movement input does not move the party from the loaded
  spawn while menu-level taps land in the same session - MCP-only direction holds give
  pixel-identical frames and pad word `0x80062D78` reads 0x0000 during holds. See ffwd-re-findings
  Session 29 before building anything on field walking.
