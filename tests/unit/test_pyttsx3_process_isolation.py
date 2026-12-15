"""Process isolation for `Pyttsx3TextToSpeech`: the worker-process boundary's own test suite.

Complements, rather than replaces, the existing speech-adapter tests:

* `test_speech_adapters.py` / `test_voice_selection.py` exercise the in-process `engine_factory`
  seam, which is unchanged by this adapter's process isolation and remains the right place for
  fast, deterministic Python-level logic tests (a fake engine, no real driver, no subprocess).
* `test_speech_real_model.py` / `test_voice_realtime_real_adapters.py` already exercise the
  isolated path's real-driver happy path, because both construct `Pyttsx3TextToSpeech()` with
  no factory override -- which is exactly what now goes through a worker process.

This file is what neither of those reaches: the worker-process boundary itself -- a hung
driver, a crashed worker, the concurrency cap, cancellation around a blocking subprocess call,
and resource cleanup -- using the `engine_factory_ref` seam built for exactly this (see
`app/speech/pyttsx3_worker.py` and `tests/unit/_pyttsx3_worker_fixtures.py`).
"""

from __future__ import annotations

import multiprocessing
import tempfile
import threading
import time
from pathlib import Path

import pytest

from app.speech.contracts import (
    CancellationToken,
    SpeechCancelled,
    SpeechFailed,
    SpeechTimeout,
    SpeechUnavailable,
    SynthesizeRequest,
)
from app.speech.pyttsx3_tts import Pyttsx3TextToSpeech
from tests.unit.test_speech_real_model import requires_driver

_FIXTURES = "tests.unit._pyttsx3_worker_fixtures"


def _provider(factory: str, **kwargs) -> Pyttsx3TextToSpeech:
    kwargs.setdefault("max_workers", 2)
    # Generous rather than tight: measured in this app (not the throwaway experiment's bare
    # package) at ~2.4-3.4s for `slow_valid_engine`'s 1.0s sleep, because `spawn` here
    # re-imports this project's full module graph (FastAPI, SQLAlchemy, pydantic-settings),
    # not a standalone package. A tight timeout here would make these tests flaky on load
    # rather than meaningfully test anything; the hang/crash tests below are unaffected --
    # they only need the worker to still be *alive* at the check, which is true immediately
    # after `proc.start()` regardless of import cost.
    kwargs.setdefault("worker_timeout_seconds", 8.0)
    return Pyttsx3TextToSpeech(engine_factory_ref=f"{_FIXTURES}:{factory}", **kwargs)


class TestWorkerTimeout:
    def test_a_hung_worker_is_terminated_and_reported_as_a_timeout(self):
        provider = _provider("hanging_engine", worker_timeout_seconds=1.5, budget_seconds=30.0)
        started = time.monotonic()
        with pytest.raises(SpeechTimeout):
            provider.synthesize(SynthesizeRequest(text="hello"))
        elapsed = time.monotonic() - started
        assert elapsed < 15.0, "terminate()/kill() should end the worker well inside the grace period"
        diagnostics = provider.last_worker_diagnostics
        assert diagnostics is not None
        assert diagnostics.timed_out is True

    def test_a_tighter_request_budget_than_the_worker_timeout_still_times_out(self):
        # budget_seconds (0.3s) is tighter than worker_timeout_seconds (2.0s, the _provider
        # default): the overall Deadline, not the per-worker cap, must be what fires here.
        provider = _provider("hanging_engine")
        with pytest.raises(SpeechTimeout) as caught:
            provider.synthesize(SynthesizeRequest(text="hello", budget_seconds=0.3))
        assert caught.value.budget_seconds == 0.3


class TestWorkerCrash:
    def test_a_crashed_worker_is_reported_as_failed_not_hung_forever(self):
        provider = _provider("crashing_engine")
        started = time.monotonic()
        with pytest.raises(SpeechFailed) as caught:
            provider.synthesize(SynthesizeRequest(text="hello"))
        elapsed = time.monotonic() - started
        assert elapsed < 10.0
        assert "exited" in str(caught.value)
        diagnostics = provider.last_worker_diagnostics
        assert diagnostics is not None
        assert diagnostics.exit_code == 139
        assert diagnostics.timed_out is False


class TestMalformedOutput:
    def test_an_empty_file_from_the_worker_is_unavailable_not_silent_audio(self):
        provider = _provider("empty_wav_engine")
        with pytest.raises(SpeechUnavailable) as caught:
            provider.synthesize(SynthesizeRequest(text="hello"))
        assert "no usable WAV" in str(caught.value)


