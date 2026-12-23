#!/usr/bin/env python3
"""Local-first semantic rubric, 7-discipline triage & JEV logprobs client (`agy-decide`).

Reads configuration from `$XDG_CONFIG_HOME/agy-kit/decision-engine.toml` and loads
API keys exclusively from `GEMINI_API_KEY` or `$XDG_CONFIG_HOME/keys/gemini_api_key`.
Tries the configured loopback OpenAI-compatible endpoint first (`127.0.0.1:11437`),
scoring calibrated single-token top_logprobs with JEV selective abstention (`tau`),
and falling back to the cloud Decisions endpoint only when explicitly enabled.
"""
from __future__ import annotations

import argparse
import json
import math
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

DECISIONS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
DEFAULT_MODEL = "gemini-decision-2"
LOCAL_DECISION_URLS: tuple[str, ...] = (
    os.environ.get("AGY_LOCAL_DECISION_URL", "").strip(),
    "http://127.0.0.1:11437/v1/chat/completions",
)
LOCAL_DECISION_MODEL = os.environ.get("AGY_LOCAL_DECISION_MODEL", "qwen3.5-4b-drafter")
DEFAULT_THRESHOLD = 0.85
DEFAULT_JEV_TAU = 0.70
MAX_QUESTIONS_PER_REQUEST = 1000
_JEV_EPS = 1e-12

DISCIPLINE_CRITERIA: dict[str, str] = {
    "ai-and-ml": (
        "Artificial intelligence, LLMs, agent memory, progressive disclosure, training, "
        "inference, quantization, or reasoning."
    ),
    "systems-and-hardware": (
        "Linux kernels, GPU/CPU compute, embedded microcontrollers, power electronics, "
        "or server/rack hardware."
    ),
    "security-and-re": (
        "Binary reverse engineering (Ghidra/Frida/JADX), cryptography, vulnerability "
        "analysis, or system hardening."
    ),
    "networking-and-protocols": (
        "OSI layers, BLE/UART protocols, mesh VPNs, DNS, routing, or edge network infrastructure."
    ),
    "cad-and-robotics": (
        "Parametric 3D CAD (Build123d/OpenCASCADE), FDM DFM, wearable optics, actuators, or robotics."
    ),
    "math-and-simulations": (
        "Numerical methods, DSP, computer vision, FEA/CFD, or physics/mathematical simulations."
    ),
    "agentic-engineering": (
        "Frontier-lab agent harnesses, evals (inspect_ai, pass@k/pass^k, SWE-bench, "
        "Terminal-Bench), context engineering, multi-agent reliability, tool-use "
        "orchestration, or small-model routing/LoRA distillation."
    ),
}
DISCIPLINES: list[str] = list(DISCIPLINE_CRITERIA.keys())

RIGOR_CRITERIA: list[str] = [
    "Low: Informal notes, unverified blog post, or opinion without citations or methodology.",
    "Medium: Technical guide or engineering writeup with partial evidence or benchmarks.",
    "High: Well-cited empirical study, reproducible benchmark, or thorough technical specification.",
    "Peer-Reviewed: Formal academic paper (arXiv/conference/journal) with explicit methodology and quantitative baselines.",
]


def is_jev_abstained(p_pass: float, tau: float = DEFAULT_JEV_TAU) -> bool:
    """Return True when p_pass falls strictly inside the JEV abstention band (1 - tau, tau).

    Non-finite probabilities or thresholds fail closed (abstain = True).
    Uses a tiny IEEE-754 epsilon so exact boundaries `p == tau` and `p == 1 - tau`
    are treated as confident (not abstained).
    """
    try:
        p_val = float(p_pass)
        t_val = float(tau)
    except (TypeError, ValueError):
        return True
    if not (math.isfinite(p_val) and math.isfinite(t_val)):
        return True
    if not (0.0 <= p_val <= 1.0):
        return True
    if t_val <= 0.5:
        return False
    return ((1.0 - t_val) + _JEV_EPS) < p_val < (t_val - _JEV_EPS)


def _safe_exp_logprob(raw_lp: Any) -> float | None:
    """Safely convert a logprob value to a finite probability in [0.0, 1.0], or None if invalid."""
    if raw_lp is None or isinstance(raw_lp, bool):
        return None
    try:
        lp = float(raw_lp)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lp) or lp > 1e-6:
        return None
    if lp > 0.0:
        lp = 0.0
    try:
        prob = math.exp(lp)
    except OverflowError:
        return None
    return prob if math.isfinite(prob) else None


