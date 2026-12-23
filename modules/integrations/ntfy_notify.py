#!/usr/bin/env python3
"""Optional secret-gated ntfy notification helper (`agy-notify`).

Reads endpoint/topic from `$XDG_CONFIG_HOME/agy-kit/ntfy.toml` (or `AGY_NTFY_URL` /
`AGY_NTFY_TOPIC`) and bearer token strictly from `AGY_NTFY_TOKEN` or a `0600` file
at `token_file`. Gracefully skips when disabled.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import tomllib
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import xdg_config_home  # type: ignore


def load_ntfy_config() -> dict[str, object]:
    cfg_path = xdg_config_home() / "agy-kit" / "ntfy.toml"
    cfg: dict[str, object] = {
        "enabled": False,
        "server_url": "https://ntfy.example.invalid",
        "topic": "agy-alerts",
        "token_file": str(xdg_config_home() / "keys" / "ntfy_token"),
    }
    if cfg_path.is_file():
        cfg.update(tomllib.loads(cfg_path.read_text(encoding="utf-8")))
    if os.environ.get("AGY_NTFY_URL"):
        cfg["server_url"] = os.environ["AGY_NTFY_URL"].strip()
        cfg["enabled"] = True
    if os.environ.get("AGY_NTFY_TOPIC"):
        cfg["topic"] = os.environ["AGY_NTFY_TOPIC"].strip()
    if os.environ.get("AGY_NTFY_TOKEN_FILE"):
        cfg["token_file"] = os.environ["AGY_NTFY_TOKEN_FILE"].strip()
    return cfg


def load_bearer_token(token_file: Path) -> str | None:
    env_tok = os.environ.get("AGY_NTFY_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if not token_file.is_file():
        return None
    mode = stat.S_IMODE(os.lstat(token_file).st_mode)
    if mode & 0o077:
        raise PermissionError(f"Refusing world/group-readable token file {token_file} ({oct(mode)}); chmod 600 required.")
    val = token_file.read_text(encoding="utf-8").strip()
    return val or None


def build_request(
    *,
    server_url: str,
    topic: str,
    message: str,
    token: str | None,
    title: str | None,
    urgent: bool,
) -> urllib.request.Request:
    clean_topic = topic.strip().strip("/")
    if not clean_topic or "/" in clean_topic:
        raise ValueError(f"Invalid ntfy topic: {topic!r}")
    url = f"{server_url.rstrip('/')}/{urllib.parse.quote(clean_topic, safe='')}"
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Unsupported ntfy URL scheme: {url!r}")
    headers: dict[str, str] = {"Content-Type": "text/plain; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if title:
        headers["Title"] = title
    if urgent:
        headers["Priority"] = "5"
    return urllib.request.Request(url, data=message.encode("utf-8"), headers=headers, method="POST")  # noqa: S310 - scheme validated above


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send optional secret-gated ntfy alert.")
    parser.add_argument("message", nargs="?", default="")
    parser.add_argument("--title", default="AGY Alert")
    parser.add_argument("--urgent", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    cfg = load_ntfy_config()
    if not cfg.get("enabled") and not args.dry_run:
        print(json.dumps({"status": "disabled", "reason": "ntfy disabled in ntfy.toml"}))
        return 0

    token = load_bearer_token(Path(str(cfg["token_file"])).expanduser())
    req = build_request(
        server_url=str(cfg["server_url"]),
        topic=str(cfg["topic"]),
        message=args.message or "ping",
        token=token,
        title=args.title,
        urgent=args.urgent,
    )
    if args.dry_run:
        print(
            json.dumps(
                {
                    "status": "dry-run",
                    "url": req.full_url,
                    "authenticated": token is not None,
                    "urgent": args.urgent,
                }
            )
        )
        return 0

    with urllib.request.urlopen(req, timeout=10.0) as resp:  # noqa: S310 - scheme validated in build_request
        print(json.dumps({"status": "sent", "http_status": resp.status}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
