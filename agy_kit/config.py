"""XDG Base Directory resolution, TOML configuration loader, and profile inheritance."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
from typing import Any

sys.dont_write_bytecode = True

from agy_kit.plan_fast import DEFAULT_PLAN, PLAN_METADATA, VALID_PLANS

VALID_PROFILES = ("minimal", "core", "research", "full")
VALID_LINK_STRATEGIES = ("symlink", "copy")
VALID_TARGETS = ("agy", "opencode", "both")
DEFAULT_TARGET = "agy"
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


@dataclass(frozen=True)
class XdgEnv:
    home: Path
    config_home: Path
    data_home: Path
    state_home: Path
    cache_home: Path
    bin_home: Path
    runtime_dir: Path

    @classmethod
    def from_environ(cls, env: dict[str, str] | None = None) -> "XdgEnv":
        src = env if env is not None else dict(os.environ)
        raw_home = src.get("HOME", "").strip()
        home = Path(raw_home) if raw_home else Path.home()
        if not home.is_absolute():
            raise ValueError(f"HOME must be an absolute path, got: {home}")

        def _xdg(key: str, default_rel: str) -> Path:
            val = src.get(key, "").strip()
            if val and os.path.isabs(val):
                return Path(val)
            return home / default_rel

        config_home = _xdg("XDG_CONFIG_HOME", ".config")
        data_home = _xdg("XDG_DATA_HOME", ".local/share")
        state_home = _xdg("XDG_STATE_HOME", ".local/state")
        cache_home = _xdg("XDG_CACHE_HOME", ".cache")
        bin_home = _xdg("XDG_BIN_HOME", ".local/bin")
        raw_rt = src.get("XDG_RUNTIME_DIR", "").strip()
        runtime_dir = (
            Path(raw_rt)
            if raw_rt and os.path.isabs(raw_rt)
            else Path(tempfile.gettempdir()) / f"agy-runtime-{os.getuid()}"
        )
        return cls(
            home=home,
            config_home=config_home,
            data_home=data_home,
            state_home=state_home,
            cache_home=cache_home,
            bin_home=bin_home,
            runtime_dir=runtime_dir,
        )

    def mapping(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config_home),
            "XDG_DATA_HOME": str(self.data_home),
            "XDG_STATE_HOME": str(self.state_home),
            "XDG_CACHE_HOME": str(self.cache_home),
            "XDG_BIN_HOME": str(self.bin_home),
            "XDG_RUNTIME_DIR": str(self.runtime_dir),
        }

    def expand_str(self, template: str, extra: dict[str, str] | None = None) -> str:
        table = self.mapping()
        if extra:
            table.update(extra)

        def _repl(match: re.Match[str]) -> str:
            key = match.group(1) or match.group(2) or ""
            return table.get(key, match.group(0))

        out = _VAR_RE.sub(_repl, template)
        if out.startswith("~/"):
            out = f"{self.home}/{out[2:]}"
        return out

    def expand_path(self, template: str, extra: dict[str, str] | None = None) -> Path:
        return Path(self.expand_str(template, extra=extra))


@dataclass
class ResolvedConfig:
    repo_root: Path
    xdg: XdgEnv
    profile: str
    plan: str
    target: str
    link_strategy: str
    link_opencode_agents: bool
    install_packages: bool
    agy_config_dir: Path
    kit_config_dir: Path
    kit_data_dir: Path
    kit_state_dir: Path
    gemini_config_dir: Path
    opencode_config_dir: Path
    atlas_dir: Path
    keys_dir: Path
    systemd_user_dir: Path
    modules: tuple[str, ...]
    packages_arch: tuple[str, ...]
    packages_apt: tuple[str, ...]
    packages_dnf: tuple[str, ...]
    integrations: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def manifest_path(self) -> Path:
        return self.kit_state_dir / "manifest.json"

    @property
    def backup_dir(self) -> Path:
        return self.kit_state_dir / "backups"

    @property
    def plan_path(self) -> Path:
        return self.kit_config_dir / "plan.json"

    @property
    def cargo_cache_dir(self) -> Path:
        return self.xdg.cache_home / "agy-kit" / "cargo-target"

    def template_vars(self) -> dict[str, str]:
        base = self.xdg.mapping()
        pmeta = PLAN_METADATA[self.plan]
        base.update(
            {
                "AGY_CONFIG_DIR": str(self.agy_config_dir),
                "AGY_KIT_CONFIG_DIR": str(self.kit_config_dir),
                "AGY_KIT_DATA_DIR": str(self.kit_data_dir),
                "AGY_KIT_STATE_DIR": str(self.kit_state_dir),
                "AGY_PLAN_FILE": str(self.plan_path),
                "GEMINI_CONFIG_DIR": str(self.gemini_config_dir),
                "OPENCODE_CONFIG_DIR": str(self.opencode_config_dir),
                "ATLAS_DIR": str(self.atlas_dir),
                "KEYS_DIR": str(self.keys_dir),
                "SYSTEMD_USER_DIR": str(self.systemd_user_dir),
                "PROFILE": self.profile,
                "PLAN": self.plan,
                "PLAN_LABEL": str(pmeta["label"]),
                "PLAN_D2_FLOOR": str(pmeta["d2_floor"]),
                "PLAN_ORCHESTRATOR_ALLOWED": "true" if pmeta["orchestrator_allowed"] else "false",
                "PLAN_ROUTING_SUMMARY": str(pmeta["summary"]),
                "TARGET": self.target,
            }
        )
        de = self.integrations.get("decision_engine", {})
        base["DECISION_LOCAL_URL"] = str(
            de.get("local_url", "http://127.0.0.1:11437/v1/chat/completions")
        )
        base["DECISION_LOCAL_MODEL"] = str(de.get("local_model", "qwen3.5-4b-drafter"))
        base["DECISION_CLOUD_ENDPOINT"] = str(
            de.get("cloud_endpoint", "https://generativelanguage.googleapis.com/v1beta/decisions")
        )
        base["DECISION_CLOUD_MODEL"] = str(de.get("cloud_model", "gemini-decision-2"))
        base["DECISION_API_KEY_FILE"] = self.xdg.expand_str(
            str(de.get("api_key_file", "$XDG_CONFIG_HOME/keys/gemini_api_key"))
        )
        base["DECISION_PASS_THRESHOLD"] = str(de.get("pass_threshold", 0.85))

        ntfy = self.integrations.get("ntfy", {})
        base["NTFY_ENABLED"] = "true" if ntfy.get("enabled", False) else "false"
        base["NTFY_SERVER_URL"] = str(ntfy.get("server_url", "https://ntfy.example.invalid"))
        base["NTFY_TOPIC"] = str(ntfy.get("topic", "agy-alerts"))
        base["NTFY_TOKEN_FILE"] = self.xdg.expand_str(
            str(ntfy.get("token_file", "$XDG_CONFIG_HOME/keys/ntfy_token"))
        )
        return base


def _resolve_profile_chain(
    profiles_cfg: dict[str, Any], target_profile: str
) -> tuple[list[str], list[str], list[str], list[str]]:
    if target_profile not in VALID_PROFILES:
        raise ValueError(f"Unknown profile {target_profile!r}; expected one of {VALID_PROFILES}")
    if target_profile not in profiles_cfg:
        raise ValueError(f"Profile {target_profile!r} missing from configuration TOML")

    chain: list[str] = []
    seen: set[str] = set()
    curr: str | None = target_profile
    while curr:
        if curr in seen:
            raise ValueError(f"Cycle detected in profile inheritance at {curr!r}")
        seen.add(curr)
        chain.append(curr)
        p_node = profiles_cfg.get(curr)
        if not isinstance(p_node, dict):
            raise ValueError(f"Invalid profile table for {curr!r}")
        parent = p_node.get("extends")
        curr = str(parent).strip() if parent else None

    chain.reverse()
    modules: list[str] = []
    pkg_arch: list[str] = []
    pkg_apt: list[str] = []
    pkg_dnf: list[str] = []

    def _extend_unique(dst: list[str], items: Any) -> None:
        if isinstance(items, list):
            for item in items:
                s = str(item).strip()
                if s and s not in dst:
                    dst.append(s)

    for pname in chain:
        node = profiles_cfg[pname]
        _extend_unique(modules, node.get("modules", []))
        _extend_unique(pkg_arch, node.get("packages_arch", []))
        _extend_unique(pkg_apt, node.get("packages_apt", []))
        _extend_unique(pkg_dnf, node.get("packages_dnf", []))

    return modules, pkg_arch, pkg_apt, pkg_dnf


def load_config(
    repo_root: Path,
    *,
    config_path: Path | None = None,
    profile_override: str | None = None,
    plan_override: str | None = None,
    target_override: str | None = None,
    link_strategy_override: str | None = None,
    install_packages_override: bool | None = None,
    env: dict[str, str] | None = None,
) -> ResolvedConfig:
    xdg = XdgEnv.from_environ(env)
    example_toml = repo_root / "agy-kit.example.toml"
    local_toml = repo_root / "agy-kit.toml"

    chosen_toml = config_path if config_path is not None else (
        local_toml if local_toml.is_file() else example_toml
    )
    if not chosen_toml.is_file():
        raise FileNotFoundError(f"Configuration file not found: {chosen_toml}")

    raw = tomllib.loads(chosen_toml.read_text(encoding="utf-8"))
    general = raw.get("general", {}) if isinstance(raw.get("general"), dict) else {}
    paths = raw.get("paths", {}) if isinstance(raw.get("paths"), dict) else {}
    profiles_cfg = raw.get("profiles", {}) if isinstance(raw.get("profiles"), dict) else {}
    integrations = raw.get("integrations", {}) if isinstance(raw.get("integrations"), dict) else {}

    profile = (profile_override or str(general.get("default_profile", "core"))).strip()
    plan = (plan_override or str(general.get("plan", DEFAULT_PLAN))).strip()
    if plan not in PLAN_METADATA:
        raise ValueError(f"Unknown plan dial {plan!r}; expected one of {VALID_PLANS}")
    target = (target_override or str(general.get("target", DEFAULT_TARGET))).strip()
    if target not in VALID_TARGETS:
        raise ValueError(f"Invalid target {target!r}; expected one of {VALID_TARGETS}")

    link_strategy = (
        link_strategy_override or str(general.get("link_strategy", "symlink"))
    ).strip()
    if link_strategy not in VALID_LINK_STRATEGIES:
        raise ValueError(
            f"Invalid link_strategy {link_strategy!r}; expected one of {VALID_LINK_STRATEGIES}"
        )

    link_opencode = bool(general.get("link_opencode_agents", True))
    install_packages = (
        install_packages_override
        if install_packages_override is not None
        else bool(general.get("install_packages", False))
    )

    modules, pkg_arch, pkg_apt, pkg_dnf = _resolve_profile_chain(profiles_cfg, profile)

    def _p(key: str, default_tmpl: str) -> Path:
        return xdg.expand_path(str(paths.get(key, default_tmpl)))

    return ResolvedConfig(
        repo_root=repo_root.resolve(),
        xdg=xdg,
        profile=profile,
        plan=plan,
        target=target,
        link_strategy=link_strategy,
        link_opencode_agents=link_opencode,
        install_packages=install_packages,
        agy_config_dir=_p("agy_config_dir", "$XDG_CONFIG_HOME/agy"),
        kit_config_dir=_p("kit_config_dir", "$XDG_CONFIG_HOME/agy-kit"),
        kit_data_dir=_p("kit_data_dir", "$XDG_DATA_HOME/agy-kit"),
        kit_state_dir=_p("kit_state_dir", "$XDG_STATE_HOME/agy-kit"),
        gemini_config_dir=_p("gemini_config_dir", "$HOME/.gemini/config"),
        opencode_config_dir=_p("opencode_config_dir", "$XDG_CONFIG_HOME/opencode"),
        atlas_dir=_p("atlas_dir", "$XDG_DATA_HOME/atlas"),
        keys_dir=_p("keys_dir", "$XDG_CONFIG_HOME/keys"),
        systemd_user_dir=_p("systemd_user_dir", "$XDG_CONFIG_HOME/systemd/user"),
        modules=tuple(modules),
        packages_arch=tuple(pkg_arch),
        packages_apt=tuple(pkg_apt),
        packages_dnf=tuple(pkg_dnf),
        integrations=integrations,
    )