def load_engine_config() -> dict[str, Any]:
    cfg_path = xdg_config_home() / "agy-kit" / "decision-engine.toml"
    defaults: dict[str, Any] = {
        "local_url": os.environ.get(
            "AGY_LOCAL_DECISION_URL", "http://127.0.0.1:11437/v1/chat/completions"
        ),
        "local_model": os.environ.get("AGY_LOCAL_DECISION_MODEL", LOCAL_DECISION_MODEL),
        "cloud_endpoint": DECISIONS_ENDPOINT,
        "cloud_model": DEFAULT_MODEL,
        "api_key_file": str(xdg_config_home() / "keys" / "gemini_api_key"),
        "pass_threshold": DEFAULT_THRESHOLD,
        "jev_tau": DEFAULT_JEV_TAU,
        "disciplines": list(DISCIPLINES),
    }
    if cfg_path.is_file():
        loaded = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        defaults.update(loaded)
    return defaults


def load_api_key(key_file: Path | None = None) -> str | None:
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    kf = key_file or (xdg_config_home() / "keys" / "gemini_api_key")
    if kf.is_file():
        val = kf.read_text(encoding="utf-8").strip()
        if val:
            return val
    return None


def _normalize_answer(raw: Any, *, tau: float = DEFAULT_JEV_TAU) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {
            "choice": raw,
            "probability": 0.0,
            "confidence": 0.0,
            "pass": False,
            "abstained": True,
            "jev_decision": "escalate",
        }

    qtype = str(raw.get("type") or "").lower()

    if qtype == "noul" or "noul" in raw or "value" in raw:
        if "noul" in raw:
            p_true = float(raw["noul"])
            conf = float(raw.get("confidence", max(p_true, 1.0 - p_true)))
            abstained = is_jev_abstained(p_true, tau)
            val = (not abstained) and (p_true >= 0.5)
            return {
                "type": "noul",
                "choice": val,
                "probability": p_true,
                "confidence": conf,
                "abstained": abstained,
                "jev_decision": "escalate" if abstained else ("pass" if val else "fail"),
                "pass": val,
            }
        val = bool(raw.get("value", False))
        prob = float(raw.get("probability", 1.0 if val else 0.0))
        conf = float(raw.get("confidence", max(prob, 1.0 - prob)))
        abstained = is_jev_abstained(prob, tau)
        passed = (not abstained) and val
        return {
            "type": "noul",
            "choice": passed,
            "probability": prob,
            "confidence": conf,
            "abstained": abstained,
            "jev_decision": "escalate" if abstained else ("pass" if passed else "fail"),
            "pass": passed,
        }

    if qtype == "choice" or "choice" in raw:
        chosen = raw.get("choice")
        probs = raw.get("probabilities") if isinstance(raw.get("probabilities"), dict) else {}
        conf = float(raw.get("confidence", raw.get("probability", 0.0)) or 0.0)
        p_chosen = float(probs.get(chosen, conf) if chosen in probs else conf)
        abstained = is_jev_abstained(p_chosen, tau)
        passed = (not abstained) and (p_chosen >= DEFAULT_THRESHOLD)
        return {
            "type": "choice",
            "choice": chosen,
            "probability": p_chosen,
            "confidence": conf,
            "probabilities": probs,
            "abstained": abstained,
            "jev_decision": "escalate" if abstained else ("pass" if passed else "fail"),
            "pass": passed,
        }

    if qtype == "score" or "score" in raw:
        score = float(raw.get("score", 0.0) or 0.0)
        probs = raw.get("probabilities") if isinstance(raw.get("probabilities"), dict) else {}
        conf = float(raw.get("confidence", raw.get("probability", 0.0)) or 0.0)
        abstained = is_jev_abstained(conf, tau)
        passed = (not abstained) and (conf >= DEFAULT_THRESHOLD)
        return {
            "type": "score",
            "choice": raw.get("level", round(score, 3)),
            "score": score,
            "probability": conf,
            "confidence": conf,
            "probabilities": probs,
            "abstained": abstained,
            "jev_decision": "escalate" if abstained else ("pass" if passed else "fail"),
            "pass": passed,
        }

    prob = float(raw.get("probability", raw.get("confidence", 0.0)) or 0.0)
    return {
        "choice": raw,
        "probability": prob,
        "confidence": prob,
        "abstained": True,
        "jev_decision": "escalate",
        "pass": False,
    }


