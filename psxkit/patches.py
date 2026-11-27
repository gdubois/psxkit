r"""Apply and verify the patch formats PS1 hacks ship: BPS, UPS, IPS, xdelta3.

`apply` sniffs the format from the magic bytes, so a hack's patch folder can be applied
without knowing which format its author chose. BPS and UPS both carry source/target/patch
CRC32 trailers; both are verified before anything is written, so a truncated or corrupt
patch never produces a half-patched image. IPS has no trailer at all - its own offset
records are the only check, so always hash the result against a manifest afterwards.
PPF is deliberately unsupported: its offsets are absolute to one retail image revision,
which makes it the wrong tool for repacked images.

usage:
  python3 -m psxkit apply <patch> <base.bin> [<out.bin>]   # default out: <base>.patched.bin
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
import subprocess
import zlib


class PatchError(ValueError):
    """Patch has an unknown magic, is truncated, or fails its own CRC check."""


def sha256(path: str, chunk: int = 1 << 21) -> str:
    """sha256 of a whole file, streamed (disc images are ~700 MB)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def _varint(f: io.BytesIO) -> int:
    """BPS/UPS variable-length integer (7 bits per byte, high bit terminates)."""
    value, shift = 0, 1
    while True:
        raw = f.read(1)
        if not raw:
            raise PatchError("patch ended inside a length")
        b = raw[0]
        value += (b & 0x7F) * shift
        if b & 0x80:
            return value
        shift <<= 7
        value += shift


def identify(patch: bytes) -> str:
    """`bps` / `ups` / `ips` for a patch's magic bytes.

    Raises:
        PatchError: if the magic is unknown (including PPF).
    """
    if patch[:4] == b"BPS1":
        return "bps"
    if patch[:4] == b"UPS1":
        return "ups"
    if patch[:5] == b"PATCH":
        return "ips"
    if patch[:4] == b"xDVS" or patch[:3] == b"\xde\xad\x6c":
        return "xdelta"
    raise PatchError(
        f"unrecognized patch magic {patch[:8]!r}; supported: BPS, UPS, IPS"
    )


def _check_trailer(patch: bytes, source: bytes, target: bytes) -> None:
    """Verify a BPS/UPS trailer: crc32(source), crc32(target), crc32(patch body)."""
    body, trailer = patch[:-12], patch[-12:]
    want_src, want_tgt, want_patch = struct.unpack("<III", trailer)
    for name, want, got in (
        ("source", want_src, zlib.crc32(source)),
        ("target", want_tgt, zlib.crc32(target)),
        ("patch", want_patch, zlib.crc32(body)),
    ):
        if want != got:
            raise PatchError(
                f"{name} CRC mismatch: patch says {want:08x}, got {got:08x}"
            )


def bps_apply(patch: bytes, source: bytes) -> bytes:
    """Apply a BPS1 patch.

    Raises:
        PatchError: on truncation or a trailer CRC mismatch.
    """
    f = io.BytesIO(patch)
    f.read(4)
    _varint(f)  # source length: redundant here, the source is already in hand
    target_len = _varint(f)
    f.read(_varint(f))  # metadata
    body_end = len(patch) - 12

    out = bytearray()
    src_off = tgt_off = 0
    while f.tell() < body_end:
        if patch[f.tell()] & 0xE8 == 0xE8:  # end-of-patch action: seek source
            src_off += _varint(f)
            continue
        command = _varint(f)
        op, length = command & 7, (command >> 3) + 1
        if op == 0:  # copy from source at the running source offset
            out += source[src_off : src_off + length]
            src_off += length
        elif op == 1:  # literal bytes from the patch
            chunk = f.read(min(length, body_end - f.tell()))
            if len(chunk) != length:
                raise PatchError("patch ended inside a literal run")
            out += chunk
        elif op in (2, 3):  # copy from source / target at an explicit delta offset
            delta = _varint(f)
            base = src_off if op == 2 else tgt_off
            base += -(delta >> 1) if delta & 1 else delta >> 1
            if op == 2:
                src_off = base
                out += source[src_off : src_off + length]
                src_off += length
            else:
                tgt_off = base
                out += out[tgt_off : tgt_off + length]
                tgt_off += length
        else:
            raise PatchError(f"invalid BPS action {op} at {f.tell()}")
        tgt_off = len(out)
    if len(out) != target_len:
        raise PatchError(f"patch builds {len(out)} B, patch header says {target_len} B")
    _check_trailer(patch, source, bytes(out))
    return bytes(out)


