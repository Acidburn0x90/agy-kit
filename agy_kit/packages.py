"""Multi-distro Linux package manager adapters (Arch pacman/yay, Debian/Ubuntu apt, Fedora dnf)."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Callable

sys.dont_write_bytecode = True

from agy_kit.config import ResolvedConfig


@dataclass(frozen=True)
class PackagePlan:
    manager: str | None
    distro_id: str
    packages: tuple[str, ...]
    command: tuple[str, ...]
    action: str  # "dry-run" | "skipped" | "installed" | "unavailable"
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "manager": self.manager,
            "distro_id": self.distro_id,
            "packages": list(self.packages),
            "command": list(self.command),
            "action": self.action,
            "reason": self.reason,
        }


def parse_os_release(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def detect_package_manager(
    *,
    os_release_path: Path = Path("/etc/os-release"),
    which_fn: Callable[[str], str | None] = shutil.which,
) -> tuple[str | None, str]:
    info: dict[str, str] = {}
    if os_release_path.is_file():
        try:
            info = parse_os_release(os_release_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            info = {}
    distro_id = info.get("ID", "unknown").lower()
    id_like = info.get("ID_LIKE", "").lower().split()
    tokens = {distro_id, *id_like}

    if tokens & {"arch", "manjaro", "endeavouros", "cachyos"}:
        if which_fn("yay"):
            return "yay", distro_id
        if which_fn("pacman"):
            return "pacman", distro_id
    if tokens & {"debian", "ubuntu", "linuxmint", "pop"}:
        if which_fn("apt-get"):
            return "apt-get", distro_id
        if which_fn("apt"):
            return "apt", distro_id
    if tokens & {"fedora", "rhel", "centos", "rocky", "almalinux"}:
        if which_fn("dnf"):
            return "dnf", distro_id

    # Fallback probe by binary presence when /etc/os-release is minimal/containerized
    for candidate in ("pacman", "apt-get", "apt", "dnf", "yay"):
        if which_fn(candidate):
            return candidate, distro_id
    return None, distro_id


def build_install_command(
    manager: str,
    packages: tuple[str, ...],
    *,
    is_root: bool,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> tuple[str, ...]:
    if not packages:
        return ()
    if manager == "yay":
        # yay handles privilege escalation internally and must not run as root
        return ("yay", "-S", "--needed", "--noconfirm", *packages)

    priv_prefix: tuple[str, ...] = ()
    if not is_root:
        if which_fn("pkexec"):
            priv_prefix = ("pkexec",)
        elif which_fn("sudo"):
            priv_prefix = ("sudo",)

    if manager == "pacman":
        return (*priv_prefix, "pacman", "-S", "--needed", "--noconfirm", *packages)
    if manager in ("apt-get", "apt"):
        return (*priv_prefix, manager, "install", "-y", *packages)
    if manager == "dnf":
        return (*priv_prefix, "dnf", "install", "-y", *packages)
    return ()


def resolve_and_apply_packages(
    cfg: ResolvedConfig,
    *,
    dry_run: bool = False,
    os_release_path: Path = Path("/etc/os-release"),
    which_fn: Callable[[str], str | None] = shutil.which,
    euid: int | None = None,
) -> PackagePlan:
    manager, distro_id = detect_package_manager(
        os_release_path=os_release_path,
        which_fn=which_fn,
    )
    if manager is None:
        return PackagePlan(
            manager=None,
            distro_id=distro_id,
            packages=(),
            command=(),
            action="unavailable",
            reason="No supported package manager (pacman/yay/apt/dnf) found; skipping package phase.",
        )

    if manager in ("pacman", "yay"):
        pkgs = cfg.packages_arch
    elif manager in ("apt-get", "apt"):
        pkgs = cfg.packages_apt
    else:
        pkgs = cfg.packages_dnf

    uid = os.geteuid() if euid is None else euid
    cmd = build_install_command(manager, pkgs, is_root=(uid == 0), which_fn=which_fn)

    if dry_run:
        return PackagePlan(
            manager=manager,
            distro_id=distro_id,
            packages=pkgs,
            command=cmd,
            action="dry-run",
            reason="Dry-run mode active; package manager command previewed only.",
        )

    if not cfg.install_packages:
        return PackagePlan(
            manager=manager,
            distro_id=distro_id,
            packages=pkgs,
            command=cmd,
            action="skipped",
            reason="User-space install default (pass --install-packages to invoke system package manager).",
        )

    if uid != 0 and manager != "yay" and not (which_fn("pkexec") or which_fn("sudo")):
        return PackagePlan(
            manager=manager,
            distro_id=distro_id,
            packages=pkgs,
            command=cmd,
            action="skipped",
            reason="Non-root session without privilege helper; skipping system package installation.",
        )

    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Package manager {manager} exited with status {proc.returncode}: {' '.join(cmd)}"
        )
    return PackagePlan(
        manager=manager,
        distro_id=distro_id,
        packages=pkgs,
        command=cmd,
        action="installed",
        reason=f"Installed/verified {len(pkgs)} package(s) via {manager}.",
    )