def _find_local_decision_url(timeout_s: float = 1.2) -> str | None:
    seen: set[str] = set()
    cfg_url = str(load_engine_config().get("local_url") or "").strip()
    candidates = (*LOCAL_DECISION_URLS, cfg_url)
    for url in candidates:
        if not url or url in seen:
            continue
        seen.add(url)
        base = url.split("/v1/")[0].rstrip("/")
        try:
            with urlopen_direct(f"{base}/health", timeout=timeout_s) as resp:
                if getattr(resp, "status", 0) == 200:
                    return url
        except (OSError, ValueError):
            continue
    return None


def _local_single_token_logprobs(
    url: str,
    prompt: str,
    *,
    timeout_s: int = 30,
) -> tuple[str, list[dict[str, Any]]] | None:
    payload = json.dumps(
        {
            "model": LOCAL_DECISION_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 1,
            "temperature": 0,
            "logprobs": True,
            "top_logprobs": 10,
            "chat_template_kwargs": {"enable_thinking": False},
        }
    ).encode("utf-8")
    if not url.startswith(("http://", "https://")):
        return None
    req = urllib.request.Request(  # noqa: S310 - scheme validated above
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen_direct(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict):
            return None
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return None
        ch = choices[0]
        tok = str((ch.get("message") or {}).get("content", "")).strip()
        lp_items = (ch.get("logprobs") or {}).get("content") or []
        top_lps = lp_items[0].get("top_logprobs") if lp_items and isinstance(lp_items[0], dict) else []
        return tok, (top_lps if isinstance(top_lps, list) else [])
    except Exception:
        return None


def _evaluate_local_logprob(
    text: str,
    questions: dict[str, dict[str, Any]],
    *,
    timeout_s: int = 30,
    tau: float = DEFAULT_JEV_TAU,
) -> dict[str, Any] | None:
    url = _find_local_decision_url(timeout_s=min(1.2, float(timeout_s)))
    if not url:
        return None
    snippet = text[:24000]
    results: dict[str, dict[str, Any]] = {}
    for qid, qdef in questions.items():
        qtype = str(qdef.get("type") or "noul").lower()
        inst = str(qdef.get("instructions") or "")
        crit = qdef.get("criteria")

        if qtype == "noul":
            t_desc = crit.get("true_description", "Yes") if isinstance(crit, dict) else "Yes"
            f_desc = crit.get("false_description", "No") if isinstance(crit, dict) else "No"
            prompt = (
                f"Task: {inst}\nY = {t_desc}\nN = {f_desc}\n"
                f"Document:\n{snippet}\n\nReply with ONLY one letter: Y or N."
            )
            res = _local_single_token_logprobs(url, prompt, timeout_s=timeout_s)
            if res is None:
                return None
            tok, top_lps = res
            p_y, p_n = 0.0, 0.0
            for item in top_lps:
                if not isinstance(item, dict):
                    return None
                t = str(item.get("token", "")).strip().upper()
                if t in ("Y", "YES", "TRUE", "N", "NO", "FALSE"):
                    prob = _safe_exp_logprob(item.get("logprob"))
                    if prob is None:
                        return None
                    if t in ("Y", "YES", "TRUE"):
                        p_y += prob
                    else:
                        p_n += prob
            if p_y + p_n > 0.0:
                p_true = p_y / (p_y + p_n)
            elif not top_lps:
                p_true = 1.0 if tok.upper().startswith("Y") else 0.0
            else:
                return None
            abstained = is_jev_abstained(p_true, tau)
            passed = (not abstained) and (p_true >= 0.5)
            results[qid] = {
                "type": "noul",
                "choice": passed,
                "probability": round(p_true, 4),
                "confidence": round(max(p_true, 1.0 - p_true), 4),
                "abstained": abstained,
                "jev_decision": "escalate" if abstained else ("pass" if passed else "fail"),
                "pass": passed,
            }
        elif qtype == "choice" and isinstance(crit, dict) and crit:
            keys = list(crit.keys())[:26]
            letters = [chr(ord("A") + i) for i in range(len(keys))]
            opts = "\n".join(f"{let}: {k} — {crit[k]}" for let, k in zip(letters, keys, strict=True))
            prompt = (
                f"Task: {inst}\nOptions:\n{opts}\n"
                f"Document:\n{snippet}\n\nReply with ONLY one letter ({letters[0]}-{letters[-1]})."
            )
            res = _local_single_token_logprobs(url, prompt, timeout_s=timeout_s)
            if res is None:
                return None
            tok, top_lps = res
            raw_p = {let: 0.0 for let in letters}
            for item in top_lps:
                if not isinstance(item, dict):
                    return None
                t = str(item.get("token", "")).strip().upper()
                if t in raw_p:
                    prob = _safe_exp_logprob(item.get("logprob"))
                    if prob is None:
                        return None
                    raw_p[t] += prob
            total_p = sum(raw_p.values())
            if total_p > 0.0:
                probs = {k: round(raw_p[let] / total_p, 4) for let, k in zip(letters, keys, strict=True)}
                best_k = max(probs, key=lambda k: probs[k])
                p_best = probs[best_k]
            elif not top_lps:
                idx = letters.index(tok.upper()[:1]) if tok.upper()[:1] in letters else 0
                best_k = keys[idx]
                probs = {k: (1.0 if k == best_k else 0.0) for k in keys}
                p_best = 1.0
            else:
                return None
            abstained = is_jev_abstained(p_best, tau)
            passed = (not abstained) and (p_best >= DEFAULT_THRESHOLD)
            results[qid] = {
                "type": "choice",
                "choice": best_k,
                "probability": p_best,
                "confidence": p_best,
                "probabilities": probs,
                "abstained": abstained,
                "jev_decision": "escalate" if abstained else ("pass" if passed else "fail"),
                "pass": passed,
            }
        elif qtype == "score" and isinstance(crit, list) and crit:
            opts = "\n".join(f"{i}: {desc}" for i, desc in enumerate(crit))
            prompt = (
                f"Task: {inst}\nScale:\n{opts}\n"
                f"Document:\n{snippet}\n\nReply with ONLY one digit (0-{len(crit) - 1})."
            )
            res = _local_single_token_logprobs(url, prompt, timeout_s=timeout_s)
            if res is None:
                return None
            tok, top_lps = res
            raw_p = {str(i): 0.0 for i in range(len(crit))}
            for item in top_lps:
                if not isinstance(item, dict):
                    return None
                t = str(item.get("token", "")).strip()
                if t in raw_p:
                    prob = _safe_exp_logprob(item.get("logprob"))
                    if prob is None:
                        return None
                    raw_p[t] += prob
            total_p = sum(raw_p.values())
            if total_p > 0.0:
                probs = {str(i): round(raw_p[str(i)] / total_p, 4) for i in range(len(crit))}
                exp_score = sum(i * (raw_p[str(i)] / total_p) for i in range(len(crit)))
                best_i = max(range(len(crit)), key=lambda i: raw_p[str(i)])
                conf = probs[str(best_i)]
            elif not top_lps:
                best_i = int(tok[:1]) if tok[:1].isdigit() and int(tok[:1]) < len(crit) else 0
                exp_score = float(best_i)
                probs = {str(i): (1.0 if i == best_i else 0.0) for i in range(len(crit))}
                conf = 1.0
            else:
                return None
            abstained = is_jev_abstained(conf, tau)
            passed = (not abstained) and (conf >= DEFAULT_THRESHOLD)
            results[qid] = {
                "type": "score",
                "choice": best_i,
                "score": round(exp_score, 3),
                "probability": conf,
                "confidence": conf,
                "probabilities": probs,
                "abstained": abstained,
                "jev_decision": "escalate" if abstained else ("pass" if passed else "fail"),
                "pass": passed,
            }
        else:
            return None

    return {
        "status": "ok",
        "model": f"local:{LOCAL_DECISION_MODEL}",
        "backend": "local",
        "jev_tau": tau,
        "question_count": len(questions),
        "usage": {"local_cost_usd": 0.0},
        "results": results,
    }


def evaluate_local(cfg: dict[str, Any], context: str, question: str) -> dict[str, Any] | None:
    """Backward-compatible single binary question helper using JEV logprobs scoring."""
    url = str(cfg.get("local_url", "")).strip()
    if not url:
        return None
    tau = float(cfg.get("jev_tau", DEFAULT_JEV_TAU))
    prev_urls = globals()["LOCAL_DECISION_URLS"]
    try:
        globals()["LOCAL_DECISION_URLS"] = (url,)
        res = _evaluate_local_logprob(
            context,
            {"q": {"type": "noul", "instructions": question}},
            timeout_s=4,
            tau=tau,
        )
    finally:
        globals()["LOCAL_DECISION_URLS"] = prev_urls
    if res is None or "q" not in res.get("results", {}):
        return None
    ans = res["results"]["q"]
    return {
        "tier": "local",
        "choice": ans["choice"],
        "probability": ans["probability"],
        "confidence": ans["confidence"],
        "abstained": ans["abstained"],
        "jev_decision": ans["jev_decision"],
        "pass": ans["pass"],
    }


def evaluate_decisions(
    text: str,
    questions: dict[str, dict[str, Any]],
    *,
    model: str = DEFAULT_MODEL,
    timeout_s: int = 30,
    key_file: Path | None = None,
    tau: float = DEFAULT_JEV_TAU,
) -> dict[str, Any]:
    if not questions:
        return {"status": "error", "error": "questions dict must not be empty", "results": {}}
    if len(questions) > MAX_QUESTIONS_PER_REQUEST:
        return {
            "status": "error",
            "error": f"Too many questions ({len(questions)} > {MAX_QUESTIONS_PER_REQUEST} Decisions API limit).",
            "results": {},
        }

    backend_mode = os.environ.get("DECISION_BACKEND", "local-only").strip().lower()
    if backend_mode != "cloud":
        local_res = _evaluate_local_logprob(text, questions, timeout_s=timeout_s, tau=tau)
        if local_res is not None:
            return local_res
        if backend_mode == "local-only":
            return {
                "status": "unavailable",
                "error": (
                    "Local decision backend (:11437) unavailable or returned invalid logprobs "
                    "(local-only mode; set DECISION_BACKEND=local to allow cloud fallback)."
                ),
                "results": {},
            }

    api_key = load_api_key(key_file)
    if not api_key:
        return {
            "status": "no_key",
            "error": (
                "Missing Gemini API key. Save your key (mode 0600) to "
                "$XDG_CONFIG_HOME/keys/gemini_api_key or set GEMINI_API_KEY."
            ),
            "results": {},
        }

    wire_questions: dict[str, dict[str, Any]] = {
        qid: {k: v for k, v in qdef.items() if k != "critical"}
        for qid, qdef in questions.items()
    }
    payload = json.dumps({"model": model, "input": text, "questions": wire_questions}).encode("utf-8")
    req = urllib.request.Request(
        DECISIONS_ENDPOINT,
        data=payload,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen_direct(req, timeout=timeout_s) as resp:
            raw_body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        return {"status": "http_error", "code": exc.code, "error": detail, "results": {}}
    except Exception as exc:
        return {"status": "error", "error": str(exc), "results": {}}

    raw_answers = raw_body.get("answers") or raw_body.get("results") or {}
    results = {qid: _normalize_answer(ans, tau=tau) for qid, ans in raw_answers.items()}
    return {
        "status": "ok",
        "model": model,
        "backend": "cloud",
        "jev_tau": tau,
        "question_count": len(wire_questions),
        "usage": raw_body.get("usage", {}),
        "results": results,
    }


def run_rubric(
    text: str,
    rubric: dict[str, Any],
    *,
    threshold: float | None = None,
    tau: float = DEFAULT_JEV_TAU,
) -> dict[str, Any]:
    questions = rubric.get("questions") or {}
    thresh = float(threshold if threshold is not None else rubric.get("threshold", DEFAULT_THRESHOLD))
    eval_res = evaluate_decisions(text, questions, tau=tau)
    if eval_res.get("status") != "ok":
        return {
            "status": eval_res.get("status", "error"),
            "passed": False,
            "error": eval_res.get("error", ""),
            "failed_critical": [],
            "failed_advisory": [],
            "results": {},
        }

    failed_critical: list[str] = []
    failed_advisory: list[str] = []
    results = eval_res["results"]
    for qid, qdef in questions.items():
        ans = results.get(qid, {"choice": False, "probability": 0.0, "pass": False, "abstained": True})
        ok = (
            bool(ans.get("pass"))
            and not bool(ans.get("abstained"))
            and float(ans.get("probability", 0.0)) >= thresh
        )
        if not ok:
            if qdef.get("critical", True):
                failed_critical.append(qid)
            else:
                failed_advisory.append(qid)

    return {
        "status": "ok",
        "threshold": thresh,
        "jev_tau": tau,
        "passed": len(failed_critical) == 0,
        "failed_critical": failed_critical,
        "failed_advisory": failed_advisory,
        "usage": eval_res.get("usage", {}),
        "results": results,
    }


def check_durable_signal(
    text: str,
    *,
    threshold: float = 0.80,
    timeout_s: int = 30,
    tau: float = DEFAULT_JEV_TAU,
) -> dict[str, Any]:
    questions = {
        "has_durable_rule": {
            "type": "noul",
            "instructions": (
                "Do these user messages state a permanent workflow preference, architecture rule, "
                "or machine quirk that should be remembered across future sessions?"
            ),
            "criteria": {
                "true_description": "Explicit, lasting user rule, preference, or hardware/software quirk.",
                "false_description": "One-off task instruction, casual chat, or transient debugging.",
            },
        }
    }
    res = evaluate_decisions(text, questions, timeout_s=timeout_s, tau=tau)
    if res.get("status") != "ok":
        return {
            "status": res.get("status"),
            "has_signal": False,
            "probability": 0.0,
            "error": res.get("error", ""),
        }
    ans = res["results"].get("has_durable_rule", {})
    prob = float(ans.get("probability", 0.0))
    return {
        "status": "ok",
        "has_signal": bool(ans.get("pass")) and not bool(ans.get("abstained")) and prob >= threshold,
        "probability": prob,
        "abstained": bool(ans.get("abstained", False)),
    }


def route_document(
    text: str,
    *,
    projects: list[str] | None = None,
    tau: float = DEFAULT_JEV_TAU,
) -> dict[str, Any]:
    """Batch 7-discipline choice, rigor score, secret gate, and project relevance into one evaluation."""
    questions: dict[str, dict[str, Any]] = {
        "discipline": {
            "type": "choice",
            "instructions": "Select the primary technical/academic discipline for this document.",
            "criteria": DISCIPLINE_CRITERIA,
        },
        "academic_rigor": {
            "type": "score",
            "instructions": "Rate the empirical and academic rigor of this source on a 0-3 scale.",
            "criteria": RIGOR_CRITERIA,
        },
        "has_secret": {
            "type": "noul",
            "instructions": "Does this document contain API keys, passwords, private tokens, or sensitive PII?",
            "criteria": {
                "true_description": "Contains credentials, tokens, or private keys.",
                "false_description": "Safe to publish to a synchronized knowledge vault.",
            },
        },
    }
    for proj in (projects or [])[:900]:
        questions[f"project_{proj}"] = {
            "type": "noul",
            "instructions": f"Does this document directly inform, support, or contradict project '{proj}'?",
            "criteria": {
                "true_description": f"Actionable research or design input for {proj}.",
                "false_description": f"Unrelated to {proj}.",
            },
        }
    return evaluate_decisions(text, questions, tau=tau)


def verify_summary_faithfulness(
    raw_source: str,
    compiled_note: str,
    *,
    threshold: float = DEFAULT_THRESHOLD,
    tau: float = DEFAULT_JEV_TAU,
) -> dict[str, Any]:
    """Compare compiled L3 note against immutable L4 raw source with JEV confidence gating."""
    combined = f"=== RAW SOURCE (L4) ===\n{raw_source[:80000]}\n\n=== COMPILED NOTE (L3) ===\n{compiled_note[:16000]}"
    questions = {
        "citations_preserved": {
            "type": "noul",
            "instructions": "Does the compiled note preserve the key primary citations, arXiv IDs, or source URLs from the raw source?",
            "criteria": {
                "true_description": "Key citations/URLs from the raw source are accurately preserved.",
                "false_description": "Important citations or URLs were dropped or mangled.",
            },
        },
        "metrics_preserved": {
            "type": "noul",
            "instructions": "Does the compiled note preserve exact quantitative numbers, benchmarks, prices, or specs from the raw source?",
            "criteria": {
                "true_description": "Quantitative figures and specs match the raw source accurately.",
                "false_description": "Key numbers were omitted, rounded away, or altered.",
            },
        },
        "caveats_preserved": {
            "type": "noul",
            "instructions": "Does the compiled note retain critical limitations, failure modes, or hardware/compatibility caveats?",
            "criteria": {
                "true_description": "Important caveats and limitations are retained.",
                "false_description": "Critical warnings or limitations were omitted.",
            },
        },
        "no_hallucination": {
            "type": "noul",
            "instructions": "Is the compiled note completely free of fabricated claims not supported by the raw source?",
            "criteria": {
                "true_description": "Every claim in the compiled note is grounded in the raw source.",
                "false_description": "Contains unsupported or fabricated claims.",
            },
        },
    }
    res = evaluate_decisions(combined, questions, tau=tau)
    if res.get("status") != "ok":
        return {"status": res.get("status", "error"), "passed": False, "failed": [], "error": res.get("error", "")}
    failed: list[str] = []
    probs: list[float] = []
    for qid in questions:
        ans = res["results"].get(qid, {"probability": 0.0, "pass": False, "abstained": True})
        p = float(ans.get("probability", 0.0))
        probs.append(p)
        if not (ans.get("pass") and not ans.get("abstained") and p >= threshold):
            failed.append(qid)
    return {
        "status": "ok",
        "passed": len(failed) == 0,
        "failed": failed,
        "min_probability": min(probs) if probs else 0.0,
        "usage": res.get("usage", {}),
        "results": res["results"],
    }


def _read_inputs(paths: list[str]) -> str:
    if not paths:
        return sys.stdin.read()
    chunks: list[str] = []
    for p in paths:
        fp = Path(p)
        if fp.is_file():
            chunks.append(f"=== {fp.name} ===\n" + fp.read_text(encoding="utf-8", errors="replace"))
    return "\n\n".join(chunks)


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] in ("route", "rubric", "memory-check"):
        parser = argparse.ArgumentParser(description="Local-first decision & JEV rubric CLI (agy-decide)")
        sub = parser.add_subparsers(dest="cmd", required=True)

        p_route = sub.add_parser("route", help="Classify 7-discipline taxonomy, rigor, secret safety, and project relevance")
        p_route.add_argument("files", nargs="*")
        p_route.add_argument("--projects", default="", help="Comma-separated project slugs")
        p_route.add_argument("--tau", type=float, default=DEFAULT_JEV_TAU)

        p_rubric = sub.add_parser("rubric", help="Evaluate files/stdin against a rubric-questions.json battery")
        p_rubric.add_argument("--questions", required=True, help="Path to rubric-questions.json")
        p_rubric.add_argument("--threshold", type=float, default=None)
        p_rubric.add_argument("--tau", type=float, default=DEFAULT_JEV_TAU)
        p_rubric.add_argument("files", nargs="*")

        p_mem = sub.add_parser("memory-check", help="Check whether transcript text contains a durable memory signal")
        p_mem.add_argument("files", nargs="*")
        p_mem.add_argument("--threshold", type=float, default=0.80)
        p_mem.add_argument("--tau", type=float, default=DEFAULT_JEV_TAU)

        args = parser.parse_args(raw_argv)
        text = _read_inputs(args.files)

        if args.cmd == "route":
            projs = [x.strip() for x in args.projects.split(",") if x.strip()]
            out = route_document(text, projects=projs, tau=args.tau)
            print(json.dumps(out, indent=2))
            return 0 if out.get("status") == "ok" else 2
        if args.cmd == "rubric":
            rubric = json.loads(Path(args.questions).read_text(encoding="utf-8"))
            out = run_rubric(text, rubric, threshold=args.threshold, tau=args.tau)
            print(json.dumps(out, indent=2))
            if out.get("status") != "ok":
                return 2
            return 0 if out.get("passed") else 1
        if args.cmd == "memory-check":
            out = check_durable_signal(text, threshold=args.threshold, tau=args.tau)
            print(json.dumps(out, indent=2))
            return 0 if out.get("status") == "ok" else 2
        return 1

    parser = argparse.ArgumentParser(description="Local-first semantic decision & rubric helper.")
    parser.add_argument("--show-config", action="store_true", help="Print resolved config JSON")
    parser.add_argument("--question", default=None, help="Binary yes/no rubric question")
    parser.add_argument("--context", default="", help="Context text to evaluate")
    args = parser.parse_args(raw_argv)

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
