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

import logging
import multiprocessing
import multiprocessing.connection
import os
import sys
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

    def test_a_per_worker_timeout_reports_the_per_worker_limit_not_the_request_budget(self):
        # The per-worker cap (0.5s) is far tighter than the request budget (60s), so it is the
        # limit that fires, and the error must name it. The old message always quoted the
        # request budget -- why CI run 51829769968's spurious timeout read as "exceeded its 60s
        # budget after 1.3s", like a deadline-calculation bug.
        provider = _provider("hanging_engine", worker_timeout_seconds=0.5)
        with pytest.raises(SpeechTimeout) as caught:
            provider.synthesize(SynthesizeRequest(text="hello", budget_seconds=60.0))
        assert caught.value.budget_seconds == 0.5
        assert caught.value.elapsed_seconds >= 0.45
        assert "0.5s budget" in str(caught.value)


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


def _spawn_popen_class() -> type:
    """The `Popen` class behind a `spawn`-context process on this platform."""
    if sys.platform == "win32":
        from multiprocessing import popen_spawn_win32 as popen_module
    else:
        from multiprocessing import popen_spawn_posix as popen_module
    return popen_module.Popen


class TestFinishedWorkerIsNeverReportedAsHung:
    """Regression for post-merge CI run 51829769968 (Linux): "exceeded its 60s budget after 1.3s".

    `TestConcurrencyLimit`'s first test failed there because a worker that had already finished
    was classified as timed out. On POSIX, `multiprocessing` reports a finished child as still
    running once another thread has collected its exit status -- and every `Process.start()`
    (a queued request taking a freed slot) and `multiprocessing.active_children()` collects the
    status of every finished child. See `pyttsx3_tts._wait_for_exit`.
    """

    def test_a_finished_worker_whose_status_still_reads_as_running_returns_its_audio(self, caplog):
        # The platform-neutral form of that failure: status collection keeps answering "still
        # running" for a worker that has in fact exited -- what `Popen.wait()` and `poll()`
        # return on POSIX once another thread has collected the status. Runs on Windows too,
        # where the real race (the next test) cannot happen.
        caplog.set_level(logging.DEBUG, logger="app.speech.pyttsx3_tts")
        provider = _provider("slow_valid_engine")
        popen_class = _spawn_popen_class()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(popen_class, "wait", lambda self, timeout=None: None)
            patch.setattr(popen_class, "poll", lambda self, *args: None)
            speech = provider.synthesize(SynthesizeRequest(text="hello"))

        assert speech.audio[:4] == b"RIFF"
        diagnostics = provider.last_worker_diagnostics
        assert diagnostics is not None
        assert diagnostics.timed_out is False
        assert "still alive" not in caplog.text
        assert "collected by another thread" in caplog.text
        # Status collection restored: the worker is collected normally and nothing is left over.
        assert multiprocessing.active_children() == []

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="POSIX-only race: Windows waits on a process handle and never collects another thread's child",
    )
    def test_a_worker_collected_by_a_concurrent_sweep_returns_its_audio(self, monkeypatch, caplog):
        # The real race, made deterministic. The moment this thread sees its worker's sentinel
        # ready, a second thread sweeps finished children the way a queued request's
        # `Process.start()` does, collects the worker's exit status, and is held just before
        # publishing it -- the window CI hit by chance. Nothing is faked: the collection, the
        # ECHILD it causes, and the stdlib's "still running" answer are all real.
        caplog.set_level(logging.DEBUG, logger="app.speech.pyttsx3_tts")
        provider = _provider("slow_valid_engine")
        adapter_thread = threading.current_thread()
        real_wait = multiprocessing.connection.wait
        real_waitpid = os.waitpid
        worker_pid: list[int] = []
        collected = threading.Event()  # the sweep holds the worker's collected exit status
        publish = threading.Event()  # lets the sweep publish it and finish
        sweepers: list[threading.Thread] = []
        alive_in_window: list[bool] = []

        def sweep() -> None:
            give_up = time.monotonic() + 10.0
            while not collected.is_set() and time.monotonic() < give_up:
                multiprocessing.active_children()  # the same `_cleanup()` every `Process.start()` runs
                time.sleep(0.001)

        def held_waitpid(pid: int, options: int) -> tuple[int, int]:
            result = real_waitpid(pid, options)
            if threading.current_thread() is not adapter_thread and worker_pid and result[0] == worker_pid[0]:
                collected.set()
                publish.wait(timeout=30.0)
            return result

        def staged_wait(object_list, timeout=None):
            ready = real_wait(object_list, timeout)
            if sweepers or not ready or threading.current_thread() is not adapter_thread:
                return ready
            sentinels = [obj for obj in object_list if isinstance(obj, int)]
            if len(sentinels) != 1:
                return ready
            # Read directly: `active_children()` would itself collect the worker's status.
            workers = [p for p in list(multiprocessing.process._children) if p.sentinel == sentinels[0]]
            if len(workers) != 1:
                return ready
            worker_pid.append(workers[0].pid)
            sweeper = threading.Thread(target=sweep, daemon=True)
            sweepers.append(sweeper)
            sweeper.start()
            assert collected.wait(timeout=10.0), "the sweep never collected the worker's exit status"
            # The stdlib's own answer inside the window: what the pre-fix adapter's
            # `join()`/`is_alive()` check read, and turned into a timeout.
            alive_in_window.append(workers[0].is_alive())
            return ready

        monkeypatch.setattr(multiprocessing.connection, "wait", staged_wait)
        monkeypatch.setattr(os, "waitpid", held_waitpid)
        try:
            speech = provider.synthesize(SynthesizeRequest(text="hello"))
        finally:
            publish.set()
            for sweeper in sweepers:
                sweeper.join(timeout=10.0)

        assert sweepers, "the race was never staged: the adapter never waited on its worker's sentinel"
        assert alive_in_window == [True], "inside the window the stdlib should report the finished worker as running"
        assert speech.audio[:4] == b"RIFF"
        diagnostics = provider.last_worker_diagnostics
        assert diagnostics is not None
        assert diagnostics.timed_out is False
        assert "still alive" not in caplog.text
        assert "collected by another thread" in caplog.text
        assert multiprocessing.active_children() == []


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
