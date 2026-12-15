"""Standalone measurement run for the process-isolation experiment.

Not a pytest file: `tests/experimental/test_process_isolated_tts.py` holds the pass/fail
assertions. This script exists to produce the numbers the investigation asked for -- latency,
resource usage, and a clean per-platform record of what actually happened -- as a single
runnable artifact, independent of pytest's own output buffering.

Usage (from the repo root, with the project's .venv312 interpreter):
    .venv312/Scripts/python.exe -m experiments.tts_process_isolation.run_experiment
"""

from __future__ import annotations

import concurrent.futures
import json
import multiprocessing
import platform
import statistics
import sys
import threading
import time
from pathlib import Path

from app.speech.audio import read_wav
from app.speech.contracts import SynthesizeRequest
from experiments.tts_process_isolation.process_isolated_tts import ProcessIsolatedPyttsx3TextToSpeech

SENTENCE = "the quick brown fox jumps over the lazy dog"
REPEATED_ITERATIONS = 60


def _driver_available() -> bool:
    try:
        import pyttsx3

        return pyttsx3.init() is not None
    except Exception:
        return False


def _native_callback_warning(stderr_text: str) -> bool:
    return (
        "Exception ignored on calling ctypes callback function" in stderr_text
        or "ReferenceError: weakly-referenced object no longer exists" in stderr_text
    )


def _measure_repeated(driver_available: bool) -> dict:
    if not driver_available:
        return {"skipped": True, "reason": "no host speech driver available"}

    provider = ProcessIsolatedPyttsx3TextToSpeech(factory_name="default", timeout_seconds=30.0)
    latencies: list[float] = []
    failures: list[str] = []
    warnings_seen: list[str] = []

    for i in range(REPEATED_ITERATIONS):
        started = time.monotonic()
        try:
            speech = provider.synthesize(SynthesizeRequest(text=SENTENCE))
        except Exception as exc:  # noqa: BLE001
            failures.append(f"iteration {i}: {type(exc).__name__}: {exc}")
            continue
        latencies.append(time.monotonic() - started)
        try:
            read_wav(speech.audio)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"iteration {i}: produced an unreadable WAV: {exc}")
        diagnostics = provider.last_diagnostics
        if diagnostics is not None and _native_callback_warning(diagnostics.stderr_text):
            warnings_seen.append(f"iteration {i}")

    return {
        "skipped": False,
        "iterations": REPEATED_ITERATIONS,
        "failures": failures,
        "native_callback_warnings": warnings_seen,
        "latency_seconds": {
            "min": min(latencies) if latencies else None,
            "max": max(latencies) if latencies else None,
            "mean": statistics.mean(latencies) if latencies else None,
            "median": statistics.median(latencies) if latencies else None,
            "stdev": statistics.stdev(latencies) if len(latencies) > 1 else None,
            "samples": len(latencies),
        },
    }


def _measure_concurrency() -> dict:
    provider = ProcessIsolatedPyttsx3TextToSpeech(factory_name="slow_valid", max_workers=2, timeout_seconds=10.0)

    peak_children = 0
    stop = threading.Event()

    def _poll_children() -> None:
        nonlocal peak_children
        while not stop.is_set():
            peak_children = max(peak_children, len(multiprocessing.active_children()))
            time.sleep(0.02)

    poller = threading.Thread(target=_poll_children, daemon=True)
    poller.start()
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(provider.synthesize, SynthesizeRequest(text=SENTENCE)) for _ in range(4)]
        for f in futures:
            f.result()
    elapsed = time.monotonic() - started
    stop.set()
    poller.join(timeout=1.0)

    return {
        "requests": 4,
        "max_workers": 2,
        "total_wall_seconds": elapsed,
        "observed_peak_concurrent_processes": peak_children,
    }


def _measure_failure_modes() -> dict:
    results = {}
    for name, factory in (("hang", "hang"), ("crash", "crash"), ("empty_wav", "empty_wav")):
        provider = ProcessIsolatedPyttsx3TextToSpeech(factory_name=factory, timeout_seconds=2.0)
        started = time.monotonic()
        outcome = None
        try:
            provider.synthesize(SynthesizeRequest(text=SENTENCE))
            outcome = "unexpectedly succeeded"
        except Exception as exc:  # noqa: BLE001
            outcome = f"{type(exc).__name__}: {exc}"
        elapsed = time.monotonic() - started
        diagnostics = provider.last_diagnostics
        results[name] = {
            "outcome": outcome,
            "elapsed_seconds": elapsed,
            "exit_code": diagnostics.exit_code if diagnostics else None,
            "timed_out": diagnostics.timed_out if diagnostics else None,
        }
    return results


def main() -> None:
    driver_available = _driver_available()
    report = {
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "python": platform.python_version(),
        },
        "driver_available": driver_available,
        "repeated_real_driver_synthesis": _measure_repeated(driver_available),
        "concurrency_limit": _measure_concurrency(),
        "failure_modes": _measure_failure_modes(),
    }

    out_path = Path(__file__).resolve().parent / f"results_{platform.system().lower()}.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    json.dump(report, sys.stdout, indent=2)
    print(f"\n\nwritten to {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
