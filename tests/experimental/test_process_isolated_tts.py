"""Experiment-only tests for `experiments.tts_process_isolation`.

Not part of the production suite's contract: nothing here is asserting anything about
`app.speech.pyttsx3_tts`, which is untouched. These tests exist to produce the evidence the
investigation asked for -- correctness of the isolation boundary itself -- using deterministic,
platform-independent failure-simulating engines (`experiments.tts_process_isolation.
engine_factories`) wherever the behaviour under test does not require the real host driver.

The real-driver tests (`TestRealDriverRepeated`) are the ones that actually exercise
pyttsx3/SAPI5 or pyttsx3/espeak, skipped with a stated reason where the host driver is
unavailable -- same convention as `tests/unit/test_speech_real_model.py`.
"""

from __future__ import annotations

import concurrent.futures
import time

import pytest

from app.speech.audio import read_wav
from app.speech.contracts import SpeechFailed, SpeechTimeout, SpeechUnavailable, SynthesizeRequest
from experiments.tts_process_isolation.process_isolated_tts import ProcessIsolatedPyttsx3TextToSpeech

SENTENCE = "the quick brown fox jumps over the lazy dog"

#: Telltale substrings of the exact hazard this whole investigation started from -- an
#: unraisable exception from a native ctypes callback racing Python-side teardown. Absence of
#: these across every captured worker stderr is the experiment's central claim.
_NATIVE_CALLBACK_WARNING_MARKERS = (
    "Exception ignored on calling ctypes callback function",
    "ReferenceError: weakly-referenced object no longer exists",
)


def _driver_available() -> bool:
    try:
        import pyttsx3

        return pyttsx3.init() is not None
    except Exception:
        return False


requires_driver = pytest.mark.skipif(
    not _driver_available(),
    reason="no host speech driver (pyttsx3 needs SAPI5/NSSpeech/espeak-ng)",
)


class TestFailureSimulation:
    """Deterministic, cross-platform -- no real driver required."""

    def test_empty_wav_from_worker_is_rejected_as_unavailable(self):
        provider = ProcessIsolatedPyttsx3TextToSpeech(factory_name="empty_wav", timeout_seconds=10.0)
        with pytest.raises(SpeechUnavailable):
            provider.synthesize(SynthesizeRequest(text=SENTENCE))

    def test_hung_worker_is_terminated_on_timeout(self):
        provider = ProcessIsolatedPyttsx3TextToSpeech(factory_name="hang", timeout_seconds=2.0)
        started = time.monotonic()
        with pytest.raises(SpeechTimeout):
            provider.synthesize(SynthesizeRequest(text=SENTENCE))
        elapsed = time.monotonic() - started
        # Bounded by the timeout plus the terminate/kill grace periods, not open-ended -- this
        # is the whole point of the hard kill.
        assert elapsed < 15.0
        diagnostics = provider.last_diagnostics
        assert diagnostics is not None
        assert diagnostics.timed_out is True

    def test_crashed_worker_is_reported_as_failed_not_hung_forever(self):
        provider = ProcessIsolatedPyttsx3TextToSpeech(factory_name="crash", timeout_seconds=10.0)
        started = time.monotonic()
        with pytest.raises(SpeechFailed):
            provider.synthesize(SynthesizeRequest(text=SENTENCE))
        elapsed = time.monotonic() - started
        # A crash should resolve without waiting out the full timeout. The floor here is not
        # "instant" -- on Windows, spawn re-imports this process's module graph (pytest's own
        # import chain included) before it ever reaches the worker body, which is itself one of
        # this experiment's measured findings (see README.md), not something to hide with a
        # loose bound.
        assert elapsed < 10.0
        diagnostics = provider.last_diagnostics
        assert diagnostics is not None
        assert diagnostics.exit_code == 139

    def test_concurrent_requests_respect_the_worker_limit(self):
        """4 simultaneous ~1s requests through a 2-worker cap should take roughly 2x one
        request's time, not 1x (no limiting) or 4x (fully serial, no concurrency at all)."""
        provider = ProcessIsolatedPyttsx3TextToSpeech(
            factory_name="slow_valid", max_workers=2, timeout_seconds=10.0
        )
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(provider.synthesize, SynthesizeRequest(text=SENTENCE)) for _ in range(4)]
            results = [f.result() for f in futures]
        elapsed = time.monotonic() - started

        assert len(results) == 4
        for speech in results:
            read_wav(speech.audio)  # every result is still a validly-formed WAV
        # ~2 batches of 1s each, with generous slack for process-spawn overhead and CI jitter.
        assert 1.5 <= elapsed <= 6.0, f"expected ~2 batches of ~1s, measured {elapsed:.2f}s"


@requires_driver
class TestRealDriverRepeated:
    """Exercises the actual host driver (SAPI5 on Windows, espeak on Linux where installed).

    This is the test the investigation's original CI failure happened in, re-run through
    process isolation instead of the in-process lock-protected engine. `ITERATIONS` is in the
    50-100 range the investigation asked for; kept to the low end by default because each
    iteration pays real process-spawn cost (see the standalone timing report in
    experiments/tts_process_isolation/README.md) -- raise it locally for a longer soak run.
    """

    ITERATIONS = 50

    def test_repeated_synthesis_produces_no_empty_wav_and_no_native_callback_warnings(self):
        provider = ProcessIsolatedPyttsx3TextToSpeech(factory_name="default", timeout_seconds=30.0)
        failures: list[str] = []
        warnings_seen: list[str] = []
        for i in range(self.ITERATIONS):
            try:
                speech = provider.synthesize(SynthesizeRequest(text=SENTENCE))
            except Exception as exc:  # noqa: BLE001 - recording every shape, not just the type
                failures.append(f"iteration {i}: {type(exc).__name__}: {exc}")
                continue
            read_wav(speech.audio)  # raises if malformed; would surface as an AssertionError below
            diagnostics = provider.last_diagnostics
            assert diagnostics is not None
            for marker in _NATIVE_CALLBACK_WARNING_MARKERS:
                if marker in diagnostics.stderr_text:
                    warnings_seen.append(f"iteration {i}: {marker}")

        assert not failures, f"{len(failures)}/{self.ITERATIONS} iterations failed:\n" + "\n".join(failures)
        assert not warnings_seen, "native callback warnings observed:\n" + "\n".join(warnings_seen)