class TestConcurrencyLimit:
    def test_concurrent_requests_respect_the_configured_worker_limit(self):
        provider = _provider("slow_valid_engine", max_workers=2, worker_timeout_seconds=10.0)
        results: list = []
        errors: list = []

        def run() -> None:
            try:
                results.append(provider.synthesize(SynthesizeRequest(text="hello")))
            except Exception as exc:  # noqa: BLE001 - captured for the assertion, not swallowed
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(4)]
        started = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20.0)
        elapsed = time.monotonic() - started

        assert not errors, errors
        assert len(results) == 4
        for speech in results:
            assert speech.audio[:4] == b"RIFF"
        # 4 requests through a cap of 2, each taking a few seconds end-to-end in this app
        # (spawn + 1s sleep): at least two sequential rounds. The upper bound is a generous
        # sanity check against the cap being silently unbounded, not a tight target.
        assert 1.5 <= elapsed < 20.0, f"elapsed={elapsed:.2f}s should reflect a cap of 2, not 1 or 4"

    def test_an_instance_given_its_own_cap_does_not_share_the_process_wide_semaphore(self):
        a = _provider("slow_valid_engine", max_workers=1)
        b = _provider("slow_valid_engine", max_workers=1)
        assert a._slot is not b._slot


class TestCancellation:
    def test_a_cancel_before_the_worker_starts_stops_it_immediately(self):
        provider = _provider("slow_valid_engine")
        token = CancellationToken()
        token.cancel()
        with pytest.raises(SpeechCancelled):
            provider.synthesize(SynthesizeRequest(text="hello", cancellation=token))
        # No worker diagnostics at all: the cancel was honoured before anything was spawned.
        assert provider.last_worker_diagnostics is None

    def test_a_cancel_during_synthesis_withholds_the_audio(self):
        # Mirrors test_speech_adapters.py's in-process equivalent: the worker still runs to
        # completion (the blocking native call cannot be interrupted), but the result is
        # withheld -- the same documented honesty constraint, now across a process boundary.
        provider = _provider("slow_valid_engine", worker_timeout_seconds=10.0)
        token = CancellationToken()

        def cancel_shortly() -> None:
            time.sleep(0.3)
            token.cancel()

        threading.Thread(target=cancel_shortly, daemon=True).start()
        with pytest.raises(SpeechCancelled) as caught:
            provider.synthesize(SynthesizeRequest(text="hello", cancellation=token))
        assert caught.value.stage == "finishing synthesis"
        diagnostics = provider.last_worker_diagnostics
        assert diagnostics is not None
        assert diagnostics.timed_out is False, "the worker completed real work before the cancel was observed"


class TestResourceCleanup:
    def test_the_workers_temporary_directory_does_not_survive_the_call(self):
        before = set(Path(tempfile.gettempdir()).glob("pyttsx3-worker-*"))
        provider = _provider("slow_valid_engine")
        provider.synthesize(SynthesizeRequest(text="hello"))
        after = set(Path(tempfile.gettempdir()).glob("pyttsx3-worker-*"))
        assert after - before == set(), "the worker's temporary directory must be cleaned up"

    def test_no_worker_process_survives_a_completed_call(self):
        provider = _provider("slow_valid_engine")
        provider.synthesize(SynthesizeRequest(text="hello"))
        assert multiprocessing.active_children() == []

    def test_no_worker_process_survives_a_terminated_timeout(self):
        provider = _provider("hanging_engine", worker_timeout_seconds=1.0)
        with pytest.raises(SpeechTimeout):
            provider.synthesize(SynthesizeRequest(text="hello"))
        assert multiprocessing.active_children() == []

    def test_repeated_calls_do_not_accumulate_worker_processes_or_threads(self):
        # Guards `_spawn_and_wait`'s cleanup directly, across success, crash and malformed-
        # output outcomes: every one of those paths explicitly closes its queue and process
        # (see `_close_queue`/`_close_process`) rather than leaving them for garbage
        # collection. A leak in any of those paths would show up as either a worker process
        # still listed after some iteration, or the parent's own thread count climbing --
        # `multiprocessing.Queue.close()`/`join_thread()` and `Process.close()` are what
        # release the underlying pipe/process handles; a leak there does not reliably surface
        # as a Python-visible thread, but a *feeder* thread left running by a queue that was
        # never closed would.
        baseline_threads = threading.active_count()
        outcomes = ("slow_valid_engine", "crashing_engine", "empty_wav_engine")
        for i in range(9):
            provider = _provider(outcomes[i % len(outcomes)])
            try:
                provider.synthesize(SynthesizeRequest(text=f"leak check {i}"))
            except Exception:  # noqa: BLE001 - crash/malformed-output outcomes are expected here
                pass
            assert multiprocessing.active_children() == [], f"a worker process leaked at iteration {i}"
        assert threading.active_count() == baseline_threads, "repeated calls left extra threads running"


