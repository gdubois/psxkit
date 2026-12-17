"""psxkit command line: inspect and repack PS1 disc images, apply hack patches.

usage:
  python3 -m psxkit list    <disc.bin>
  python3 -m psxkit unpack  <disc.bin> <out_dir>
  python3 -m psxkit pack    <disc.bin> <changed_dir> <out.bin>
  python3 -m psxkit edc     <disc.bin>
  python3 -m psxkit apply   <patch> <base.bin> [<out.bin>]
  python3 -m psxkit manifest <manifest.json> <file>...
  python3 -m psxkit check   <dir> <manifest.json>
  python3 -m psxkit cave find   <image> [--min N] [--base A] [--endian E]
  python3 -m psxkit cave check <image> --start A --size N [--base A] [--endian E]
"""

import argparse
import sys

from psxkit import cave, iso, patches


def main(argv: list[str] | None = None) -> int:
    """Run one command; returns the process exit code (0 = success)."""
    p = argparse.ArgumentParser(prog="psxkit", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").add_argument("disc")
    unpack = sub.add_parser("unpack")
    unpack.add_argument("disc")
    unpack.add_argument("out_dir")
    pack = sub.add_parser("pack")
    pack.add_argument("disc")
    pack.add_argument("changed_dir")
    pack.add_argument("out")
    pack.add_argument(
        "--no-pin", action="store_true", help="allow relocating pinned files"
    )
    edc = sub.add_parser("edc")
    edc.add_argument("disc")
    apply_p = sub.add_parser("apply")
    apply_p.add_argument("patch")
    apply_p.add_argument("base")
    apply_p.add_argument("out", nargs="?")
    manifest = sub.add_parser("manifest")
    manifest.add_argument("manifest")
    manifest.add_argument("files", nargs="+")
    check = sub.add_parser("check")
    check.add_argument("directory")
    check.add_argument("manifest")
    cave_p = sub.add_parser("cave")
    cave_sub = cave_p.add_subparsers(dest="cave_cmd", required=True)
    cave_p.add_argument("--endian", choices=["big", "little"], default="big")
    cave_p.add_argument("--base", type=lambda s: int(s, 0), default=0)
    cave_find = cave_sub.add_parser("find")
    cave_find.add_argument("image")
    cave_find.add_argument("--min", type=lambda s: int(s, 0), default=32)
    cave_check = cave_sub.add_parser("check")
    cave_check.add_argument("image")
    cave_check.add_argument("--start", type=lambda s: int(s, 0), required=True)
    cave_check.add_argument("--size", type=lambda s: int(s, 0), required=True)
    args = p.parse_args(argv)

    if args.cmd == "list":
        for path, lba, size, _ in iso.listing(args.disc):
            print(f"{lba:>8} {size:>8} {path}")
    elif args.cmd == "unpack":
        print(f"{iso.unpack(args.disc, args.out_dir)} files -> {args.out_dir}")
    elif args.cmd == "pack":
        print(
            f"{iso.pack(args.disc, args.changed_dir, args.out, pin=not args.no_pin)} rewritten"
        )
    elif args.cmd == "edc":
        fixed, total = iso.edc(args.disc)
        print(f"{args.disc}: {fixed}/{total} sectors needed repair")
    elif args.cmd == "apply":
        print(patches.apply(args.patch, args.base, args.out))
    elif args.cmd == "manifest":
        for name, digest in sorted(
            patches.write_manifest(args.files, args.manifest).items()
        ):
            print(f"{digest}  {name}")
    elif args.cmd == "check":
        bad = patches.check_manifest(args.directory, args.manifest)
        for name in bad:
            print(f"MISMATCH {name}")
        return 1 if bad else 0
    elif args.cmd == "cave":
        with open(args.image, "rb") as handle:
            image = handle.read()
        if args.cave_cmd == "find":
            for addr, length in cave.find_zero_runs(image, args.min, base=args.base):
                print(f"{addr:#010x} {length}")
            return 0
        report = cave.validate(
            image, args.start, args.size, base=args.base, endian=args.endian
        )
        print(f"span {report.start:#010x}+{report.size} all_zero={report.all_zero}")
        for ref in report.references:
            ctx = " ".join(f"{word:#010x}" for word in ref.context)
            print(f"{ref.kind} {ref.addr:#010x} -> {ref.target:#010x} ctx={ctx}")
        return 0 if report.ok else 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:  # output piped into head and friends
        sys.exit(0)
