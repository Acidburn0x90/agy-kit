"""Idempotent bare-Linux installer, state manifest, backup/restore uninstall, and --doctor."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import Any

sys.dont_write_bytecode = True

from agy_kit import __version__
from agy_kit.config import DEFAULT_PLAN, DEFAULT_TARGET, VALID_PLANS, ResolvedConfig
from agy_kit.packages import resolve_and_apply_packages
from agy_kit.plan_fast import fast_set_plan

_PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")

CORE_SKILLS: tuple[str, ...] = (
    "hq",
    "audit",
    "build",
    "test",
    "review",
    "ship",
    "spec",
    "remember",
    "tasks",
    "playbook",
    "proof-ladder",
    "tripartite-council",
    "frontend-ux",
    "socratic-tutor",
    "security-and-hardening",
)

MINIMAL_HOOK_SCRIPTS: tuple[tuple[str, int, str | None], ...] = (
    ("agy_core.py", 0o644, None),
    ("token_guard.py", 0o755, None),
    ("cmd_token_guard.py", 0o755, None),
    ("stream_cap.py", 0o755, "stream-cap"),
)

FULL_HOOK_SCRIPTS: tuple[tuple[str, int, str | None], ...] = (
    ("coord_guard.py", 0o755, "agy-coord"),
    ("time_awareness.py", 0o755, None),
    ("route_model.py", 0o755, "agy-route-model"),
    ("agy_smart.py", 0o755, "agy-smart"),
    ("tdd_gate.py", 0o755, None),
    ("prove_it.py", 0o755, "prove-it"),
    ("polkit_guard.py", 0o755, None),
    ("sandbox_agent.py", 0o755, "sandbox-agent"),
    ("directives_check.py", 0o755, "agy-drift-check"),
    ("task_state_sync.py", 0o755, "agy-tasks"),
    ("update_memory.py", 0o755, "agy-memory"),
    ("memory_stop_sync.py", 0o755, None),
    ("vault_guard.py", 0o755, None),
    ("session_start.sh", 0o755, None),
)

ATLAS_STARTER_FILES: tuple[str, ...] = (
    "00-ATLAS.md",
    "00-inbox/mission-control.md",
    "10-identity-and-agents/_index.md",
    "10-identity-and-agents/harness-architecture.md",
    "20-research-and-literature/_index.md",
    "30-projects/_index.md",
    "30-projects/sample-project/01-literature-review.md",
    "40-academics/_index.md",
    "40-academics/sample-course/drafts/.gitkeep",
    "40-academics/sample-course/published/.gitkeep",
    "50-systems-and-infra/_index.md",
    "90-raw-archive/.gitkeep",
)

SYSTEMD_UNITS: tuple[str, ...] = (
    "agy-drift-check",
    "agy-audit-baseline",
    "agy-dream",
    "atlas-drive-sync",
    "agy-harness-scout",
)


@dataclass(frozen=True)
class PlanAction:
    dest: Path
    action: str  # "render" | "copy" | "symlink" | "bin_shim"
    source: Path  # template/source file (or target path for symlink / bin_shim)
    mode: int = 0o644
    mutable: bool = False  # True for starter vault files that users may edit in place


def log_err(msg: str) -> None:
    print(f"[agy-kit] {msg}", file=sys.stderr)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def atomic_write_bytes(dest: Path, data: bytes, mode: int = 0o644) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_symlink(target: Path, link_path: Path) -> None:
    tmp_link: Path | None = None
    try:
        for _ in range(16):
            candidate = link_path.parent / f".{link_path.name}.{secrets.token_hex(6)}.tmplnk"
            try:
                os.symlink(str(target), str(candidate))
                tmp_link = candidate
                break
            except FileExistsError:
                continue
        if tmp_link is None:
            raise RuntimeError(f"Failed to allocate unique temporary symlink for {link_path}")
        os.replace(str(tmp_link), str(link_path))
        tmp_link = None
    finally:
        if tmp_link is not None:
            try:
                tmp_link.unlink(missing_ok=True)
            except OSError:
                pass


def render_template_bytes(src: Path, tvars: dict[str, str]) -> bytes:
    raw = src.read_text(encoding="utf-8")

    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in tvars:
            raise KeyError(f"Unresolved template variable {{{{{key}}}}} in {src}")
        return tvars[key]

    rendered = _PLACEHOLDER_RE.sub(_sub, raw)
    leftover = _PLACEHOLDER_RE.search(rendered)
    if leftover:
        raise ValueError(f"Unexpanded placeholder {leftover.group(0)} in {src}")
    return rendered.encode("utf-8")


def _bin_link_or_shim(
    items: list[PlanAction],
    *,
    cfg: ResolvedConfig,
    target_installed_script: Path,
    dest_bin: Path,
) -> None:
    if cfg.link_strategy == "symlink":
        items.append(
            PlanAction(dest=dest_bin, action="symlink", source=target_installed_script, mode=0o755)
        )
    else:
        items.append(
            PlanAction(dest=dest_bin, action="bin_shim", source=target_installed_script, mode=0o755)
        )


def render_bin_shim_bytes(target_script: Path) -> bytes:
    quoted = str(target_script).replace("'", "'\"'\"'")
    shim = (
        "#!/usr/bin/env sh\n"
        "set -eu\n"
        "export PYTHONDONTWRITEBYTECODE=1\n"
        f"exec '{quoted}' \"$@\"\n"
    )
    return shim.encode("utf-8")


def _link_or_copy(
    items: list[PlanAction],
    *,
    cfg: ResolvedConfig,
    target_installed_path: Path,
    source_repo_path: Path | None,
    dest_path: Path,
    mode: int = 0o644,
    is_rendered_target: bool = False,
) -> None:
    if cfg.link_strategy == "symlink":
        items.append(
            PlanAction(dest=dest_path, action="symlink", source=target_installed_path, mode=mode)
        )
    else:
        if is_rendered_target and source_repo_path is not None:
            items.append(
                PlanAction(dest=dest_path, action="render", source=source_repo_path, mode=mode)
            )
        else:
            src = source_repo_path if source_repo_path is not None else target_installed_path
            items.append(PlanAction(dest=dest_path, action="copy", source=src, mode=mode))


def build_install_plan(cfg: ResolvedConfig) -> list[PlanAction]:
    root = cfg.repo_root
    mods = set(cfg.modules)
    plan: list[PlanAction] = []

    if "directives" in mods:
        plan_tmpl = root / "modules" / "directives" / "plan.json.tmpl"
        plan.append(PlanAction(dest=cfg.plan_path, action="render", source=plan_tmpl, mode=0o600))

        if cfg.target in ("agy", "both"):
            gemini_tmpl = root / "modules" / "directives" / "GEMINI.md.tmpl"
            primary_gemini = cfg.agy_config_dir / "GEMINI.md"
            plan.append(PlanAction(dest=primary_gemini, action="render", source=gemini_tmpl, mode=0o644))
            _link_or_copy(
                plan,
                cfg=cfg,
                target_installed_path=primary_gemini,
                source_repo_path=gemini_tmpl,
                dest_path=cfg.gemini_config_dir / "GEMINI.md",
                mode=0o644,
                is_rendered_target=True,
            )
            if cfg.target == "agy" and cfg.link_opencode_agents:
                _link_or_copy(
                    plan,
                    cfg=cfg,
                    target_installed_path=primary_gemini,
                    source_repo_path=gemini_tmpl,
                    dest_path=cfg.opencode_config_dir / "AGENTS.md",
                    mode=0o644,
                    is_rendered_target=True,
                )

            hooks_tmpl_name = "hooks-full.json.tmpl" if "full_hooks" in mods else "hooks-minimal.json.tmpl"
            hooks_tmpl = root / "modules" / "directives" / hooks_tmpl_name
            primary_hooks = cfg.agy_config_dir / "hooks.json"
            plan.append(PlanAction(dest=primary_hooks, action="render", source=hooks_tmpl, mode=0o644))
            _link_or_copy(
                plan,
                cfg=cfg,
                target_installed_path=primary_hooks,
                source_repo_path=hooks_tmpl,
                dest_path=cfg.gemini_config_dir / "hooks.json",
                mode=0o644,
                is_rendered_target=True,
            )

        if cfg.target in ("opencode", "both"):
            oc_agents_tmpl = root / "modules" / "directives" / "AGENTS.opencode.md.tmpl"
            plan.append(
                PlanAction(
                    dest=cfg.opencode_config_dir / "AGENTS.md",
                    action="render",
                    source=oc_agents_tmpl,
                    mode=0o644,
                )
            )
            oc_router_tmpl = root / "modules" / "directives" / "opencode-router.json.tmpl"
            plan.append(
                PlanAction(
                    dest=cfg.opencode_config_dir / "agy-router.json",
                    action="render",
                    source=oc_router_tmpl,
                    mode=0o644,
                )
            )

    hook_specs: list[tuple[str, int, str | None]] = []
    if "minimal_hooks" in mods:
        hook_specs.extend(MINIMAL_HOOK_SCRIPTS)
    if "full_hooks" in mods:
        hook_specs.extend(FULL_HOOK_SCRIPTS)

    for script_name, mode, bin_alias in hook_specs:
        src = root / "modules" / "hooks" / script_name
        installed_script = cfg.agy_config_dir / "scripts" / script_name
        plan.append(PlanAction(dest=installed_script, action="copy", source=src, mode=mode))
        if cfg.target in ("agy", "both"):
            _link_or_copy(
                plan,
                cfg=cfg,
                target_installed_path=installed_script,
                source_repo_path=src,
                dest_path=cfg.gemini_config_dir / "scripts" / script_name,
                mode=mode,
            )
        if bin_alias:
            _bin_link_or_shim(
                plan,
                cfg=cfg,
                target_installed_script=installed_script,
                dest_bin=cfg.xdg.bin_home / bin_alias,
            )

    if "ref_standards" in mods:
        for ref_name in ("proof-ladder-systems-standard.md", "frontend-ux-standards.md"):
            src = root / "docs" / "ref" / ref_name
            plan.append(
                PlanAction(
                    dest=cfg.kit_data_dir / "ref" / ref_name,
                    action="copy",
                    source=src,
                    mode=0o644,
                )
            )

    if "skills" in mods:
        for skill_name in CORE_SKILLS:
            src = root / "modules" / "skills" / skill_name / "SKILL.md"
            primary_skill = cfg.agy_config_dir / "skills" / skill_name / "SKILL.md"
            plan.append(PlanAction(dest=primary_skill, action="render", source=src, mode=0o644))
            if cfg.target in ("agy", "both"):
                _link_or_copy(
                    plan,
                    cfg=cfg,
                    target_installed_path=primary_skill,
                    source_repo_path=src,
                    dest_path=cfg.gemini_config_dir / "skills" / skill_name / "SKILL.md",
                    mode=0o644,
                    is_rendered_target=True,
                )

    if "atlas_starter" in mods:
        for rel in ATLAS_STARTER_FILES:
            src = root / "modules" / "atlas-starter" / rel
            plan.append(
                PlanAction(
                    dest=cfg.atlas_dir / rel,
                    action="render" if rel.endswith(".md") else "copy",
                    source=src,
                    mode=0o644,
                    mutable=True,
                )
            )
        lint_src = root / "modules" / "atlas-starter" / "atlas_lint_fallback.py"
        lint_dest = cfg.agy_config_dir / "scripts" / "atlas_lint.py"
        plan.append(PlanAction(dest=lint_dest, action="copy", source=lint_src, mode=0o755))
        _bin_link_or_shim(
            plan,
            cfg=cfg,
            target_installed_script=lint_dest,
            dest_bin=cfg.xdg.bin_home / "atlas-lint",
        )

    if "decision_engine" in mods:
        de_src = root / "modules" / "integrations" / "decision_engine.py"
        de_dest = cfg.agy_config_dir / "scripts" / "decision_engine.py"
        plan.append(PlanAction(dest=de_dest, action="copy", source=de_src, mode=0o755))
        _bin_link_or_shim(
            plan,
            cfg=cfg,
            target_installed_script=de_dest,
            dest_bin=cfg.xdg.bin_home / "agy-decide",
        )
        de_cfg_tmpl = root / "modules" / "integrations" / "decision-engine.toml.tmpl"
        plan.append(
            PlanAction(
                dest=cfg.kit_config_dir / "decision-engine.toml",
                action="render",
                source=de_cfg_tmpl,
                mode=0o600,
            )
        )

    if "systemd_units" in mods:
        for script_name, bin_alias in (
            ("audit_baseline.py", "agy-audit-baseline"),
            ("memory_dream.py", "agy-dream"),
            ("atlas_drive_sync.py", "atlas-drive-sync"),
            ("harness_scout.py", "agy-harness-scout"),
        ):
            src = root / "modules" / "integrations" / script_name
            dest = cfg.agy_config_dir / "scripts" / script_name
            plan.append(PlanAction(dest=dest, action="copy", source=src, mode=0o755))
            _bin_link_or_shim(
                plan,
                cfg=cfg,
                target_installed_script=dest,
                dest_bin=cfg.xdg.bin_home / bin_alias,
            )
        for unit in SYSTEMD_UNITS:
            svc_tmpl = root / "modules" / "integrations" / "systemd" / f"{unit}.service.tmpl"
            tmr_src = root / "modules" / "integrations" / "systemd" / f"{unit}.timer"
            plan.append(
                PlanAction(
                    dest=cfg.systemd_user_dir / f"{unit}.service",
                    action="render",
                    source=svc_tmpl,
                    mode=0o644,
                )
            )
            plan.append(
                PlanAction(
                    dest=cfg.systemd_user_dir / f"{unit}.timer",
                    action="copy",
                    source=tmr_src,
                    mode=0o644,
                )
            )

    if "ntfy_hook" in mods:
        ntfy_src = root / "modules" / "integrations" / "ntfy_notify.py"
        ntfy_dest = cfg.agy_config_dir / "scripts" / "ntfy_notify.py"
        plan.append(PlanAction(dest=ntfy_dest, action="copy", source=ntfy_src, mode=0o755))
        _bin_link_or_shim(
            plan,
            cfg=cfg,
            target_installed_script=ntfy_dest,
            dest_bin=cfg.xdg.bin_home / "agy-notify",
        )
        ntfy_cfg_tmpl = root / "modules" / "integrations" / "ntfy.toml.tmpl"
        plan.append(
            PlanAction(
                dest=cfg.kit_config_dir / "ntfy.toml",
                action="render",
                source=ntfy_cfg_tmpl,
                mode=0o600,
            )
        )

    return plan


def _ensure_dir_tracked(
    target_dir: Path,
    created_dirs: list[str],
    created_set: set[str],
    *,
    stop_at: Path,
    mode: int | None = None,
) -> None:
    ancestors: list[Path] = []
    curr = target_dir
    while True:
        if curr == stop_at or curr == curr.parent:
            break
        if not curr.exists() and not curr.is_symlink():
            ancestors.append(curr)
        curr = curr.parent
    ancestors.reverse()
    for anc in ancestors:
        anc.mkdir(parents=True, exist_ok=True)
        anc_str = str(anc)
        if anc_str not in created_set:
            created_dirs.append(anc_str)
            created_set.add(anc_str)
    if mode is not None and target_dir.is_dir():
        os.chmod(target_dir, mode)


def _load_existing_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {"entries": {}, "created_dirs": []}
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {"entries": {}, "created_dirs": []}
    return data


def _backup_unmanaged_target(
    dest: Path,
    backup_dir: Path,
    created_dirs: list[str],
    created_set: set[str],
    stop_at: Path,
) -> dict[str, Any]:
    _ensure_dir_tracked(backup_dir, created_dirs, created_set, stop_at=stop_at, mode=0o700)
    key = hashlib.sha256(str(dest).encode("utf-8")).hexdigest()[:20]
    bpath = backup_dir / f"{key}_{dest.name}"
    st = os.lstat(dest)
    if stat.S_ISLNK(st.st_mode):
        orig_link = os.readlink(dest)
        atomic_write_bytes(bpath, orig_link.encode("utf-8"), mode=0o600)
        return {"path": str(bpath), "kind": "symlink"}
    if stat.S_ISREG(st.st_mode):
        data = dest.read_bytes()
        orig_mode = stat.S_IMODE(st.st_mode)
        atomic_write_bytes(bpath, data, mode=0o600)
        return {"path": str(bpath), "kind": "file", "mode": orig_mode}
    raise RuntimeError(f"Refusing to overwrite non-file/non-symlink unmanaged path: {dest}")


def _restore_backup_meta(dest: Path, backup_meta: dict[str, Any]) -> None:
    bpath = Path(str(backup_meta.get("path", "")))
    if not bpath.is_file():
        return
    bkind = str(backup_meta.get("kind", "file"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if bkind == "symlink":
        link_target = bpath.read_text(encoding="utf-8")
        atomic_symlink(Path(link_target), dest)
    else:
        mode = int(backup_meta.get("mode", 0o644))
        atomic_write_bytes(dest, bpath.read_bytes(), mode=mode)
    bpath.unlink(missing_ok=True)


_SHA256SUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?([^\s/\\\x00]+)$")
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _resolve_rust_tools(
    cfg: ResolvedConfig,
    rust_src: Path | None,
    rust_tarball: Path | None,
) -> tuple[str | None, Path | None, list[str]]:
    rust_cfg = cfg.integrations.get("rust_tools", {})
    cfg_src = str(rust_cfg.get("source_dir", "")).strip()
    cfg_tb = str(rust_cfg.get("tarball_path", "")).strip()

    eff_src = rust_src or (Path(cfg_src) if cfg_src else None)
    eff_tb = rust_tarball or (Path(cfg_tb) if cfg_tb else None)
    if eff_src and eff_tb:
        raise ValueError("--rust-src and --rust-tarball are mutually exclusive")

    crates_cfg = rust_cfg.get("crates", ["atlas-rs", "vault-ctl", "research-rs"])
    crates = [str(c).strip() for c in crates_cfg if str(c).strip()]

    if eff_tb:
        if "atlas_starter" not in cfg.modules and rust_tarball is None:
            return None, None, []
        return "tarball", eff_tb, crates
    if eff_src:
        if "atlas_starter" not in cfg.modules and rust_src is None:
            return None, None, []
        return "src", eff_src, crates
    return None, None, []


def _verify_tarball_signature(tarball_path: Path, sig_path: Path, pubkey: str) -> str:
    """Verify a detached tarball signature via minisign or cosign (strictly fail-closed)."""
    tb_path = tarball_path.expanduser().resolve()
    if not tb_path.is_file():
        raise FileNotFoundError(f"--rust-tarball not found: {tb_path}")
    sp = sig_path.expanduser().resolve()
    if not sp.is_file():
        raise FileNotFoundError(f"--verify-sig signature file not found: {sp}")
    pk = pubkey.strip()
    if not pk:
        raise ValueError("--pubkey must be non-empty when --verify-sig is requested")

    pk_candidate = Path(pk).expanduser()
    pk_is_file = pk_candidate.is_file()
    pk_resolved = pk_candidate.resolve() if pk_is_file else None
    pk_is_pem = False
    if pk_is_file and pk_resolved is not None:
        pk_is_pem = b"-----BEGIN" in pk_resolved.read_bytes()[:64]

    suffix = sp.suffix.lower()
    if suffix == ".minisig" or (not pk_is_file and pk.startswith("RW")):
        tool = "minisign"
    elif suffix == ".bundle" or pk_is_pem:
        tool = "cosign"
    else:
        if shutil.which("cosign"):
            tool = "cosign"
        elif shutil.which("minisign"):
            tool = "minisign"
        else:
            raise RuntimeError(
                "Signature verification requested (--verify-sig) but neither 'cosign' nor "
                "'minisign' CLI is installed on PATH (fail-closed)"
            )

    tool_bin = shutil.which(tool)
    if not tool_bin:
        raise RuntimeError(
            f"Signature verification requested (--verify-sig) but '{tool}' CLI is not "
            "installed on PATH (fail-closed)"
        )

    if tool == "minisign":
        if pk_is_file and pk_resolved is not None:
            cmd = [tool_bin, "-Vm", str(tb_path), "-x", str(sp), "-p", str(pk_resolved)]
        else:
            cmd = [tool_bin, "-Vm", str(tb_path), "-x", str(sp), "-P", pk]
    else:
        if not pk_is_file or pk_resolved is None:
            raise FileNotFoundError(f"Public key file not found for cosign verification: {pk}")
        if suffix == ".bundle":
            cmd = [tool_bin, "verify-blob", "--key", str(pk_resolved), "--bundle", str(sp), str(tb_path)]
        else:
            cmd = [tool_bin, "verify-blob", "--key", str(pk_resolved), "--signature", str(sp), str(tb_path)]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise ValueError(
            f"{tool} signature verification failed for {tb_path} (rc={proc.returncode}): {detail}"
        )
    log_err(f"verified tarball signature via {tool}: {sp.name}")
    return tool


def _extract_and_verify_rust_tarball(
    tarball_path: Path,
    crates: list[str],
    *,
    verify_sig: Path | None = None,
    pubkey: str | None = None,
) -> dict[str, bytes]:
    tb_path = tarball_path.expanduser().resolve()
    if not tb_path.is_file():
        raise FileNotFoundError(f"--rust-tarball not found: {tb_path}")

    if verify_sig is not None:
        if not pubkey:
            raise ValueError("--verify-sig requires --pubkey (fail-closed)")
        _verify_tarball_signature(tb_path, verify_sig, pubkey)

    raw_bytes = tb_path.read_bytes()
    if raw_bytes.startswith(_ZSTD_MAGIC) or tb_path.name.endswith(".zst"):
        zstd_bin = shutil.which("zstd")
        if not zstd_bin:
            raise RuntimeError("zstd CLI not found on PATH; cannot decompress .tar.zst archive")
        proc = subprocess.run(
            [zstd_bin, "-d", "-q", "-c", str(tb_path)],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            raise ValueError(f"Failed to decompress zstd tarball {tb_path}: {detail}")
        tar_stream = io.BytesIO(proc.stdout)
        tar_mode = "r:"
    else:
        tar_stream = io.BytesIO(raw_bytes)
        tar_mode = "r:*"

    extracted: dict[str, bytes] = {}
    with tarfile.open(fileobj=tar_stream, mode=tar_mode) as tf:
        for member in tf.getmembers():
            raw_name = member.name
            if "\x00" in raw_name or "\\" in raw_name or raw_name.startswith("/"):
                raise ValueError(f"Unsafe archive member path rejected: {raw_name!r}")
            if member.issym() or member.islnk():
                raise ValueError(f"Symlink/hardlink member rejected in tarball: {raw_name!r}")
            if member.isdev() or member.isfifo():
                raise ValueError(f"Special device member rejected in tarball: {raw_name!r}")

            parts = PurePosixPath(raw_name).parts
            if any(p == ".." for p in parts):
                raise ValueError(f"Path traversal member rejected in tarball: {raw_name!r}")
            clean_parts = [p for p in parts if p not in ("", ".")]
            if member.isdir():
                if clean_parts:
                    raise ValueError(f"Unexpected directory member in tarball: {raw_name!r}")
                continue
            if not member.isreg():
                raise ValueError(f"Non-regular archive member rejected: {raw_name!r}")
            if len(clean_parts) != 1:
                raise ValueError(f"Nested archive member path rejected: {raw_name!r}")

            fname = clean_parts[0]
            if fname in extracted:
                raise ValueError(f"Duplicate archive member rejected: {fname!r}")
            fh = tf.extractfile(member)
            if fh is None:
                raise ValueError(f"Unreadable archive member: {fname!r}")
            extracted[fname] = fh.read()

    if "SHA256SUMS" not in extracted:
        raise ValueError(f"Tarball missing required SHA256SUMS manifest: {tb_path}")

    checksums: dict[str, str] = {}
    sums_text = extracted["SHA256SUMS"].decode("utf-8")
    for line_no, raw_line in enumerate(sums_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        m = _SHA256SUM_LINE_RE.match(line)
        if not m:
            raise ValueError(f"Malformed SHA256SUMS line {line_no}: {raw_line!r}")
        digest, fname = m.group(1).lower(), m.group(2)
        if fname in checksums:
            raise ValueError(f"Duplicate SHA256SUMS entry for {fname!r}")
        checksums[fname] = digest

    if not checksums:
        raise ValueError("SHA256SUMS contains no checksum entries")

    for fname, expected_sha in checksums.items():
        if fname not in extracted:
            raise ValueError(f"SHA256SUMS references missing tarball file: {fname!r}")
        actual_sha = sha256_bytes(extracted[fname])
        if actual_sha != expected_sha:
            raise ValueError(
                f"SHA-256 checksum mismatch for {fname!r}: expected {expected_sha}, got {actual_sha}"
            )

    bin_map: dict[str, bytes] = {}
    for crate in crates:
        if crate not in checksums or crate not in extracted:
            raise ValueError(f"Required Rust binary {crate!r} missing from tarball/SHA256SUMS")
        bin_map[crate] = extracted[crate]
    return bin_map


def _install_rust_binaries(
    cfg: ResolvedConfig,
    bin_bytes_map: dict[str, bytes],
    *,
    crates: list[str],
    entries: dict[str, dict[str, Any]],
    prev_entries: dict[str, dict[str, Any]],
    created_dirs: list[str],
    created_set: set[str],
) -> tuple[list[str], int, int, int]:
    _ensure_dir_tracked(cfg.xdg.bin_home, created_dirs, created_set, stop_at=cfg.xdg.home)
    installed_bins: list[str] = []
    rust_changed = 0
    rust_unchanged = 0
    rust_backed_up = 0

    for crate in crates:
        data = bin_bytes_map[crate]
        dest_bin = cfg.xdg.bin_home / crate
        dest_key = str(dest_bin)
        backup_meta = entries.get(dest_key, {}).get("backup") or prev_entries.get(dest_key, {}).get("backup")
        if backup_meta is None and dest_key not in prev_entries and (dest_bin.exists() or dest_bin.is_symlink()):
            backup_meta = _backup_unmanaged_target(
                dest_bin, cfg.backup_dir, created_dirs, created_set, cfg.xdg.home
            )
            rust_backed_up += 1
        digest = sha256_bytes(data)
        already_matches = (
            dest_bin.is_file()
            and not dest_bin.is_symlink()
            and stat.S_IMODE(os.lstat(dest_bin).st_mode) == 0o755
            and sha256_file(dest_bin) == digest
        )
        if not already_matches:
            if dest_bin.is_symlink():
                dest_bin.unlink()
            atomic_write_bytes(dest_bin, data, mode=0o755)
            rust_changed += 1
        else:
            rust_unchanged += 1
        entry_bin: dict[str, Any] = {
            "kind": "file",
            "sha256": digest,
            "mode": 0o755,
            "mutable": False,
        }
        if isinstance(backup_meta, dict):
            entry_bin["backup"] = backup_meta
        entries[dest_key] = entry_bin
        installed_bins.append(crate)

    if "atlas-rs" in installed_bins:
        lint_link = cfg.xdg.bin_home / "atlas-lint"
        lint_key = str(lint_link)
        atlas_rs_bin = cfg.xdg.bin_home / "atlas-rs"
        backup_meta = entries.get(lint_key, {}).get("backup") or prev_entries.get(lint_key, {}).get("backup")
        if backup_meta is None and lint_key not in prev_entries and (lint_link.exists() or lint_link.is_symlink()):
            backup_meta = _backup_unmanaged_target(
                lint_link, cfg.backup_dir, created_dirs, created_set, cfg.xdg.home
            )
            rust_backed_up += 1
        if cfg.link_strategy == "symlink":
            target_str = str(atlas_rs_bin)
            if not (lint_link.is_symlink() and os.readlink(lint_link) == target_str):
                atomic_symlink(atlas_rs_bin, lint_link)
                rust_changed += 1
            else:
                rust_unchanged += 1
            entry_lint: dict[str, Any] = {
                "kind": "symlink",
                "target": target_str,
                "mutable": False,
            }
        else:
            data = atlas_rs_bin.read_bytes()
            digest = sha256_bytes(data)
            already_matches = (
                lint_link.is_file()
                and not lint_link.is_symlink()
                and stat.S_IMODE(os.lstat(lint_link).st_mode) == 0o755
                and sha256_file(lint_link) == digest
            )
            if not already_matches:
                if lint_link.is_symlink():
                    lint_link.unlink()
                atomic_write_bytes(lint_link, data, mode=0o755)
                rust_changed += 1
            else:
                rust_unchanged += 1
            entry_lint = {
                "kind": "file",
                "sha256": digest,
                "mode": 0o755,
                "mutable": False,
            }
        if isinstance(backup_meta, dict):
            entry_lint["backup"] = backup_meta
        entries[lint_key] = entry_lint

    return installed_bins, rust_changed, rust_unchanged, rust_backed_up


def _build_optional_rust_tools(
    cfg: ResolvedConfig,
    rust_src: Path,
    *,
    dry_run: bool,
    keep_cargo_cache: bool,
    entries: dict[str, dict[str, Any]],
    prev_entries: dict[str, dict[str, Any]],
    created_dirs: list[str],
    created_set: set[str],
    crates: list[str],
) -> tuple[list[str], int, int, int]:
    rust_root = rust_src.expanduser().resolve()
    cargo_toml = rust_root / "Cargo.toml"
    if not cargo_toml.is_file():
        raise FileNotFoundError(f"--rust-src does not contain Cargo.toml: {rust_root}")

    if dry_run:
        cache_note = f" (cache persisted at {cfg.cargo_cache_dir})" if keep_cargo_cache else ""
        log_err(f"dry-run: would build Rust crates {crates} from read-only {rust_root}{cache_note}")
        return crates, 0, 0, 0

    cargo_bin = shutil.which("cargo")
    if not cargo_bin:
        raise RuntimeError("cargo not found on PATH; cannot compile --rust-src crates")

    target_dir = cfg.cargo_cache_dir if keep_cargo_cache else (cfg.kit_state_dir / "cargo-target")
    _ensure_dir_tracked(target_dir, created_dirs, created_set, stop_at=cfg.xdg.home, mode=0o700)
    cmd = [cargo_bin, "build", "--release", "--locked", "--manifest-path", str(cargo_toml)]
    for crate in crates:
        cmd.extend(["-p", crate])

    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = str(target_dir)
    log_err(
        f"building Rust crates {crates} (isolated target dir: {target_dir}, "
        f"keep_cache={keep_cargo_cache})..."
    )
    proc = subprocess.run(cmd, env=env, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"cargo build failed with status {proc.returncode}")

    bin_bytes_map: dict[str, bytes] = {}
    for crate in crates:
        built_bin = target_dir / "release" / crate
        if not built_bin.is_file():
            raise FileNotFoundError(f"Expected compiled binary not found: {built_bin}")
        bin_bytes_map[crate] = built_bin.read_bytes()

    installed_bins, rust_changed, rust_unchanged, rust_backed_up = _install_rust_binaries(
        cfg,
        bin_bytes_map,
        crates=crates,
        entries=entries,
        prev_entries=prev_entries,
        created_dirs=created_dirs,
        created_set=created_set,
    )

    if not keep_cargo_cache:
        shutil.rmtree(target_dir, ignore_errors=True)
    return installed_bins, rust_changed, rust_unchanged, rust_backed_up


def _install_rust_tarball(
    cfg: ResolvedConfig,
    tarball_path: Path,
    *,
    dry_run: bool,
    entries: dict[str, dict[str, Any]],
    prev_entries: dict[str, dict[str, Any]],
    created_dirs: list[str],
    created_set: set[str],
    crates: list[str],
    verify_sig: Path | None = None,
    pubkey: str | None = None,
) -> tuple[list[str], int, int, int]:
    bin_bytes_map = _extract_and_verify_rust_tarball(
        tarball_path, crates, verify_sig=verify_sig, pubkey=pubkey
    )
    if dry_run:
        log_err(f"dry-run: verified tarball {tarball_path} for Rust binaries {crates}")
        return crates, 0, 0, 0

    log_err(f"installing verified Rust binaries {crates} from tarball {tarball_path}...")
    return _install_rust_binaries(
        cfg,
        bin_bytes_map,
        crates=crates,
        entries=entries,
        prev_entries=prev_entries,
        created_dirs=created_dirs,
        created_set=created_set,
    )


def run_install(
    cfg: ResolvedConfig,
    *,
    dry_run: bool = False,
    rust_src: Path | None = None,
    rust_tarball: Path | None = None,
    verify_sig: Path | None = None,
    pubkey: str | None = None,
    keep_cargo_cache: bool = False,
    enable_timers: bool = False,
) -> dict[str, Any]:
    eff_keep_cache = bool(
        keep_cargo_cache or cfg.integrations.get("rust_tools", {}).get("keep_cargo_cache", False)
    )
    rust_mode, eff_rust_path, rust_crates = _resolve_rust_tools(cfg, rust_src, rust_tarball)
    plan = build_install_plan(cfg)
    tvars = cfg.template_vars()
    pkg_plan = resolve_and_apply_packages(cfg, dry_run=dry_run)
    log_err(
        f"profile={cfg.profile} plan={cfg.plan} target={cfg.target} "
        f"strategy={cfg.link_strategy} packages={pkg_plan.action}"
    )

    if dry_run:
        # Validate every source/template renders cleanly without writing a single byte to disk
        preview_items: list[dict[str, Any]] = []
        for item in plan:
            if item.action == "render":
                data = render_template_bytes(item.source, tvars)
                digest = sha256_bytes(data)
                preview_items.append(
                    {"dest": str(item.dest), "action": "render", "sha256": digest}
                )
            elif item.action == "copy":
                digest = sha256_file(item.source)
                preview_items.append({"dest": str(item.dest), "action": "copy", "sha256": digest})
            elif item.action == "bin_shim":
                digest = sha256_bytes(render_bin_shim_bytes(item.source))
                preview_items.append({"dest": str(item.dest), "action": "bin_shim", "sha256": digest})
            else:
                preview_items.append(
                    {"dest": str(item.dest), "action": "symlink", "target": str(item.source)}
                )
        rust_preview: list[str] = []
        if rust_mode == "src" and eff_rust_path and rust_crates:
            rust_preview, _, _, _ = _build_optional_rust_tools(
                cfg,
                eff_rust_path,
                dry_run=True,
                keep_cargo_cache=eff_keep_cache,
                entries={},
                prev_entries={},
                created_dirs=[],
                created_set=set(),
                crates=rust_crates,
            )
        elif rust_mode == "tarball" and eff_rust_path and rust_crates:
            rust_preview, _, _, _ = _install_rust_tarball(
                cfg,
                eff_rust_path,
                dry_run=True,
                entries={},
                prev_entries={},
                created_dirs=[],
                created_set=set(),
                crates=rust_crates,
                verify_sig=verify_sig,
                pubkey=pubkey,
            )
        return {
            "status": "dry-run",
            "profile": cfg.profile,
            "plan": cfg.plan,
            "target": cfg.target,
            "manifest_path": str(cfg.manifest_path),
            "planned_count": len(preview_items),
            "packages": pkg_plan.to_dict(),
            "rust_crates": rust_preview,
            "keep_cargo_cache": eff_keep_cache,
            "items": preview_items,
        }

    # Validate tarball (and detached signature if requested) up front before mutating any file
    prefetched_tarball_bins: dict[str, bytes] | None = None
    if rust_mode == "tarball" and eff_rust_path and rust_crates:
        prefetched_tarball_bins = _extract_and_verify_rust_tarball(
            eff_rust_path,
            rust_crates,
            verify_sig=verify_sig,
            pubkey=pubkey,
        )

    prev_manifest = _load_existing_manifest(cfg.manifest_path)
    prev_entries: dict[str, dict[str, Any]] = (
        dict(prev_manifest.get("entries", {}))
        if isinstance(prev_manifest.get("entries"), dict)
        else {}
    )
    created_dirs: list[str] = [
        str(d) for d in prev_manifest.get("created_dirs", []) if isinstance(d, str)
    ]
    created_set: set[str] = set(created_dirs)

    _ensure_dir_tracked(
        cfg.kit_state_dir, created_dirs, created_set, stop_at=cfg.xdg.home, mode=0o700
    )

    has_rust = rust_mode is not None and eff_rust_path is not None and bool(rust_crates)
    rust_dests = {str(cfg.xdg.bin_home / crate) for crate in rust_crates} if has_rust else set()
    rust_lint_override = (
        str(cfg.xdg.bin_home / "atlas-lint")
        if has_rust and "atlas-rs" in rust_crates
        else None
    )
    if rust_lint_override:
        rust_dests.add(rust_lint_override)

    new_entries: dict[str, dict[str, Any]] = {}
    planned_dests = {str(item.dest) for item in plan} | rust_dests
    changed_count = 0
    unchanged_count = 0
    backed_up_count = 0

    # Remove stale entries from an earlier profile if switching profiles
    for old_dest_str, old_meta in list(prev_entries.items()):
        if old_dest_str not in planned_dests:
            old_dest = Path(old_dest_str)
            if old_dest.exists() or old_dest.is_symlink():
                old_dest.unlink(missing_ok=True)
                changed_count += 1
            bmeta = old_meta.get("backup")
            if isinstance(bmeta, dict):
                _restore_backup_meta(old_dest, bmeta)

    for item in plan:
        dest = item.dest
        dest_key = str(dest)
        prev_meta = prev_entries.get(dest_key)
        backup_meta: dict[str, Any] | None = (
            prev_meta.get("backup") if isinstance(prev_meta, dict) else None
        )

        dir_mode = 0o700 if dest.parent == cfg.kit_config_dir else None
        _ensure_dir_tracked(
            dest.parent, created_dirs, created_set, stop_at=cfg.xdg.home, mode=dir_mode
        )

        exists_now = dest.exists() or dest.is_symlink()
        if exists_now and prev_meta is None:
            if item.mutable and dest.is_file() and not dest.is_symlink():
                # Preserve existing user vault note untouched without overwriting
                cur_hash = sha256_file(dest)
                new_entries[dest_key] = {
                    "kind": "file",
                    "sha256": cur_hash,
                    "mode": item.mode,
                    "mutable": True,
                    "preserved_existing": True,
                }
                unchanged_count += 1
                continue
            backup_meta = _backup_unmanaged_target(
                dest, cfg.backup_dir, created_dirs, created_set, cfg.xdg.home
            )
            backed_up_count += 1

        if rust_lint_override and dest_key == rust_lint_override:
            if backup_meta:
                new_entries[dest_key] = {"backup": backup_meta}
            continue

        if item.action in ("render", "copy", "bin_shim"):
            if item.action == "render":
                desired_bytes = render_template_bytes(item.source, tvars)
            elif item.action == "bin_shim":
                desired_bytes = render_bin_shim_bytes(item.source)
            else:
                desired_bytes = item.source.read_bytes()
            desired_sha = sha256_bytes(desired_bytes)

            if (
                prev_meta is not None
                and item.mutable
                and dest.is_file()
                and not dest.is_symlink()
            ):
                # User-editable vault starter note already installed: never clobber user edits
                entry_obj: dict[str, Any] = {
                    "kind": "file",
                    "sha256": prev_meta.get("sha256", desired_sha),
                    "mode": item.mode,
                    "mutable": True,
                }
                if prev_meta.get("preserved_existing"):
                    entry_obj["preserved_existing"] = True
                if backup_meta:
                    entry_obj["backup"] = backup_meta
                new_entries[dest_key] = entry_obj
                unchanged_count += 1
                continue

            already_matches = False
            if dest.is_file() and not dest.is_symlink():
                cur_mode = stat.S_IMODE(os.lstat(dest).st_mode)
                if cur_mode == item.mode and sha256_file(dest) == desired_sha:
                    already_matches = True

            if not already_matches:
                if dest.is_symlink():
                    dest.unlink()
                atomic_write_bytes(dest, desired_bytes, mode=item.mode)
                changed_count += 1
            else:
                unchanged_count += 1

            entry_file: dict[str, Any] = {
                "kind": "file",
                "sha256": desired_sha,
                "mode": item.mode,
                "mutable": item.mutable,
            }
            if backup_meta:
                entry_file["backup"] = backup_meta
            new_entries[dest_key] = entry_file
        else:
            target_str = str(item.source)
            already_linked = dest.is_symlink() and os.readlink(dest) == target_str
            if not already_linked:
                atomic_symlink(item.source, dest)
                changed_count += 1
            else:
                unchanged_count += 1

            entry_link: dict[str, Any] = {
                "kind": "symlink",
                "target": target_str,
                "mutable": False,
            }
            if backup_meta:
                entry_link["backup"] = backup_meta
            new_entries[dest_key] = entry_link

    rust_installed: list[str] = []
    if rust_mode == "src" and eff_rust_path and rust_crates:
        rust_installed, rust_changed, rust_unchanged, rust_backed_up = _build_optional_rust_tools(
            cfg,
            eff_rust_path,
            dry_run=False,
            keep_cargo_cache=eff_keep_cache,
            entries=new_entries,
            prev_entries=prev_entries,
            created_dirs=created_dirs,
            created_set=created_set,
            crates=rust_crates,
        )
        changed_count += rust_changed
        unchanged_count += rust_unchanged
        backed_up_count += rust_backed_up
    elif rust_mode == "tarball" and prefetched_tarball_bins is not None and rust_crates:
        log_err(f"installing verified Rust binaries {rust_crates} from tarball {eff_rust_path}...")
        rust_installed, rust_changed, rust_unchanged, rust_backed_up = _install_rust_binaries(
            cfg,
            prefetched_tarball_bins,
            crates=rust_crates,
            entries=new_entries,
            prev_entries=prev_entries,
            created_dirs=created_dirs,
            created_set=created_set,
        )
        changed_count += rust_changed
        unchanged_count += rust_unchanged
        backed_up_count += rust_backed_up

    manifest_doc = {
        "schema_version": 2,
        "agy_kit_version": __version__,
        "profile": cfg.profile,
        "plan": cfg.plan,
        "target": cfg.target,
        "link_strategy": cfg.link_strategy,
        "keep_cargo_cache": eff_keep_cache,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "paths": {
            "agy_config_dir": str(cfg.agy_config_dir),
            "kit_config_dir": str(cfg.kit_config_dir),
            "plan_path": str(cfg.plan_path),
            "gemini_config_dir": str(cfg.gemini_config_dir),
            "opencode_config_dir": str(cfg.opencode_config_dir),
            "atlas_dir": str(cfg.atlas_dir),
            "systemd_user_dir": str(cfg.systemd_user_dir),
            "bin_home": str(cfg.xdg.bin_home),
            "cargo_cache_dir": str(cfg.cargo_cache_dir),
        },
        "created_dirs": created_dirs,
        "entries": new_entries,
    }
    atomic_write_bytes(
        cfg.manifest_path,
        (json.dumps(manifest_doc, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        mode=0o600,
    )

    timers_enabled = False
    if enable_timers and "systemd_units" in cfg.modules:
        systemctl = shutil.which("systemctl")
        if systemctl:
            subprocess.run([systemctl, "--user", "daemon-reload"], check=False)
            for unit in SYSTEMD_UNITS:
                subprocess.run([systemctl, "--user", "enable", "--now", f"{unit}.timer"], check=False)
            timers_enabled = True

    log_err(
        f"install complete: total={len(new_entries)} changed={changed_count} "
        f"unchanged={unchanged_count} backups={backed_up_count}"
    )
    return {
        "status": "installed",
        "profile": cfg.profile,
        "plan": cfg.plan,
        "target": cfg.target,
        "manifest_path": str(cfg.manifest_path),
        "total_entries": len(new_entries),
        "changed_count": changed_count,
        "unchanged_count": unchanged_count,
        "backed_up_count": backed_up_count,
        "packages": pkg_plan.to_dict(),
        "rust_crates": rust_installed,
        "keep_cargo_cache": eff_keep_cache,
        "timers_enabled": timers_enabled,
    }


def run_set_plan(
    cfg: ResolvedConfig,
    new_plan: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fast-path plan dial switch delegating to zero-overhead `plan_fast.fast_set_plan`."""
    return fast_set_plan(
        repo_root=str(cfg.repo_root),
        new_plan=new_plan,
        manifest_path=str(cfg.manifest_path),
        dry_run=dry_run,
        extra_tvars=cfg.template_vars(),
    )


