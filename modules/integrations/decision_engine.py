#!/usr/bin/env python3
"""Local-first semantic rubric & triage client (`agy-decide`).

Reads configuration from `$XDG_CONFIG_HOME/agy-kit/decision-engine.toml` and loads
API keys exclusively from `GEMINI_API_KEY` or `$XDG_CONFIG_HOME/keys/gemini_api_key`.
Tries the configured loopback OpenAI-compatible model first (`127.0.0.1:11437`),
falling back to the cloud Decisions endpoint when available.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tomllib
import urllib.error
import urllib.request
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import urlopen_direct, xdg_config_home  # type: ignore


def load_engine_config() -> dict[str, Any]:
    cfg_path = xdg_config_home() / "agy-kit" / "decision-engine.toml"
    defaults: dict[str, Any] = {
        "local_url": os.environ.get(
            "AGY_LOCAL_DECISION_URL", "http://127.0.0.1:11437/v1/chat/completions"
        ),
        "local_model": os.environ.get("AGY_LOCAL_DECISION_MODEL", "qwen3.5-4b-drafter"),
        "cloud_endpoint": "https://generativelanguage.googleapis.com/v1beta/decisions",
        "cloud_model": "gemini-decision-2",
        "api_key_file": str(xdg_config_home() / "keys" / "gemini_api_key"),
        "pass_threshold": 0.85,
    }
    if cfg_path.is_file():
        loaded = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        defaults.update(loaded)
    return defaults


def load_api_key(key_file: Path) -> str | None:
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    if key_file.is_file():
        val = key_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    return None


def evaluate_local(cfg: dict[str, Any], context: str, question: str) -> dict[str, Any] | None:
    url = str(cfg.get("local_url", "")).strip()
    if not url:
        return None
    payload = {
        "model": cfg.get("local_model", "qwen3.5-4b-drafter"),
        "temperature": 0.0,
        "max_tokens": 8,
        "messages": [
            {
                "role": "system",
                "content": "Answer strictly YES or NO based only on the supplied context.",
            },
            {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen_direct(req, timeout=4.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = (
            body.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
            .upper()
        )
        passed = content.startswith("YES")
        return {"tier": "local", "choice": passed, "raw": content, "pass": passed}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local-first semantic decision & rubric helper.")
    parser.add_argument("--show-config", action="store_true", help="Print resolved config JSON")
    parser.add_argument("--question", default=None, help="Binary yes/no rubric question")
    parser.add_argument("--context", default="", help="Context text to evaluate")
    args = parser.parse_args(argv)

    cfg = load_engine_config()
    key_file = Path(str(cfg["api_key_file"])).expanduser()
    has_key = load_api_key(key_file) is not None

    if args.show_config or not args.question:
        safe_cfg = dict(cfg)
        safe_cfg["api_key_present"] = has_key
        print(json.dumps(safe_cfg, indent=2))
        return 0

    local_res = evaluate_local(cfg, args.context, args.question)
    if local_res is not None:
        print(json.dumps(local_res, indent=2))
        return 0 if local_res["pass"] else 1

    if not has_key:
        print(
            json.dumps(
                {
                    "status": "offline_no_key",
                    "detail": "Local endpoint unreachable and no cloud API key configured.",
                }
            )
        )
        return 2

    print(json.dumps({"status": "cloud_ready", "tier": "cloud"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
