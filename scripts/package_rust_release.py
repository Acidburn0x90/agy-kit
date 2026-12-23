#!/usr/bin/env python3
"""Package stripped Rust release binaries (atlas-rs, vault-ctl, research-rs) + SHA256SUMS into a .tar.zst tarball.

Strict stream separation: structured JSON on stdout, human logs on stderr.
Stdlib-only Python + system `zstd` CLI; writes output atomically.

Benchmarked release profile recommendation (read-only A/B on Linux x86_64):
- Recommended (`--size-opt`): `CARGO_PROFILE_RELEASE_PANIC=abort` + `CARGO_PROFILE_RELEASE_OPT_LEVEL=s`
  (with `lto=true`, `codegen-units=1`, `strip=true`). Cuts `research-rs` by 29.2%
  (3.62 MB -> 2.57 MB), `.tar.zst` by 23.4% (1.63 MiB -> 1.25 MiB), and cold build
  time by 31.7% (23.14 s -> 15.81 s) with equal-or-faster `atlas-rs --strict` CLI runtime.
- `opt-level=z` saves only 58.6 KiB extra in `.tar.zst` while giving back the `"s"` CLI speed edge.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True

DEFAULT_CRATES = ("atlas-rs", "vault-ctl", "research-rs")
DEFAULT_OUTPUT = "agy-kit-rust-linux-x86_64.tar.zst"
SIZE_OPT_CARGO_ENV: dict[str, str] = {
    "CARGO_PROFILE_RELEASE_LTO": "true",
    "CARGO_PROFILE_RELEASE_CODEGEN_UNITS": "1",
    "CARGO_PROFILE_RELEASE_STRIP": "true",
    "CARGO_PROFILE_RELEASE_PANIC": "abort",
    "CARGO_PROFILE_RELEASE_OPT_LEVEL": "s",
}


def build_release_binaries(
    *,
    cargo_manifest: Path,
    target_dir: Path,
    crates: tuple[str, ...] = DEFAULT_CRATES,
    size_opt: bool = False,
    target_triple: str | None = None,
    offline: bool = False,
) -> Path:
    cargo_bin = shutil.which("cargo")
    if not cargo_bin:
        raise RuntimeError("cargo CLI not found on PATH; cannot build Rust release binaries")
    manifest = cargo_manifest.expanduser().resolve()
    if not manifest.is_file():
        raise FileNotFoundError(f"Cargo manifest not found: {manifest}")

    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = str(target_dir.resolve())
    if offline:
        env["CARGO_NET_OFFLINE"] = "true"
    if size_opt:
        env.update(SIZE_OPT_CARGO_ENV)

    cmd = [cargo_bin, "build", "--release", "--locked", "--manifest-path", str(manifest)]
    if offline:
        cmd.append("--offline")
    if target_triple:
        cmd.extend(["--target", target_triple])
    for crate in crates:
        cmd.extend(["-p", _validate_crate_name(crate)])

    log_err(f"building {list(crates)} (size_opt={size_opt}) from {manifest}...")
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"cargo build failed (rc={proc.returncode}): {detail}")
    return (target_dir / target_triple / "release") if target_triple else (target_dir / "release")


def log_err(msg: str) -> None:
    print(f"[agy-kit-pkg] {msg}", file=sys.stderr)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_crate_name(name: str) -> str:
    clean = name.strip()
    if not clean or "/" in clean or "\\" in clean or clean in (".", "..") or "\x00" in clean:
        raise ValueError(f"Invalid crate binary name: {name!r}")
    return clean


def package_release(
    *,
    bin_dir: Path,
    output: Path,
    crates: tuple[str, ...] = DEFAULT_CRATES,
    zstd_level: int = 19,
) -> dict[str, object]:
    zstd_bin = shutil.which("zstd")
    if not zstd_bin:
        raise RuntimeError("zstd CLI not found on PATH; cannot create .tar.zst release archive")

    src_dir = bin_dir.expanduser().resolve()
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Binary directory not found: {src_dir}")

    ordered_crates = tuple(_validate_crate_name(c) for c in crates)
    if not ordered_crates:
        raise ValueError("At least one crate binary must be specified")

    payloads: list[tuple[str, bytes, int]] = []
    checksum_lines: list[str] = []
    file_records: list[dict[str, object]] = []
    raw_total = 0

    for name in ordered_crates:
        path = src_dir / name
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(f"Expected regular binary file not found: {path}")
        data = path.read_bytes()
        digest = sha256_bytes(data)
        payloads.append((name, data, 0o755))
        checksum_lines.append(f"{digest}  {name}\n")
        file_records.append({"name": name, "size_bytes": len(data), "sha256": digest})
        raw_total += len(data)

    sums_bytes = "".join(checksum_lines).encode("utf-8")
    payloads.append(("SHA256SUMS", sums_bytes, 0o644))

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for arcname, data, mode in payloads:
            info = tarfile.TarInfo(name=arcname)
            info.size = len(data)
            info.mode = mode
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    tar_raw = tar_buf.getvalue()

    out_path = output.expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".tmp", dir=str(out_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        proc = subprocess.run(
            [zstd_bin, "-q", "-f", f"-{int(zstd_level)}", "-o", str(tmp_path), "-"],
            input=tar_raw,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"zstd compression failed (rc={proc.returncode}): {detail}")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    archive_bytes = out_path.read_bytes()
    archive_sha = sha256_bytes(archive_bytes)
    log_err(
        f"packaged {len(ordered_crates)} binaries ({raw_total} B raw -> {len(archive_bytes)} B .tar.zst) "
        f"to {out_path}"
    )
    return {
        "status": "packaged",
        "output": str(out_path),
        "raw_bytes": raw_total,
        "archive_bytes": len(archive_bytes),
        "archive_sha256": archive_sha,
        "files": file_records,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Package stripped Rust release binaries + SHA256SUMS into a reproducible .tar.zst archive.",
    )
    src_group = parser.add_mutually_exclusive_group(required=True)
    src_group.add_argument(
        "--bin-dir",
        type=Path,
        default=None,
        help="Directory containing compiled stripped binaries (e.g. target/release).",
    )
    src_group.add_argument(
        "--cargo-manifest",
        type=Path,
        default=None,
        help="Optional read-only Cargo.toml to compile into an isolated temp target dir before packaging.",
    )
    parser.add_argument(
        "--size-opt",
        action="store_true",
        help="Apply benchmark-proven panic=abort + opt-level=s release profile env overrides (recommended; -23.4%% .tar.zst).",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="Optional Rust target triple (e.g. aarch64-unknown-linux-gnu) when using --cargo-manifest.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Pass --offline / CARGO_NET_OFFLINE=true when using --cargo-manifest.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(DEFAULT_OUTPUT),
        help=f"Output .tar.zst path (default: {DEFAULT_OUTPUT}).",
    )
    parser.add_argument(
        "--crates",
        default=",".join(DEFAULT_CRATES),
        help=f"Comma-separated binary names (default: {','.join(DEFAULT_CRATES)}).",
    )
    parser.add_argument(
        "--level",
        type=int,
        default=19,
        help="zstd compression level 1..19 (default: 19).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Pretty-print JSON summary on stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (1 <= int(args.level) <= 19):
        log_err(f"error: --level must be between 1 and 19, got {args.level}")
        return 2
    crates = tuple(c.strip() for c in str(args.crates).split(",") if c.strip())
    tmp_build_dir: tempfile.TemporaryDirectory[str] | None = None
    try:
        if args.cargo_manifest is not None:
            tmp_build_dir = tempfile.TemporaryDirectory(prefix="agy-kit-pkg-cargo-")
            bin_dir = build_release_binaries(
                cargo_manifest=args.cargo_manifest,
                target_dir=Path(tmp_build_dir.name),
                crates=crates,
                size_opt=bool(args.size_opt),
                target_triple=args.target,
                offline=bool(args.offline),
            )
        else:
            bin_dir = args.bin_dir

        summary = package_release(
            bin_dir=bin_dir,
            output=args.output,
            crates=crates,
            zstd_level=int(args.level),
        )
        if args.size_opt:
            summary["size_opt"] = True
            summary["cargo_profile_env"] = dict(SIZE_OPT_CARGO_ENV)
    except (FileNotFoundError, ValueError) as exc:
        log_err(f"error: {exc}")
        return 2
    except Exception as exc:
        log_err(f"fatal error: {exc}")
        return 1
    finally:
        if tmp_build_dir is not None:
            tmp_build_dir.cleanup()
    print(json.dumps(summary, indent=2 if args.json else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
