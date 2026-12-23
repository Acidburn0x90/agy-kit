"""Zero-overhead fast-path for `--set-plan <dial>` (<50 ms steady-state & rewrite).

Imports only core stdlib C-backed modules (`hashlib`, `json`, `os`, `stat`, `sys`, `time`)
to keep CLI startup + atomic updates well below 50 ms even under `python3 -B -S`.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import time

sys.dont_write_bytecode = True

DEFAULT_PLAN = "ai-ultra"

PLAN_METADATA: dict[str, dict[str, object]] = {
    "free": {
        "label": "Google Antigravity Free",
        "d2_floor": "gemini-helium",
        "orchestrator_allowed": False,
        "summary": "Helium/Flash only (no Neon/Carbon); D0 offloads to local on amber/red.",
    },
    "ai-plus": {
        "label": "Google AI Plus",
        "d2_floor": "gemini-helium",
        "orchestrator_allowed": False,
        "summary": "Helium/Flash tiers; D2 floor is Gemini Helium (High).",
    },
    "ai-pro-trial": {
        "label": "Google AI Pro (Trial)",
        "d2_floor": "gemini-helium",
        "orchestrator_allowed": False,
        "summary": "Trial tier; Neon/Carbon gated; D2 floor is Gemini Helium (High).",
    },
    "ai-pro": {
        "label": "Google AI Pro",
        "d2_floor": "orchestrator-carbon",
        "orchestrator_allowed": True,
        "summary": "Orchestrator Neon default; D2 floor is Orchestrator Carbon (never downgraded).",
    },
    "ai-ultra": {
        "label": "Google AI Ultra",
        "d2_floor": "orchestrator-carbon",
        "orchestrator_allowed": True,
        "summary": "High-headroom Orchestrator Neon/Carbon; D2 floor is Orchestrator Carbon.",
    },
    "workspace-starter": {
        "label": "Google Workspace Starter",
        "d2_floor": "gemini-helium",
        "orchestrator_allowed": False,
        "summary": "Workspace Starter tier; D2 floor is Gemini Helium (High).",
    },
    "team-standard": {
        "label": "Google Team Standard",
        "d2_floor": "orchestrator-carbon",
        "orchestrator_allowed": True,
        "summary": "Team Standard tier; Orchestrator Neon/Carbon enabled.",
    },
    "team-premium": {
        "label": "Google Team Premium",
        "d2_floor": "orchestrator-carbon",
        "orchestrator_allowed": True,
        "summary": "Team Premium tier; full Orchestrator Neon/Carbon headroom.",
    },
    "workspace-payg": {
        "label": "Google Workspace Pay-As-You-Go",
        "d2_floor": "orchestrator-carbon",
        "orchestrator_allowed": True,
        "summary": "Metered Workspace PAYG; D2 floor is Orchestrator Carbon.",
    },
    "gcp-payg": {
        "label": "Google Cloud Pay-As-You-Go",
        "d2_floor": "gemini-4-argon",
        "orchestrator_allowed": True,
        "summary": "GCP PAYG with Gemini 4 Argon D2 floor.",
    },
    "gemini-enterprise": {
        "label": "Google Gemini Enterprise",
        "d2_floor": "gemini-4-argon",
        "orchestrator_allowed": True,
        "summary": "Enterprise tier with Gemini 4 Argon D2 floor.",
    },
    "local-only": {
        "label": "Local-Only ($0)",
        "d2_floor": "local-qwen4/qwen4-35b-a3b",
        "orchestrator_allowed": False,
        "summary": "100% local $0 OpenCode/Ollama/llama.cpp routing; zero cloud calls.",
    },
}
VALID_PLANS = tuple(PLAN_METADATA.keys())


def _log_err(msg: str) -> None:
    sys.stderr.write(f"[agy-kit] {msg}\n")


def _atomic_write_bytes(dest: str, data: bytes, mode: int) -> None:
    parent = os.path.dirname(dest)
    if parent:
        os.makedirs(parent, exist_ok=True)
    base = os.path.basename(dest)
    pid = os.getpid()
    seq = 0
    while True:
        tmp = os.path.join(parent, f".{base}.{pid}.{seq}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            break
        except FileExistsError:
            seq += 1
    try:
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _render_tmpl(src: str, tvars: dict[str, str]) -> bytes:
    with open(src, "r", encoding="utf-8") as fh:
        text = fh.read()
    for key, val in tvars.items():
        token = "{{" + key + "}}"
        if token in text:
            text = text.replace(token, val)
    if "{{" in text:
        start = text.index("{{")
        end = text.find("}}", start + 2)
        snippet = text[start : end + 2] if end != -1 else text[start : start + 24]
        raise ValueError(f"Unresolved placeholder {snippet!r} in template {src}")
    return text.encode("utf-8")


def _xdg_path(env: dict[str, str], home: str, key: str, default_rel: str) -> str:
    val = env.get(key, "").strip()
    if val and os.path.isabs(val):
        return val
    return os.path.join(home, default_rel)


def fast_set_plan(
    *,
    repo_root: str,
    new_plan: str,
    manifest_path: str | None = None,
    dry_run: bool = False,
    extra_tvars: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, object]:
    """Atomically switch plan dial, re-render plan-dependent files, and clear burn cache."""
    plan = new_plan.strip()
    if plan not in PLAN_METADATA:
        raise ValueError(f"Unknown plan dial {new_plan!r}; expected one of {VALID_PLANS}")

    environ = env if env is not None else os.environ
    raw_home = environ.get("HOME", "").strip()
    home = raw_home if raw_home else os.path.expanduser("~")
    if not os.path.isabs(home):
        raise ValueError(f"HOME must be an absolute path, got: {home}")

    config_home = _xdg_path(environ, home, "XDG_CONFIG_HOME", ".config")
    data_home = _xdg_path(environ, home, "XDG_DATA_HOME", os.path.join(".local", "share"))
    state_home = _xdg_path(environ, home, "XDG_STATE_HOME", os.path.join(".local", "state"))
    cache_home = _xdg_path(environ, home, "XDG_CACHE_HOME", ".cache")
    bin_home = _xdg_path(environ, home, "XDG_BIN_HOME", os.path.join(".local", "bin"))
    raw_rt = environ.get("XDG_RUNTIME_DIR", "").strip()
    raw_tmp = environ.get("TMPDIR", "").strip()
    base_tmp = raw_tmp if raw_tmp and os.path.isabs(raw_tmp) else os.path.join(os.sep, "tmp")
    runtime_dir = (
        raw_rt if raw_rt and os.path.isabs(raw_rt) else os.path.join(base_tmp, f"agy-runtime-{os.getuid()}")
    )

    mpath = manifest_path or os.path.join(state_home, "agy-kit", "manifest.json")
    if not os.path.isfile(mpath):
        raise FileNotFoundError(f"Manifest not found: {mpath} (run install before --set-plan)")

    with open(mpath, "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    entries = manifest.get("entries")
    if not isinstance(entries, dict):
        raise ValueError(f"Corrupt manifest (missing entries map): {mpath}")

    prev_plan = str(manifest.get("plan", DEFAULT_PLAN))
    installed_profile = str(manifest.get("profile", "core"))
    installed_target = str(manifest.get("target", "agy"))
    m_paths = manifest.get("paths", {}) if isinstance(manifest.get("paths"), dict) else {}

    agy_dir = str(m_paths.get("agy_config_dir") or os.path.join(config_home, "agy"))
    kit_cfg_dir = str(m_paths.get("kit_config_dir") or os.path.join(config_home, "agy-kit"))
    plan_file = str(m_paths.get("plan_path") or os.path.join(kit_cfg_dir, "plan.json"))
    gem_dir = str(m_paths.get("gemini_config_dir") or os.path.join(home, ".gemini", "config"))
    oc_dir = str(m_paths.get("opencode_config_dir") or os.path.join(config_home, "opencode"))
    atlas_dir = str(m_paths.get("atlas_dir") or os.path.join(data_home, "atlas"))
    systemd_dir = str(m_paths.get("systemd_user_dir") or os.path.join(config_home, "systemd", "user"))
    eff_bin_home = str(m_paths.get("bin_home") or bin_home)
    kit_data_dir = os.path.join(data_home, "agy-kit")
    kit_state_dir = os.path.dirname(mpath)
    keys_dir = os.path.join(config_home, "keys")

    # Preserve any custom local decision endpoint/model already written to agy-router.json
    dec_url = "http://127.0.0.1:11437/v1/chat/completions"
    dec_model = "qwen3.5-4b-drafter"
    oc_router_path = os.path.join(oc_dir, "agy-router.json")
    if os.path.isfile(oc_router_path):
        try:
            with open(oc_router_path, "r", encoding="utf-8") as rfh:
                existing_router = json.load(rfh)
            if isinstance(existing_router, dict):
                dec_url = str(existing_router.get("local_decision_endpoint") or dec_url)
                dec_model = str(existing_router.get("local_decision_model") or dec_model)
        except (OSError, json.JSONDecodeError):
            pass

    pmeta = PLAN_METADATA[plan]
    tvars: dict[str, str] = {
        "HOME": home,
        "XDG_CONFIG_HOME": config_home,
        "XDG_DATA_HOME": data_home,
        "XDG_STATE_HOME": state_home,
        "XDG_CACHE_HOME": cache_home,
        "XDG_BIN_HOME": eff_bin_home,
        "XDG_RUNTIME_DIR": runtime_dir,
        "AGY_CONFIG_DIR": agy_dir,
        "AGY_KIT_CONFIG_DIR": kit_cfg_dir,
        "AGY_KIT_DATA_DIR": kit_data_dir,
        "AGY_KIT_STATE_DIR": kit_state_dir,
        "AGY_PLAN_FILE": plan_file,
        "GEMINI_CONFIG_DIR": gem_dir,
        "OPENCODE_CONFIG_DIR": oc_dir,
        "ATLAS_DIR": atlas_dir,
        "KEYS_DIR": keys_dir,
        "SYSTEMD_USER_DIR": systemd_dir,
        "PROFILE": installed_profile,
        "TARGET": installed_target,
        "PLAN": plan,
        "PLAN_LABEL": str(pmeta["label"]),
        "PLAN_D2_FLOOR": str(pmeta["d2_floor"]),
        "PLAN_ORCHESTRATOR_ALLOWED": "true" if pmeta["orchestrator_allowed"] else "false",
        "PLAN_ROUTING_SUMMARY": str(pmeta["summary"]),
        "DECISION_LOCAL_URL": dec_url,
        "DECISION_LOCAL_MODEL": dec_model,
    }
    if extra_tvars:
        # Caller-provided overrides (e.g. from custom --config TOML) for non-plan vars
        for k, v in extra_tvars.items():
            if k not in ("PLAN", "PLAN_LABEL", "PLAN_D2_FLOOR", "PLAN_ORCHESTRATOR_ALLOWED", "PLAN_ROUTING_SUMMARY", "PROFILE", "TARGET"):
                tvars[k] = v

    directives_dir = os.path.join(repo_root, "modules", "directives")
    candidates: tuple[tuple[str, str, int, bool], ...] = (
        (plan_file, os.path.join(directives_dir, "plan.json.tmpl"), 0o600, True),
        (os.path.join(agy_dir, "GEMINI.md"), os.path.join(directives_dir, "GEMINI.md.tmpl"), 0o644, False),
        (os.path.join(gem_dir, "GEMINI.md"), os.path.join(directives_dir, "GEMINI.md.tmpl"), 0o644, False),
        (
            os.path.join(oc_dir, "AGENTS.md"),
            os.path.join(
                directives_dir,
                "AGENTS.opencode.md.tmpl"
                if installed_target in ("opencode", "both")
                else "GEMINI.md.tmpl",
            ),
            0o644,
            False,
        ),
        (oc_router_path, os.path.join(directives_dir, "opencode-router.json.tmpl"), 0o644, False),
    )

    updated_files: list[str] = []
    unchanged_files: list[str] = []

    for dest, tmpl, default_mode, always_update in candidates:
        meta = entries.get(dest)
        if not always_update:
            if not isinstance(meta, dict) or meta.get("kind") != "file":
                continue

        mode = 0o600 if always_update else (int(meta.get("mode", default_mode)) if isinstance(meta, dict) else default_mode)
        data = _render_tmpl(tmpl, tvars)
        digest = hashlib.sha256(data).hexdigest()

        needs_write = True
        if isinstance(meta, dict) and meta.get("sha256") == digest:
            try:
                st = os.lstat(dest)
                if stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == mode:
                    needs_write = False
            except OSError:
                needs_write = True

        if needs_write:
            updated_files.append(dest)
            if not dry_run:
                _atomic_write_bytes(dest, data, mode)
        else:
            unchanged_files.append(dest)

        if not dry_run and isinstance(meta, dict):
            meta["sha256"] = digest
            meta["mode"] = mode

    burn_cache = os.path.join(state_home, "agy-router", "burn_cache.json")
    burn_cache_present = os.path.isfile(burn_cache) or os.path.islink(burn_cache)
    if burn_cache_present and not dry_run:
        try:
            os.unlink(burn_cache)
        except FileNotFoundError:
            pass

    if not dry_run and (prev_plan != plan or updated_files):
        manifest["plan"] = plan
        manifest["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        _atomic_write_bytes(
            mpath,
            (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            0o600,
        )

    if not dry_run:
        _log_err(
            f"plan updated: {prev_plan} -> {plan} "
            f"(updated={len(updated_files)} unchanged={len(unchanged_files)} "
            f"burn_cache_cleared={burn_cache_present})"
        )

    return {
        "status": "dry-run" if dry_run else "updated",
        "previous_plan": prev_plan,
        "plan": plan,
        "profile": installed_profile,
        "target": installed_target,
        "updated_files": updated_files,
        "unchanged_files": unchanged_files,
        "burn_cache_invalidated": burn_cache_present,
        "manifest_path": mpath,
    }


def try_fast_cli(argv: list[str]) -> int | None:
    """Handle `bootstrap.sh --set-plan <dial> [--dry-run] [--json]` without importing full CLI.

    Returns an exit code if handled, or None to fall back to the full argparse CLI.
    """
    if "--set-plan" not in argv and not any(a.startswith("--set-plan=") for a in argv):
        return None
    if any(a in ("-h", "--help", "--config") or a.startswith("--config=") for a in argv):
        return None

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dial: str | None = None
    dry_run = False
    pretty = False

    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg == "--repo-root":
            if i + 1 >= n:
                return None
            repo_root = argv[i + 1]
            i += 2
        elif arg.startswith("--repo-root="):
            repo_root = arg.split("=", 1)[1]
            i += 1
        elif arg == "--set-plan":
            if i + 1 >= n:
                return None
            dial = argv[i + 1]
            i += 2
        elif arg.startswith("--set-plan="):
            dial = arg.split("=", 1)[1]
            i += 1
        elif arg == "--dry-run":
            dry_run = True
            i += 1
        elif arg == "--json":
            pretty = True
            i += 1
        else:
            # Any other flag (including conflicting flags) falls through to full argparse validation
            return None

    if dial is None or dial not in PLAN_METADATA:
        _log_err(f"error: invalid --set-plan dial {dial!r}; expected one of {VALID_PLANS}")
        return 2

    try:
        payload = fast_set_plan(repo_root=repo_root, new_plan=dial, dry_run=dry_run)
    except Exception as exc:
        _log_err(f"fatal error: {exc}")
        return 1

    sys.stdout.write(json.dumps(payload, indent=2 if pretty else None) + "\n")
    return 0
