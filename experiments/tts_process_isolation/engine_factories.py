"""Named, importable engine constructors for the process-isolated experiment.

`app.speech.pyttsx3_tts.Pyttsx3TextToSpeech` takes `engine_factory` as an injected *callable*,
which works because the test and the engine live in the same process and a closure can be
passed by reference. Across a `multiprocessing.get_context("spawn")` boundary that option does
not exist: `spawn` re-imports the target module in a fresh interpreter and unpickles only the
arguments, and a closure or bound method is not reliably picklable. So the factory has to cross
as data -- a name -- and be resolved back into a callable *inside* the worker after it starts.

This is the direct, documented answer to "preserve the engine_factory test path, don't silently
bypass it": the mechanism is re-shaped for the boundary it now has to cross, not dropped. It is
a real limitation to carry into any production proposal, not a cosmetic difference -- see
README.md.
"""

from __future__ import annotations

import time
import wave
from typing import Any, Callable


def real_default_engine() -> Any:
    """What production uses: the host's own pyttsx3 driver, platform default."""
    import pyttsx3

    return pyttsx3.init()


class _HangingEngine:
    """Never returns from runAndWait. Exercises the hard timeout + terminate/kill path."""

    def setProperty(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def save_to_file(self, _text: str, path: str) -> None:
        # Touch the file so a bug in the parent's "no file at all" handling doesn't masquerade
        # as a timeout-path success.
        open(path, "ab").close()

    def runAndWait(self) -> None:
        while True:
            time.sleep(1.0)


def simulate_hang_engine() -> Any:
    return _HangingEngine()


class _EmptyWavEngine:
    """Returns normally from runAndWait having written zero bytes -- the exact CI failure
    shape this whole investigation started from, reproduced deterministically instead of
    waiting on native callback timing."""

    def setProperty(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def save_to_file(self, _text: str, path: str) -> None:
        open(path, "ab").close()

    def runAndWait(self) -> None:
        pass


def simulate_empty_wav_engine() -> Any:
    return _EmptyWavEngine()


class _CrashEngine:
    """Hard process exit mid-call, no Python exception, nothing flushed -- the worst case a
    native driver could do, which process isolation (and only process isolation) survives."""

    def setProperty(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def save_to_file(self, _text: str, _path: str) -> None:
        pass

    def runAndWait(self) -> None:
        import os

        os._exit(139)  # 128 + SIGSEGV, chosen to read as "crashed", not "exited cleanly"


def simulate_crash_engine() -> Any:
    return _CrashEngine()


class _SlowValidEngine:
    """A short, fixed, deterministic delay before writing a real, valid, silent WAV. Used to
    measure the worker-concurrency cap empirically without depending on the host driver's own
    (unpredictable, platform-dependent) timing."""

    _SECONDS = 1.0
    _SAMPLE_RATE_HZ = 22_050

    def setProperty(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def save_to_file(self, _text: str, path: str) -> None:
        with wave.open(path, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(self._SAMPLE_RATE_HZ)
            # ~0.1s of silence -- enough to be a structurally valid, non-empty WAV; the point
            # of this factory is the timing of the call, not the audio.
            handle.writeframes(b"\x00\x00" * (self._SAMPLE_RATE_HZ // 10))

    def runAndWait(self) -> None:
        time.sleep(self._SECONDS)


def simulate_slow_valid_engine() -> Any:
    return _SlowValidEngine()


FACTORIES: dict[str, Callable[[], Any]] = {
    "default": real_default_engine,
    "hang": simulate_hang_engine,
    "empty_wav": simulate_empty_wav_engine,
    "crash": simulate_crash_engine,
    "slow_valid": simulate_slow_valid_engine,
}


def resolve(name: str) -> Callable[[], Any]:
    try:
        return FACTORIES[name]
    except KeyError:
        raise ValueError(f"unknown engine factory {name!r}; have {sorted(FACTORIES)}") from None
