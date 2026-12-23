"""ResQNetMatcher runtime adapter (SigLIP image-claim consistency).

Loaded in-process only when MATCHER_CKPT_PATH points at an exported checkpoint and the ML
dependencies (torch, transformers) are installed. Otherwise `get()` returns None and the
verification pipeline falls back to Gemini. Thresholds are versioned in
ml/matcher/thresholds.json (written by `python -m ml.matcher.calibrate`).
"""
import json
import logging
import os
import sys
import time

from config import Config

log = logging.getLogger(__name__)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_THRESHOLDS = {"version": "uncalibrated-default", "tau_lo": 0.35, "tau_hi": 0.65, "temperature": 1.0}

_state = {"tried": False, "runtime": None, "reason": "not loaded", "load_ms": None}


def thresholds():
    path = Config.MATCHER_THRESHOLDS_PATH
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return {**DEFAULT_THRESHOLDS, **data}
    except (OSError, ValueError):
        return dict(DEFAULT_THRESHOLDS)


def decide(prob, th=None):
    th = th or thresholds()
    if prob >= th["tau_hi"]:
        return "match"
    if prob <= th["tau_lo"]:
        return "mismatch"
    return "abstain"


def get():
    if _state["tried"]:
        return _state["runtime"]
    _state["tried"] = True
    ckpt = Config.MATCHER_CKPT_PATH
    if not ckpt:
        _state["reason"] = "MATCHER_CKPT_PATH not set"
        return None
    if not os.path.exists(ckpt):
        _state["reason"] = f"checkpoint not found: {ckpt}"
        return None
    try:
        if REPO_ROOT not in sys.path:
            sys.path.insert(0, REPO_ROOT)
        from ml.matcher.inference import MatcherRuntime

        started = time.monotonic()
        _state["runtime"] = MatcherRuntime.load(ckpt, temperature=thresholds()["temperature"])
        _state["load_ms"] = int((time.monotonic() - started) * 1000)
        _state["reason"] = "loaded"
        log.info("matcher loaded from %s", ckpt)
    except Exception as exc:  # missing torch/transformers or bad checkpoint
        _state["reason"] = f"load failed: {exc}"
        log.warning("matcher unavailable: %s", exc)
    return _state["runtime"]


def score(image_path, claims):
    """Mean calibrated probability over claims. Raises if the matcher is unavailable."""
    rt = get()
    if rt is None:
        raise RuntimeError(_state["reason"])
    probs = rt.score(image_path, claims)
    return sum(probs) / len(probs), probs


def status():
    get()  # attempt the load once so the reason is meaningful
    th = thresholds()
    return {
        "available": _state["runtime"] is not None,
        "reason": _state["reason"],
        "checkpoint": os.path.basename(Config.MATCHER_CKPT_PATH) if Config.MATCHER_CKPT_PATH else None,
        "model_version": getattr(_state["runtime"], "version", None),
        "threshold_version": th["version"],
        "tau_lo": th["tau_lo"],
        "tau_hi": th["tau_hi"],
        "load_ms": _state["load_ms"],
        "primary": Config.VERIFICATION_PRIMARY,
    }


def reset():
    _state.update({"tried": False, "runtime": None, "reason": "not loaded", "load_ms": None})
