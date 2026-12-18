# psxkit

Small, dependency-free Python tools for patching and translating PS1 (PSX) games that ship
their data as a Mode 2 Form 1 `.bin` (2352-byte sectors, EDC/ECC):

- `psxkit.iso` - read an ISO9660 PSX disc image, unpack it to a directory, replace files and
  repack (slot extension, gap reuse, relocation past the last file, EDC/ECC repair). FF7-style
  `MINT`/`MOVIE_ID.BIN` absolute-LBA pinning is honored so pinned files are never moved.
  `iso.diff_content(a, b)` compares two unpacked trees by decompressed content, since a tool
  that rewrites every member it opens also rewrites members whose data it never edited. It
  returns `(changed, churn_only)`: the `/`-separated paths whose bytes differ, where a
  `churn_only` member decompresses identically and is safe to leave the original member alone.
- `psxkit.codecs` - the two containers PS1 game data actually uses: a raw LZSS member, and
  `u32 size + u32 scratch + gzip member` (both the XFL=00/level-6 and XFL=02/level-9 on-disc
  forms, reproduced byte-for-byte).
- `psxkit.patches` - apply and verify BPS / UPS / IPS patches and xdelta3 deltas, and check a
  whole image against a sha256 manifest.
- `python3 -m psxkit` - the same things from the command line.

Nothing here is game-specific except the FF7 pinning rule in `iso.pack`, which is opt-out with
`pin=False`.

```
python3 -m psxkit list "Final Fantasy VII (USA) (Disc 1).bin"
python3 -m psxkit unpack in.bin out_dir
python3 -m psxkit pack in.bin changed_dir out.bin
python3 -m psxkit edc in.bin                 # repair pass, in place
python3 -m psxkit apply patch.bps base.bin out.bin
python3 -m psxkit check base.bin manifest.json
```

## Verifying a patched build (QA)

Two PS1 emulator backends, each with its own reliability reference in `docs/`:

- `docs/emulator-qa.md` - PCSX-Redux (the `translate-retro-game` skill's
  `emu.py`): booting a build headless, injecting input, screenshots, RAM
  read/dump, savestates, breakpoints, the failure taxonomy, and the traps
  (the LuaJIT 32-bit-signed word-read overflow included) that have produced
  wrong conclusions.
- `docs/duckstation-qa.md` - DuckStation-Qt, the ship target: GDB-remote RAM
  access, state-resume episode driving, input injection, and the measured
  walls (per-session pad flakiness, dead watchpoints under dynarec).

## Install

Python 3.10+, no third-party dependencies (7z/zip inputs and `xdelta3` deltas are read through
the system `7z`/`unzip`/`xdelta3` binaries).

```
git clone https://github.com/gdubois/psxkit
python3 -m pip install -e psxkit
```

## Tests

`python3 -m pytest` - the patch codecs and the ISO layer are tested against synthetic images
and hand-built patch bytes, no game data required.

## Used by

- `gdubois/ffvii` - the R07/R06g English patch chain for Final Fantasy VII.
- `gdubois/ffvii-shinra` - Shinra Archaeology Cut + CTB Wait Plus + Chicago font stack.

Disc images and game data are never committed anywhere in this project; input images must be
supplied by the user.

MIT
