"""Test-only engine factories for `Pyttsx3TextToSpeech`'s isolated (worker-process) path.

These are resolved by `app.speech.pyttsx3_worker.resolve_factory` *inside* a spawned worker
process, via the `engine_factory_ref` constructor argument -- a `"module:attribute"` string,
not a closure, because a closure cannot cross a `multiprocessing` `spawn` boundary. Each
function here simulates one failure mode that cannot be reached from the adapter's in-process
`engine_factory` seam, because that seam never touches a real process boundary.

Nothing here is imported by `app/`. This module exists purely to be *named* by test code and
resolved by name inside a worker.
"""

from __future__ import annotations

import os
import time
from typing import Any


class _EmptyWavEngine:
    """Loads, reports success, writes nothing. The 0-byte-WAV hazard from the original
    investigation, reproduced deterministically instead of waiting for a real race."""

    def save_to_file(self, text: str, path: str) -> None:
        # NamedTemporaryFile-equivalent already exists at `path`; touching it keeps it at 0
        # bytes, matching the observed CI failure exactly (not "no file", but an empty one).
        with open(path, "wb"):
            pass

    def runAndWait(self) -> None:  # noqa: N802 - pyttsx3's own method name
        return None


class _HangingEngine:
    """Never returns from `runAndWait`. The only way to end this worker is `terminate`/`kill`."""

    def save_to_file(self, text: str, path: str) -> None:
        return None

    def runAndWait(self) -> None:  # noqa: N802 - pyttsx3's own method name
        while True:
            time.sleep(1.0)


class _CrashEngine:
    """Ends the process immediately, without unwinding Python or putting a result -- the one
    path `run_worker`'s own exception handling cannot catch, by construction."""

    def save_to_file(self, text: str, path: str) -> None:
        return None

    def runAndWait(self) -> None:  # noqa: N802 - pyttsx3's own method name
        os._exit(139)  # 128 + SIGSEGV, matching how a real native crash would exit


class _SlowValidEngine:
    """A real, valid synthesis that takes a known, fixed amount of wall-clock time.

    Used to measure/assert the concurrency cap: several of these started at once must not run
    more than `max_workers` of them concurrently, and the fixed delay makes that measurable.
    """

    def save_to_file(self, text: str, path: str) -> None:
        time.sleep(1.0)
        # A minimal, valid, silent WAV: enough to pass `read_wav`'s validation without a real
        # driver. 22,050 Hz mono 16-bit PCM, matching this project's own observed output format.
        import wave

        with wave.open(path, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(22_050)
            handle.writeframes(b"\x00\x00" * 2_205)  # 0.1s of silence

    def runAndWait(self) -> None:  # noqa: N802 - pyttsx3's own method name
        return None


def empty_wav_engine() -> Any:
    return _EmptyWavEngine()


def hanging_engine() -> Any:
    return _HangingEngine()


def crashing_engine() -> Any:
    return _CrashEngine()


def slow_valid_engine() -> Any:
    return _SlowValidEngine()