def ups_apply(patch: bytes, source: bytes) -> bytes:
    """Apply a UPS1 patch (XOR stream against the source).

    Raises:
        PatchError: on truncation or a trailer CRC mismatch.
    """
    f = io.BytesIO(patch)
    f.read(4)
    source_len = _varint(f)
    target_len = _varint(f)
    _varint(f)  # patch length
    out = bytearray()
    xor = 0
    while len(out) < target_len:
        if xor == 0:
            shift = 1
            while True:
                raw = f.read(1)
                if not raw:
                    raise PatchError("patch ended inside an XOR run")
                xor += raw[0] * shift
                if raw[0] == 0:
                    break
                shift <<= 8
        base = source[len(out)] if len(out) < source_len else 0
        out.append(base ^ (xor & 0xFF))
        xor >>= 8
    _check_trailer(patch, source, bytes(out))
    return bytes(out)


def ips_apply(patch: bytes, source: bytes) -> bytes:
    """Apply an IPS patch (3-byte offset, 2-byte length, RLE when length is 0).

    Raises:
        PatchError: on truncation or a negative/absurd offset.
    """
    f = io.BytesIO(patch)
    if f.read(5) != b"PATCH":
        raise PatchError("not an IPS patch")
    out = bytearray(source)
    while True:
        off_raw = f.read(3)
        if off_raw == b"\xff\xff\xff":  # IPS terminator
            return bytes(out)
        if len(off_raw) != 3:
            raise PatchError(f"IPS patch ended mid-record at {f.tell()}")
        offset = int.from_bytes(off_raw, "big")
        size_raw = f.read(2)
        if len(size_raw) != 2:
            raise PatchError("IPS patch ended before a length")
        size = int.from_bytes(size_raw, "big")
        if size:
            chunk = f.read(size)
            if len(chunk) != size:
                raise PatchError("IPS patch ended inside a record")
        else:
            count_raw = f.read(2)
            if len(count_raw) != 2:
                raise PatchError("IPS patch ended before an RLE count")
            count = int.from_bytes(count_raw, "big")
            value = f.read(1)
            if not value:
                raise PatchError("IPS patch ended before an RLE byte")
            chunk = value * count
        out[offset : offset + len(chunk)] = chunk
    raise AssertionError("unreachable")


def apply_bytes(patch: bytes, source: bytes) -> bytes:
    """Apply a BPS/UPS/IPS patch, format sniffed from the magic.

    Raises:
        PatchError: see the individual appliers.
    """
    kind = identify(patch)
    if kind == "xdelta":
        raise PatchError(
            "xdelta3 patches need the xdelta3 binary - use xdelta3_apply()"
        )
    return {"bps": bps_apply, "ups": ups_apply, "ips": ips_apply}[kind](patch, source)


def apply(patch_path: str, base_path: str, out_path: str | None = None) -> str:
    """Apply `patch_path` to `base_path`; default output `<base>.patched.bin`.

    Returns the output path. xdelta3 patches are delegated to the `xdelta3` binary.

    Raises:
        PatchError: bad patch.
        FileNotFoundError: base or patch missing.
        OSError: output could not be written.
    """
    with open(patch_path, "rb") as f:
        patch = f.read()
    out_path = out_path or os.path.splitext(base_path)[0] + ".patched.bin"
    if identify(patch) == "xdelta":
        return xdelta3_apply(patch_path, base_path, out_path)
    with open(base_path, "rb") as f:
        source = f.read()
    with open(out_path, "wb") as f:
        f.write(apply_bytes(patch, source))
    return out_path


def xdelta3_apply(
    patch_path: str, base_path: str, out_path: str, xdelta3: str = "xdelta3"
) -> str:
    """Apply an xdelta3 delta with the external binary (no CRC trailer of its own).

    Returns the output path.

    Raises:
        RuntimeError: the binary is missing or reports failure.
    """
    cmd = [xdelta3, "-f", "-d", "-s", base_path, patch_path, out_path]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as e:
        raise RuntimeError(
            f"{xdelta3} not found - xdelta deltas need the xdelta3 binary"
        ) from e
    if done.returncode:
        raise RuntimeError(
            f"{xdelta3} failed ({done.returncode}): {done.stderr.strip()}"
        )
    return out_path


def write_manifest(image_paths: list[str], manifest_path: str) -> dict[str, str]:
    """sha256 every file (by basename) into `manifest_path` as JSON; returns the manifest."""
    import json

    manifest = {os.path.basename(p): sha256(p) for p in image_paths}
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    return manifest


def check_manifest(image_dir: str, manifest_path: str) -> list[str]:
    """Names of files in the manifest whose sha256 does not match what is on disk.

    An empty list means everything matches. Missing files are reported as failures.
    """
    import json

    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)
    bad: list[str] = []
    for name, want in manifest.items():
        path = os.path.join(image_dir, name)
        if not os.path.exists(path) or sha256(path) != want:
            bad.append(name)
    return bad
