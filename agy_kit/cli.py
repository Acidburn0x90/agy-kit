"""CLI parser and entrypoint for agy-kit (stdout structured output, stderr human logs)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True

from agy_kit.config import VALID_PLANS, VALID_PROFILES, VALID_TARGETS, load_config
from agy_kit.installer import log_err, run_doctor, run_install, run_set_plan, run_uninstall


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bootstrap.sh",
        description="Portable, secret-free bare-Linux bootstrapper for Antigravity & OpenCode.",
    )
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parent.parent),
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Optional path to custom agy-kit.toml configuration file.",
    )
    parser.add_argument(
        "--profile",
        choices=VALID_PROFILES,
        default=None,
        help="Opt-in module profile to install (minimal | core | research | full).",
    )
    parser.add_argument(
        "--plan",
        choices=VALID_PLANS,
        default=None,
        help="Google Antigravity / local plan dial (12 verified dials, default: ai-ultra).",
    )
    parser.add_argument(
        "--set-plan",
        choices=VALID_PLANS,
        default=None,
        help="Fast-path plan dial hot-switch (updates plan.json, rendered directives, manifest hashes, and invalidates burn_cache.json).",
    )
    parser.add_argument(
        "--target",
        choices=VALID_TARGETS,
        default=None,
        help="Agent runtime target adapter (agy | opencode | both; default: agy).",
    )
    parser.add_argument(
        "--copy",
        action="store_true",
        help="Copy files instead of creating symlinks.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned file, symlink, and package operations with zero disk mutations.",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Run read-only verification checks against the installed environment.",
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Cleanly remove manifest-tracked artifacts, restore backups, and prune empty dirs.",
    )
    pkg_group = parser.add_mutually_exclusive_group()
    pkg_group.add_argument(
        "--install-packages",
        action="store_true",
        help="Invoke distro package manager (pacman/yay, apt, dnf) for profile dependencies.",
    )
    pkg_group.add_argument(
        "--skip-packages",
        action="store_true",
        help="Skip distro package manager execution.",
    )
    rust_group = parser.add_mutually_exclusive_group()
    rust_group.add_argument(
        "--rust-src",
        type=Path,
        default=None,
        help="Optional read-only path to Rust workspace containing atlas-rs, vault-ctl, research-rs.",
    )
    rust_group.add_argument(
        "--rust-tarball",
        type=Path,
        default=None,
        help="Optional prebuilt .tar.zst tarball containing stripped Rust binaries + SHA256SUMS.",
    )
    parser.add_argument(
        "--verify-sig",
        type=Path,
        default=None,
        help="Optional detached signature (.minisig, .sig, .bundle) verified fail-closed via minisign/cosign before extracting --rust-tarball.",
    )
    parser.add_argument(
        "--pubkey",
        default=None,
        help="Public key file path (or inline minisign public key) required with --verify-sig.",
    )
    parser.add_argument(
        "--keep-cargo-cache",
        action="store_true",
        help="Persist isolated Cargo target cache under $XDG_CACHE_HOME/agy-kit/cargo-target across reruns.",
    )
    parser.add_argument(
        "--enable-timers",
        action="store_true",
        help="Reload and enable systemd --user timers after installing full profile.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit indented JSON payload on stdout (default emits compact JSON).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    modes = sum(bool(x) for x in (args.doctor, args.uninstall, args.set_plan))
    if modes > 1:
        log_err("error: --doctor, --uninstall, and --set-plan are mutually exclusive")
        return 2
    if args.doctor and args.dry_run:
        log_err("error: --doctor cannot be combined with --dry-run")
        return 2
    if args.set_plan and (args.plan or args.rust_src or args.rust_tarball):
        log_err("error: --set-plan cannot be combined with --plan, --rust-src, or --rust-tarball")
        return 2
    if args.pubkey and not args.verify_sig:
        log_err("error: --pubkey requires --verify-sig")
        return 2
    if args.verify_sig and not args.rust_tarball:
        log_err("error: --verify-sig requires --rust-tarball")
        return 2
    if args.verify_sig and not args.pubkey:
        log_err("error: --verify-sig requires --pubkey (fail-closed)")
        return 2

    install_pkgs_override: bool | None = None
    if args.install_packages:
        install_pkgs_override = True
    elif args.skip_packages:
        install_pkgs_override = False

    try:
        cfg = load_config(
            Path(args.repo_root),
            config_path=args.config,
            profile_override=args.profile,
            plan_override=args.plan,
            target_override=args.target,
            link_strategy_override="copy" if args.copy else None,
            install_packages_override=install_pkgs_override,
        )
    except (FileNotFoundError, ValueError, KeyError) as exc:
        log_err(f"configuration error: {exc}")
        return 2

    try:
        if args.doctor:
            rc, payload = run_doctor(cfg)
            if payload.get("errors"):
                for err in payload["errors"]:
                    log_err(f"doctor FAIL: {err}")
            else:
                log_err(
                    f"doctor PASS: profile={payload.get('profile')} "
                    f"entries={payload.get('checked_entries')} checks={len(payload.get('checks', []))}"
                )
            print(json.dumps(payload, indent=2 if args.json else None))
            return rc

        if args.uninstall:
            payload = run_uninstall(cfg, dry_run=args.dry_run)
            print(json.dumps(payload, indent=2 if args.json else None))
            return 0

        if args.set_plan:
            payload = run_set_plan(cfg, args.set_plan, dry_run=args.dry_run)
            print(json.dumps(payload, indent=2 if args.json else None))
            return 0

        payload = run_install(
            cfg,
            dry_run=args.dry_run,
            rust_src=args.rust_src,
            rust_tarball=args.rust_tarball,
            verify_sig=args.verify_sig,
            pubkey=args.pubkey,
            keep_cargo_cache=args.keep_cargo_cache,
            enable_timers=args.enable_timers,
        )
        print(json.dumps(payload, indent=2 if args.json else None))
        return 0
    except Exception as exc:
        log_err(f"fatal error: {exc}")
        return 1