def run_doctor(cfg: ResolvedConfig) -> tuple[int, dict[str, Any]]:
    errors: list[str] = []
    warnings: list[str] = []
    checks_run: list[str] = []

    if not cfg.manifest_path.is_file():
        return 1, {
            "status": "fail",
            "errors": [f"Manifest not found: {cfg.manifest_path} (run install first)"],
            "warnings": [],
            "checks": [],
        }

    checks_run.append("manifest_permissions")
    st_dir = stat.S_IMODE(os.lstat(cfg.kit_state_dir).st_mode)
    st_man = stat.S_IMODE(os.lstat(cfg.manifest_path).st_mode)
    if st_dir & 0o077:
        errors.append(f"State dir {cfg.kit_state_dir} must be 0700, got {oct(st_dir)}")
    if st_man & 0o077:
        errors.append(f"Manifest {cfg.manifest_path} must be 0600, got {oct(st_man)}")

    manifest = json.loads(cfg.manifest_path.read_text(encoding="utf-8"))
    installed_profile = str(manifest.get("profile", cfg.profile))
    installed_plan = str(manifest.get("plan", DEFAULT_PLAN))
    installed_target = str(manifest.get("target", DEFAULT_TARGET))
    entries = manifest.get("entries", {})
    if not isinstance(entries, dict) or not entries:
        errors.append("Manifest contains zero tracked entries")

    checks_run.append("manifest_entries")
    for dest_str, meta in sorted(entries.items()):
        dest = Path(dest_str)
        kind = str(meta.get("kind", ""))
        if kind == "symlink":
            expected_target = str(meta.get("target", ""))
            if not dest.is_symlink():
                errors.append(f"Expected symlink missing or replaced: {dest}")
                continue
            actual_target = os.readlink(dest)
            if actual_target != expected_target:
                errors.append(
                    f"Symlink drift at {dest}: expected -> {expected_target}, got -> {actual_target}"
                )
            elif not dest.exists():
                errors.append(f"Dangling symlink at {dest} -> {expected_target}")
        elif kind == "file":
            if dest.is_symlink() or not dest.is_file():
                errors.append(f"Expected regular file missing: {dest}")
                continue
            expected_mode = int(meta.get("mode", 0o644))
            actual_mode = stat.S_IMODE(os.lstat(dest).st_mode)
            if (expected_mode & 0o111) and not (actual_mode & 0o111):
                errors.append(f"Executable bit missing on {dest} (got {oct(actual_mode)})")
            if not meta.get("mutable", False):
                actual_sha = sha256_file(dest)
                expected_sha = str(meta.get("sha256", ""))
                if expected_sha and actual_sha != expected_sha:
                    errors.append(f"Content drift detected in {dest}")

    # Plan configuration check
    m_paths = manifest.get("paths", {})
    plan_file = Path(str(m_paths.get("plan_path", cfg.plan_path)))
    if str(plan_file) in entries:
        checks_run.append("plan_config")
        if not plan_file.is_file():
            errors.append(f"Persisted plan config missing: {plan_file}")
        else:
            try:
                pdoc = json.loads(plan_file.read_text(encoding="utf-8"))
                p_val = str(pdoc.get("plan", ""))
                if p_val not in VALID_PLANS:
                    errors.append(f"Invalid plan dial in {plan_file}: {p_val!r}")
                elif p_val != installed_plan:
                    errors.append(f"Plan drift: manifest={installed_plan!r} vs {plan_file}={p_val!r}")
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"Corrupt plan config {plan_file}: {exc}")

    # Directive budget & mirror parity check
    checks_run.append("directives_parity")
    agy_dir = Path(str(m_paths.get("agy_config_dir", cfg.agy_config_dir)))
    gem_dir = Path(str(m_paths.get("gemini_config_dir", cfg.gemini_config_dir)))
    oc_dir = Path(str(m_paths.get("opencode_config_dir", cfg.opencode_config_dir)))
    primary_gem = agy_dir / "GEMINI.md"
    if primary_gem.is_file():
        gem_bytes = primary_gem.read_bytes()
        if len(gem_bytes) >= 24000:
            errors.append(f"GEMINI.md exceeds 24000B hard cap ({len(gem_bytes)}B)")
        elif len(gem_bytes) >= 12000:
            warnings.append(f"GEMINI.md exceeds 12000B soft cap ({len(gem_bytes)}B)")
        mirror_gem = gem_dir / "GEMINI.md"
        if mirror_gem.is_file() and mirror_gem.read_bytes() != gem_bytes:
            errors.append("GEMINI.md mirror out of sync between agy_config_dir and gemini_config_dir")
        oc_agents = oc_dir / "AGENTS.md"
        if (
            installed_target == "agy"
            and str(oc_agents) in entries
            and oc_agents.is_file()
            and oc_agents.read_bytes() != gem_bytes
        ):
            errors.append("OpenCode AGENTS.md mirror out of sync with GEMINI.md")

    if installed_target in ("opencode", "both"):
        checks_run.append("opencode_adapter")
        oc_agents = oc_dir / "AGENTS.md"
        oc_router = oc_dir / "agy-router.json"
        if not oc_agents.is_file():
            errors.append(f"OpenCode AGENTS.md missing: {oc_agents}")
        else:
            oc_bytes = oc_agents.read_bytes()
            if len(oc_bytes) >= 24000:
                errors.append(f"OpenCode AGENTS.md exceeds 24000B hard cap ({len(oc_bytes)}B)")
            elif len(oc_bytes) >= 12000:
                warnings.append(f"OpenCode AGENTS.md exceeds 12000B soft cap ({len(oc_bytes)}B)")
        if not oc_router.is_file():
            errors.append(f"OpenCode router config missing: {oc_router}")
        else:
            try:
                rdoc = json.loads(oc_router.read_text(encoding="utf-8"))
                if rdoc.get("plan") != installed_plan:
                    errors.append(
                        f"OpenCode router plan mismatch: {rdoc.get('plan')!r} != {installed_plan!r}"
                    )
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"Invalid OpenCode router JSON {oc_router}: {exc}")

    # Hooks JSON & executable target check
    checks_run.append("hooks_executables")
    hooks_file = agy_dir / "hooks.json"
    if hooks_file.is_file():
        try:
            hooks_doc = json.loads(hooks_file.read_text(encoding="utf-8"))
            for hook_name, spec in hooks_doc.items():
                if not isinstance(spec, dict) or not spec.get("enabled", True):
                    continue
                for phase in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"):
                    items = spec.get(phase, [])
                    if not isinstance(items, list):
                        continue
                    for entry in items:
                        nested = entry.get("hooks", [entry]) if isinstance(entry, dict) else []
                        for h in nested:
                            if not isinstance(h, dict):
                                continue
                            cmd = str(h.get("command", "")).strip()
                            if not cmd:
                                continue
                            cmd_path = Path(
                                cmd.replace("$HOME", str(cfg.xdg.home)).replace(
                                    "${HOME}", str(cfg.xdg.home)
                                )
                            )
                            if not cmd_path.is_file() or not os.access(cmd_path, os.X_OK):
                                errors.append(
                                    f"Hook {hook_name}.{phase} target missing or non-executable: {cmd_path}"
                                )
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in {hooks_file}: {exc}")

    # Atlas starter vault strict lint check (research / full)
    bin_dir = Path(str(m_paths.get("bin_home", cfg.xdg.bin_home)))
    atlas_dir = Path(str(m_paths.get("atlas_dir", cfg.atlas_dir)))
    atlas_lint_bin = bin_dir / "atlas-lint"
    if installed_profile in ("research", "full"):
        checks_run.append("atlas_lint_strict")
        if not atlas_lint_bin.exists():
            errors.append(f"atlas-lint missing at {atlas_lint_bin}")
        elif not atlas_dir.is_dir():
            errors.append(f"Atlas vault directory missing at {atlas_dir}")
        else:
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run(
                [str(atlas_lint_bin), "--strict", str(atlas_dir)],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                errors.append(f"atlas-lint --strict failed (rc={proc.returncode}): {detail}")

    # Systemd unit syntax & ExecStart verification (full)
    systemd_dir = Path(str(m_paths.get("systemd_user_dir", cfg.systemd_user_dir)))
    if installed_profile == "full":
        checks_run.append("systemd_units")
        for unit in SYSTEMD_UNITS:
            svc = systemd_dir / f"{unit}.service"
            tmr = systemd_dir / f"{unit}.timer"
            if not svc.is_file():
                errors.append(f"Missing systemd service unit: {svc}")
                continue
            if not tmr.is_file():
                errors.append(f"Missing systemd timer unit: {tmr}")
                continue
            svc_text = svc.read_text(encoding="utf-8")
            tmr_text = tmr.read_text(encoding="utf-8")
            if "[Unit]" not in svc_text or "[Service]" not in svc_text:
                errors.append(f"Malformed service unit sections in {svc}")
            if "[Unit]" not in tmr_text or "[Timer]" not in tmr_text:
                errors.append(f"Malformed timer unit sections in {tmr}")
            for line in svc_text.splitlines():
                if line.startswith("ExecStart="):
                    raw_exec = line.split("=", 1)[1].strip().split()[0]
                    exec_path = Path(raw_exec.replace("%h", str(cfg.xdg.home)))
                    if not exec_path.is_file() or not os.access(exec_path, os.X_OK):
                        errors.append(f"{svc.name} ExecStart binary not executable: {exec_path}")

    # Keys directory permission hygiene (if present)
    if cfg.keys_dir.exists():
        checks_run.append("keys_permissions")
        kmode = stat.S_IMODE(os.lstat(cfg.keys_dir).st_mode)
        if kmode & 0o077:
            errors.append(f"Keys directory {cfg.keys_dir} must be 0700, got {oct(kmode)}")
        for kf in cfg.keys_dir.iterdir():
            if kf.is_file() and not kf.is_symlink():
                fmode = stat.S_IMODE(os.lstat(kf).st_mode)
                if fmode & 0o077:
                    errors.append(f"Secret file {kf} must be 0600, got {oct(fmode)}")

    rc = 0 if not errors else 1
    return rc, {
        "status": "pass" if rc == 0 else "fail",
        "profile": installed_profile,
        "plan": installed_plan,
        "target": installed_target,
        "manifest_path": str(cfg.manifest_path),
        "checked_entries": len(entries) if isinstance(entries, dict) else 0,
        "checks": checks_run,
        "warnings": warnings,
        "errors": errors,
    }


def run_uninstall(cfg: ResolvedConfig, *, dry_run: bool = False) -> dict[str, Any]:
    if not cfg.manifest_path.is_file():
        log_err("nothing to uninstall (manifest not found)")
        return {
            "status": "noop",
            "removed_count": 0,
            "restored_backups": 0,
            "pruned_dirs": 0,
        }

    manifest = json.loads(cfg.manifest_path.read_text(encoding="utf-8"))
    entries: dict[str, dict[str, Any]] = (
        manifest.get("entries", {}) if isinstance(manifest.get("entries"), dict) else {}
    )
    created_dirs: list[str] = [
        str(d) for d in manifest.get("created_dirs", []) if isinstance(d, str)
    ]

    if dry_run:
        return {
            "status": "dry-run",
            "would_remove": len(entries),
            "manifest_path": str(cfg.manifest_path),
        }

    removed_count = 0
    restored_backups = 0
    preserved_user_files = 0

    for dest_str, meta in sorted(entries.items()):
        dest = Path(dest_str)
        if meta.get("preserved_existing"):
            # Existed prior to agy-kit install and was left untouched
            preserved_user_files += 1
            continue
        if dest.exists() or dest.is_symlink():
            dest.unlink(missing_ok=True)
            removed_count += 1
        bmeta = meta.get("backup")
        if isinstance(bmeta, dict):
            _restore_backup_meta(dest, bmeta)
            restored_backups += 1

    # Clean manifest, backup store, and temporary cargo target dir
    if cfg.backup_dir.is_dir():
        for leftover in cfg.backup_dir.iterdir():
            leftover.unlink(missing_ok=True)
        try:
            cfg.backup_dir.rmdir()
        except OSError:
            pass

    cargo_tmp = cfg.kit_state_dir / "cargo-target"
    if cargo_tmp.is_dir():
        shutil.rmtree(cargo_tmp, ignore_errors=True)

    m_paths = manifest.get("paths", {}) if isinstance(manifest.get("paths"), dict) else {}
    cargo_cache = Path(str(m_paths.get("cargo_cache_dir", cfg.cargo_cache_dir)))
    if cargo_cache.is_dir():
        shutil.rmtree(cargo_cache, ignore_errors=True)
        try:
            cargo_cache.parent.rmdir()
        except OSError:
            pass

    cfg.manifest_path.unlink(missing_ok=True)
    try:
        cfg.kit_state_dir.rmdir()
    except OSError:
        pass

    # Prune empty directories created by agy-kit from deepest to shallowest
    pruned_dirs = 0
    sorted_dirs = sorted(
        set(created_dirs),
        key=lambda p: len(Path(p).parts),
        reverse=True,
    )
    for d_str in sorted_dirs:
        dp = Path(d_str)
        if dp == cfg.xdg.home or not dp.is_dir() or dp.is_symlink():
            continue
        try:
            dp.rmdir()
            pruned_dirs += 1
        except OSError:
            # Directory not empty (contains user files or restored backups); keep safely
            continue

    log_err(
        f"uninstall complete: removed={removed_count} restored_backups={restored_backups} "
        f"pruned_dirs={pruned_dirs}"
    )
    return {
        "status": "uninstalled",
        "removed_count": removed_count,
        "restored_backups": restored_backups,
        "preserved_user_files": preserved_user_files,
        "pruned_dirs": pruned_dirs,
    }