class TestCancellationDuringSlotWait:
    def test_a_cancel_while_waiting_for_a_worker_slot_raises_promptly_without_starting_a_worker(self):
        provider = _provider("slow_valid_engine", max_workers=1)
        # Simulate the only slot already being held by another in-flight call, without
        # paying for a real worker process -- the unit under test is `_acquire_slot`'s
        # polling loop, not worker lifecycle timing, which the other classes already cover.
        provider._slot.acquire()
        try:
            token = CancellationToken()

            def cancel_shortly() -> None:
                time.sleep(0.25)
                token.cancel()

            threading.Thread(target=cancel_shortly, daemon=True).start()

            started = time.monotonic()
            with pytest.raises(SpeechCancelled) as caught:
                provider.synthesize(SynthesizeRequest(text="hello", cancellation=token, budget_seconds=30.0))
            elapsed = time.monotonic() - started

            assert caught.value.stage == "waiting for a worker slot"
            assert elapsed < 2.0, (
                "a cancellation received mid-wait should be observed within roughly one poll "
                "interval, not only after the full 30s budget"
            )
            assert provider.last_worker_diagnostics is None, "no worker should ever have been spawned"
            assert multiprocessing.active_children() == [], "no worker process should have started"
        finally:
            provider._slot.release()

    def test_the_semaphore_capacity_is_restored_after_a_cancelled_wait(self):
        provider = _provider("slow_valid_engine", max_workers=1)
        provider._slot.acquire()  # simulate the slot already being held
        token = CancellationToken()
        token.cancel()
        with pytest.raises(SpeechCancelled):
            provider.synthesize(SynthesizeRequest(text="hello", cancellation=token))
        # The cancelled wait above must never have touched the semaphore. Releasing the
        # simulated holder's slot should restore capacity to exactly 1, not 2 -- a second
        # acquire succeeding here would mean the cancelled wait leaked an extra release.
        provider._slot.release()
        assert provider._slot.acquire(timeout=0.0)
        assert not provider._slot.acquire(timeout=0.0)
        provider._slot.release()

    def test_a_timeout_while_waiting_for_a_slot_still_raises_speechtimeout(self):
        provider = _provider("slow_valid_engine", max_workers=1)
        provider._slot.acquire()  # simulate the slot already being held, never released
        try:
            with pytest.raises(SpeechTimeout):
                provider.synthesize(SynthesizeRequest(text="hello", budget_seconds=0.3))
        finally:
            provider._slot.release()


@requires_driver
class TestRealDriverRepeatedThroughIsolation:
    """The real-driver evidence the investigation's throwaway experiment gathered, now against
    the production adapter's own isolated path instead of the POC.

    `requires_driver` is imported rather than re-implemented, for the same reason
    `test_voice_realtime_real_adapters.py` already gives: a second copy of the probe could
    disagree about what "available" means, and the whole value of a skip is that its reason is
    accurate.
    """

    ITERATIONS = 20

    def test_repeated_isolated_synthesis_produces_no_empty_wav_and_no_native_callback_warnings(self):
        provider = Pyttsx3TextToSpeech()
        failures = []
        warnings_seen = []
        markers = ("ReferenceError", "weakly-referenced object no longer exists")
        for i in range(self.ITERATIONS):
            try:
                speech = provider.synthesize(SynthesizeRequest(text=f"test sentence number {i}"))
            except Exception as exc:  # noqa: BLE001 - recorded for the assertion, not swallowed
                failures.append((i, repr(exc)))
                continue
            if not speech.audio or speech.audio[:4] != b"RIFF":
                failures.append((i, "no usable WAV"))
            diagnostics = provider.last_worker_diagnostics
            if diagnostics and any(marker in diagnostics.stderr_text for marker in markers):
                warnings_seen.append((i, diagnostics.stderr_text))
        assert failures == [], f"{len(failures)}/{self.ITERATIONS} iterations failed: {failures[:3]}"
        assert warnings_seen == [], f"native callback warnings seen: {warnings_seen[:3]}"
