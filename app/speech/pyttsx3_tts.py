"""TTS over the already-installed pyttsx3, as a development fallback.

Explicitly a fallback, not a candidate. `pyttsx3` drives whatever speech engine the *host*
provides -- SAPI5 on Windows, NSSpeechSynthesizer on macOS, eSpeak on Linux -- so its voice
quality, its output sample rate and whether it works at all are properties of the machine, not
of this code. That is disqualifying for production on its own, before voice quality is even
discussed.

It earns its place in VA-3 for one reason: it is the only synthesiser this environment can run,
so the STT adapter can be tested against real speech instead of a synthetic tone. The
measured loop is in `docs/speech-provider-evaluation.md`.

The Linux question remains open and is *not* answered here. `app/ai/ollama_provider.py`
records that the eSpeak path has never been tested, and `tests/unit/test_tts_linux_contract.py`
holds the test that would resolve it. This adapter inherits that gap unchanged: it reports a
driver that cannot start, or that starts and writes nothing, as a typed capability failure
rather than returning silence as if it were audio.
"""

from __future__ import annotations

import logging
import multiprocessing
import multiprocessing.connection
import os
import queue
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.core.voice_selection import (
    VoiceChoice,
    apply_rate,
    available_voice_ids,
    confirm_selection,
    log_choice,
    select_voice,
)
from app.speech import pyttsx3_worker
from app.speech.audio import read_wav, wav_duration_seconds
from app.speech.contracts import (
    AudioEncoding,
    AudioFormat,
    CancellationToken,
    Deadline,
    MalformedProviderOutput,
    Speech,
    SpeechCancelled,
    SpeechError,
    SpeechFailed,
    SpeechTimeout,
    SpeechUnavailable,
    SynthesizeRequest,
    TextToSpeech,
    TtsCapabilities,
)

logger = logging.getLogger(__name__)

#: Measured on this host (Windows SAPI5): the driver writes 22.05 kHz mono 16-bit PCM WAV.
#: Declared, not assumed -- and verified per call, because another host's driver may differ and
#: a caller resampling to a rate the file does not have would shift the whole stream.
OBSERVED_OUTPUT_FORMAT = AudioFormat(AudioEncoding.WAV, 22_050, 1)

#: Longest text per request. A question in the interview flow is a sentence or two; this is
#: well above that and bounds how long one blocking driver call can run.
DEFAULT_MAX_CHARACTERS = 2_000

DEFAULT_BUDGET_SECONDS = 60.0

#: How long `terminate()` gets to end a hung worker before `kill()` is used instead. SIGTERM
#: (Windows: TerminateProcess) is tried first so the OS can release the process's own handles
#: cleanly; a worker that ignores it after this many seconds is assumed wedged inside the
#: native driver and is killed outright.
_TERMINATE_GRACE_SECONDS = 5.0

#: How long the parent waits on the result queue after a worker process has already exited.
#: The process is gone by the time this runs, so this is not a synthesis budget -- it only
#: covers the time for an already-written pipe buffer to become readable. Kept short and
#: separate from the worker's own deadline: the investigation that preceded this
#: implementation measured a naive 5s here adding a full 5s to every detected crash, which is
#: pure queue-polling overhead, not spawn or synthesis cost.
_RESULT_QUEUE_DRAIN_TIMEOUT_SECONDS = 2.0

#: Stderr is captured so a native-driver warning is never silently lost (see
#: `pyttsx3_worker.run_worker`), but an application must not let one bad worker's output grow
#: its memory or logs without bound.
_MAX_STDERR_BYTES = 65_536

#: Process-wide default worker cap and per-worker deadline, used when a `Pyttsx3TextToSpeech`
#: is constructed without an explicit override (every real deployment call). See
#: `app.core.config.Settings.tts_max_workers` for why this is a *per application process* bound.
_process_slots_lock = threading.Lock()
_process_slots: Optional[threading.BoundedSemaphore] = None


def _process_worker_slots() -> threading.BoundedSemaphore:
    """The process-wide synthesis worker cap, created once from configuration.

    Shared by every `Pyttsx3TextToSpeech` instance built with the default `max_workers=None`
    in this process -- a cap that is per-instance would not bound anything real, because
    `app.speech.selection.get_text_to_speech()` builds a fresh instance per call. An instance
    given its own explicit `max_workers` (tests; a deployment wanting a different cap on one
    instance) gets its own semaphore instead, deliberately not shared.
    """
    global _process_slots
    if _process_slots is None:
        with _process_slots_lock:
            if _process_slots is None:
                from app.core.config import settings

                _process_slots = threading.BoundedSemaphore(settings.tts_max_workers)
    return _process_slots


def _read_capped(path: str, max_bytes: int = _MAX_STDERR_BYTES) -> str:
    """The worker's stderr, bounded, for diagnostics -- never unboundedly retained."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError:
        return ""
    text = data[:max_bytes].decode("utf-8", errors="replace")
    if len(data) > max_bytes:
        text += "...[truncated]"
    return text


def _wait_for_exit(proc: multiprocessing.process.BaseProcess, timeout: float) -> bool:
    """Wait up to `timeout` seconds for a started worker to exit; True once it has.

    Decided by the process's sentinel, which becomes ready when the worker exits -- never by
    `join()`, `is_alive()` or `exitcode`, which on POSIX depend on this thread being the one
    to collect the exit status with `os.waitpid`. Every `Process.start()` and
    `multiprocessing.active_children()` in this application process first collects the
    status of *every* finished child (other requests' workers and the resume parsers'
    included). If one in another thread gets there first, this thread's `waitpid` fails with
    ECHILD, which `multiprocessing` reports as "still running" -- so a worker that had
    already finished was treated as hung and its result reported as a timeout ("exceeded its
    60s budget after 1.3s", CI run 51829769968, when a queued request's `start()` hit that
    window). Windows waits on a process handle instead, so the race is POSIX-only.
    """
    return bool(multiprocessing.connection.wait([proc.sentinel], timeout))


@dataclass(frozen=True)
class WorkerDiagnostics:
    """What happened to one synthesis worker process, for logs and for tests.

    Exposed on the adapter as `last_worker_diagnostics` rather than only logged, because a
    caller debugging a slow or failed turn needs the same facts a test asserts on.
    """

    wall_seconds: float
    exit_code: Optional[int]
    stderr_text: str
    timed_out: bool


#: Statuses `_run_isolated_synthesis` can return that the worker itself never reports -- it is
#: the parent, not the worker, that knows a worker ran out of time, exited without a result, or
#: was cancelled before a worker was ever spawned.
_STATUS_TIMEOUT = "timeout"
_STATUS_CRASHED = "crashed"
_STATUS_CANCELLED = "cancelled"

#: How often `_acquire_slot` wakes up to re-check cancellation while waiting for a worker slot.
#: `threading.BoundedSemaphore.acquire` has no cancellation-aware wait primitive, so this polls
#: with a short timeout rather than blocking for the whole remaining budget in one call -- short
#: enough that a cancellation received mid-wait is observed within roughly one interval, long
#: enough not to spend the wait busy-polling.
_SLOT_POLL_INTERVAL_SECONDS = 0.1


class Pyttsx3TextToSpeech(TextToSpeech):
    """TTS over pyttsx3, with every real synthesis call isolated in its own process.

    ## Why a process per call

    `pyttsx3.init()` wraps a native driver (SAPI5/COM on Windows, espeak-ng through ctypes on
    Linux) whose completion is delivered through an asynchronous callback -- not necessarily
    before `Engine.runAndWait()` returns. `DriverProxy` holds only a `weakref.proxy` to itself,
    and no pyttsx3 lifecycle hook proves a callback has finished before the engine is torn down
    and the next call's engine reuses the same process-wide native handle. A real instance of
    this was found in CI: two swallowed `ReferenceError: weakly-referenced object no longer
    exists` warnings inside espeak's `_onSynth`, immediately preceding an unrelated-looking
    0-byte WAV on a later call. A process-wide lock plus forced `gc.collect()` narrows that
    race; it cannot close it, because the hazard is asynchronous and native, which Python-level
    serialisation does not control. Giving every call its own process closes it structurally:
    the native handle dies with the process, so there is no later call for a stray callback to
    reach. See `app/speech/pyttsx3_worker.py` for the worker side of this, and the
    fix/tts-engine-lifecycle investigation this superseded for the full evidence trail.

    ## Two engine-construction seams, on purpose

    `engine_factory` (a callable) is unchanged from before this adapter was made process-safe:
    it runs **in this process**, synchronously, and exists for this adapter's own fast,
    deterministic unit tests (a fake engine with no real driver). It deliberately bypasses
    process isolation -- there is no native driver involved when a test supplies a fake, so
    there is nothing for isolation to protect.

    `engine_factory_ref` (a `"module:attribute"` string) is the seam for the isolated path:
    resolved fresh *inside* the spawned worker via `pyttsx3_worker.resolve_factory`, because a
    closure cannot cross a `multiprocessing` `spawn` boundary -- only picklable values can, and
    a string is. Every real deployment call uses the default (`pyttsx3_worker.default_engine`,
    real `pyttsx3.init()`); a test overrides it to inject a fault -- a hang, a crash, an empty
    file -- at the one layer `engine_factory` cannot reach: inside the worker itself.
    """

    name = "pyttsx3"

    def __init__(
        self,
        *,
        max_characters: int = DEFAULT_MAX_CHARACTERS,
        budget_seconds: float = DEFAULT_BUDGET_SECONDS,
        engine_factory: Any = None,
        engine_factory_ref: Optional[str] = None,
        max_workers: Optional[int] = None,
        worker_timeout_seconds: Optional[float] = None,
    ) -> None:
        self.max_characters = max_characters
        self.budget_seconds = budget_seconds
        # In-process test seam. See the class docstring: unchanged behaviour, still bypasses
        # process isolation entirely, still exists for the same reason it always has -- a fake
        # engine has no native driver to isolate.
        self._engine_factory = engine_factory
        # Isolated-worker test seam. Ignored when `engine_factory` is set (the in-process path
        # never spawns a worker, so there is nothing to resolve a reference for).
        self._engine_factory_ref = engine_factory_ref or pyttsx3_worker.DEFAULT_ENGINE_FACTORY_REF
        if worker_timeout_seconds is None:
            from app.core.config import settings

            worker_timeout_seconds = settings.tts_worker_timeout_seconds
        self._worker_timeout_seconds = worker_timeout_seconds
        # None (the default, every real deployment call) shares the one process-wide cap --
        # see `_process_worker_slots`. An explicit value (tests; a deployment that wants a
        # different cap on one instance) gets its own semaphore, deliberately not shared.
        self._slot = threading.BoundedSemaphore(max_workers) if max_workers is not None else _process_worker_slots()
        # Populated from the driver the first time one starts. `capabilities` is called before
        # every request and must stay cheap, so it cannot start an engine to enumerate -- but
        # declaring the empty set forever was its own bug: the contract reads empty as "one
        # voice", and this host has two, one of them the voice the product asks for.
        self._observed_voices: frozenset[str] = frozenset()
        #: The most recent selection result, for the diagnostics endpoint and for tests.
        #: Deliberately not reset between calls: the last known answer is more useful than
        #: None when something downstream asks why the voice sounds wrong.
        self.last_voice_choice: Optional[VoiceChoice] = None
        #: The most recent isolated worker's diagnostics (None on the in-process path, which
        #: has no worker). Exposed so a caller debugging a slow or failed turn has the same
        #: facts a test asserts on, without re-deriving them.
        self.last_worker_diagnostics: Optional[WorkerDiagnostics] = None

    @property
    def capabilities(self) -> TtsCapabilities:
        return TtsCapabilities(
            output_format=OBSERVED_OUTPUT_FORMAT,
            # English only as declared capability. The host driver may have other voices
            # installed, but which ones is unknowable from here, and claiming a language the
            # machine cannot speak is the failure this layer exists to prevent.
            languages=frozenset({"en"}),
            max_characters=self.max_characters,
            voices=self._observed_voices,
            # save_to_file writes a complete file and runAndWait blocks until it is done.
            # There is no chunk boundary to yield at, so there is no streaming -- and
            # stream_synthesize is left unimplemented so the flag cannot drift from the code.
            streaming=False,
        )

    def synthesize(self, request: SynthesizeRequest) -> Speech:
        self.check_supported(request)
        deadline = Deadline(request.budget_seconds or self.budget_seconds)
        cancellation = request.cancellation or CancellationToken()
        cancellation.raise_if_cancelled(self.name, "starting synthesis")

        # Character count only. The text is an interview question today, but this adapter must
        # not become the reason user-authored text reaches the logs.
        logger.info("synthesising %d characters with %s", len(request.text), self.name)

        started = time.monotonic()
        if self._engine_factory is not None:
            audio = self._write_wav_in_process(request.text, cancellation, request.voice)
        else:
            audio = self._write_wav_isolated(request.text, cancellation, request.voice, deadline)
        latency = time.monotonic() - started
        deadline.raise_if_expired(self.name)

        # A driver that loads but writes nothing is a real, observed failure mode, and the
        # bytes would reach a client as a file its player cannot prepare -- a silent failure
        # on the device. read_wav is the check: it parses the header the client will parse.
        try:
            _samples, actual = read_wav(audio)
        except MalformedProviderOutput as exc:
            raise SpeechUnavailable(
                self.name, f"the host speech driver produced no usable WAV ({exc})"
            ) from exc

        if actual != self.capabilities.output_format:
            # Not a failure: the host driver legitimately differs between machines. But the
            # caller is told what it actually got, because a declared rate it then trusts is
            # how a resample goes wrong.
            logger.info(
                "%s produced %s, not the declared %s",
                self.name,
                actual.describe(),
                self.capabilities.output_format.describe(),
            )

        return Speech(
            audio=audio,
            audio_format=actual,
            audio_seconds=wav_duration_seconds(audio),
            # For a batch synthesiser the whole call *is* the time to first audio: nothing is
            # available before it returns. Reported as measured rather than as an estimate.
            first_audio_latency_seconds=latency,
        )

    def _write_wav_in_process(
        self, text: str, cancellation: CancellationToken, voice: Optional[str] = None
    ) -> bytes:
        """The in-process path: used only when `engine_factory` was injected. See class docstring."""
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
            path = handle.name
        try:
            engine = self._start_engine(voice)
            cancellation.raise_if_cancelled(self.name, "driving the speech engine")
            try:
                engine.save_to_file(text, path)
                engine.runAndWait()
                # Only now is the queued voice write real, so only now can it be checked.
                self._confirm_voice(engine)
            except SpeechError:
                raise
            except Exception as exc:
                raise SpeechFailed(self.name, f"the speech driver failed while writing audio: {exc}") from exc
            # runAndWait blocks until the file is written, so a cancel observed here arrived
            # too late to stop the work. It still prevents the audio being returned, which is
            # what the caller asked for -- and the cost of that honesty is one wasted
            # synthesis, which is cheaper than pretending the call was interruptible.
            cancellation.raise_if_cancelled(self.name, "finishing synthesis")
            try:
                return Path(path).read_bytes()
            except OSError as exc:
                raise SpeechFailed(self.name, f"the driver wrote no output file: {exc}") from exc
        finally:
            Path(path).unlink(missing_ok=True)

    def _write_wav_isolated(
        self, text: str, cancellation: CancellationToken, voice: Optional[str], deadline: Deadline
    ) -> bytes:
        """The production path: one spawned worker process, exactly one call.

        Mirrors `_write_wav_in_process`'s exception taxonomy and voice-selection/enforcement
        behaviour exactly, just split across a process boundary: `_enforce_voice` (unchanged)
        is still the one place that turns a fallback outcome into `SpeechUnavailable`, now
        called with a choice the worker computed rather than one read off a live local engine.
        """
        cancellation.raise_if_cancelled(self.name, "driving the speech engine")
        status, payload, diagnostics = self._run_isolated_synthesis(text, voice, deadline, cancellation)
        self.last_worker_diagnostics = diagnostics

        if status == _STATUS_CANCELLED:
            raise SpeechCancelled(self.name, "waiting for a worker slot")
        if status == _STATUS_TIMEOUT:
            # The per-worker cap when that is the limit that fired (see
            # `_run_worker_to_completion`); otherwise the request's own budget, which is also
            # what a timed-out wait for a worker slot ran out of.
            raise SpeechTimeout(
                self.name,
                payload.get("elapsed_seconds", deadline.elapsed_seconds),
                payload.get("limit_seconds", deadline.budget_seconds),
            )
        if status == _STATUS_CRASHED:
            raise SpeechFailed(self.name, payload["message"])
        if status == pyttsx3_worker.STATUS_UNAVAILABLE:
            raise SpeechUnavailable(
                self.name, f"the host speech driver could not be initialised: {payload['message']}"
            )
        if status == pyttsx3_worker.STATUS_ERROR:
            raise SpeechFailed(self.name, payload["message"])

        # STATUS_OK or STATUS_VOICE_BLOCKED: both carry the voice selection the worker made.
        self._observed_voices = payload["observed_voices"]
        choice = payload["choice"]
        self.last_voice_choice = choice
        log_choice(choice, where=self.name)
        # Raises SpeechUnavailable when the voice is required and unmet. For
        # STATUS_VOICE_BLOCKED this is guaranteed to raise -- the worker only reports that
        # status under the identical condition (see `pyttsx3_worker.run_worker`) -- so no
        # synthesis was wasted on a request already known to be refused.
        self._enforce_voice(choice)

        # runAndWait (inside the worker) blocks until the file is written, so a cancel
        # observed here arrived too late to stop the work -- same honesty constraint as the
        # in-process path: the wasted synthesis is cheaper than pretending a blocking native
        # call was interruptible.
        cancellation.raise_if_cancelled(self.name, "finishing synthesis")
        return payload["audio"]

    def _run_isolated_synthesis(
        self, text: str, voice: Optional[str], deadline: Deadline, cancellation: CancellationToken
    ) -> tuple[str, dict, Optional[WorkerDiagnostics]]:
        """Acquire a worker slot, run one worker process, and return its outcome.

        The slot (`self._slot`) is a `threading.BoundedSemaphore` -- see the class docstring
        and `app.core.config.Settings.tts_max_workers` for why this bounds concurrency only
        within this one application process. `_acquire_slot` is what makes the wait for that
        slot observe cancellation; this method's own job is just to guarantee the semaphore is
        released if, and only if, it was actually acquired -- a cancelled or timed-out wait
        never touches it, and a successful acquisition always reaches the `finally` below,
        because `_spawn_and_wait` reports every outcome (including a crash) as a return value,
        never an exception.
        """
        outcome = self._acquire_slot(deadline, cancellation)
        if outcome is not None:
            return outcome, {}, None
        try:
            return self._spawn_and_wait(text, voice, deadline)
        finally:
            self._slot.release()

    def _acquire_slot(self, deadline: Deadline, cancellation: CancellationToken) -> Optional[str]:
        """Wait for a worker slot, polling so a cancellation mid-wait is caught promptly.

        Returns `_STATUS_CANCELLED` or `_STATUS_TIMEOUT` if the wait ends without acquiring
        the slot, or `None` on a successful acquisition. No worker is ever started, and the
        semaphore is never touched again by this call, unless this returns `None`.
        """
        while True:
            if cancellation.cancelled:
                return _STATUS_CANCELLED
            remaining = deadline.budget_seconds - deadline.elapsed_seconds
            if remaining <= 0:
                return _STATUS_TIMEOUT
            if self._slot.acquire(timeout=min(_SLOT_POLL_INTERVAL_SECONDS, remaining)):
                return None

    def _spawn_and_wait(
        self, text: str, voice: Optional[str], deadline: Deadline
    ) -> tuple[str, dict, Optional[WorkerDiagnostics]]:
        from app.core.config import settings

        ctx = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory(prefix="pyttsx3-worker-") as tmpdir:
            output_path = os.path.join(tmpdir, "speech.wav")
            stderr_path = os.path.join(tmpdir, "stderr.log")
            # Securely created: `TemporaryDirectory` uses `mkdtemp`, which creates a
            # user-restricted directory (0700 on POSIX; the caller's own temp namespace on
            # Windows), and the whole directory -- worker output, stderr log, anything else a
            # future factory writes -- is removed unconditionally when this `with` block ends,
            # including on every early return below.
            result_queue = ctx.Queue()
            proc = ctx.Process(
                target=pyttsx3_worker.run_worker,
                args=(
                    self._engine_factory_ref,
                    text,
                    voice,
                    settings.tts_voice_rate,
                    settings.tts_voice_required,
                    output_path,
                    stderr_path,
                    result_queue,
                ),
                # Daemonic so an unexpected parent exit (the app process dying) does not leave
                # an orphaned synthesis worker behind -- multiprocessing terminates daemonic
                # children at interpreter shutdown. This is in addition to, not instead of, the
                # explicit terminate/kill below for the ordinary hang case.
                daemon=True,
            )
            try:
                return self._run_worker_to_completion(proc, result_queue, stderr_path, output_path, deadline)
            finally:
                # Every path through `_run_worker_to_completion` returns rather than raises
                # (a `proc.start()` failure included), so this `finally` is reached on every
                # outcome -- success, crash, timeout -- and is what keeps a long-running
                # application from slowly accumulating open pipe handles and queue feeder
                # threads across repeated calls, instead of waiting on garbage collection.
                self._close_queue(result_queue)
                self._close_process(proc)

    def _run_worker_to_completion(
        self,
        proc: multiprocessing.process.BaseProcess,
        result_queue: "multiprocessing.Queue[tuple[str, dict]]",
        stderr_path: str,
        output_path: str,
        deadline: Deadline,
    ) -> tuple[str, dict, Optional[WorkerDiagnostics]]:
        started = time.monotonic()
        try:
            proc.start()
        except OSError as exc:
            return (
                pyttsx3_worker.STATUS_UNAVAILABLE,
                {"message": f"could not start a synthesis worker process: {exc}"},
                None,
            )

        budget_left = max(0.0, deadline.budget_seconds - deadline.elapsed_seconds)
        remaining = min(self._worker_timeout_seconds, budget_left)
        wait_started = time.monotonic()
        exited = _wait_for_exit(proc, remaining)
        timed_out = not exited
        timeout_payload: dict = {}
        if timed_out:
            if self._worker_timeout_seconds < budget_left:
                # The per-worker cap ran out, not the request's budget: name that limit, so the
                # error never cites a budget this request never reached ("60s budget after 10s").
                timeout_payload = {
                    "limit_seconds": self._worker_timeout_seconds,
                    "elapsed_seconds": time.monotonic() - wait_started,
                }
            # SIGTERM/TerminateProcess first: lets the OS release the process's own
            # handles (the native driver's library handles included) rather than
            # assuming the worst immediately.
            proc.terminate()
            exited = _wait_for_exit(proc, _TERMINATE_GRACE_SECONDS)
            if not exited:
                proc.kill()
                exited = _wait_for_exit(proc, _TERMINATE_GRACE_SECONDS)
        if exited:
            # Collect the exit status for `exitcode` and `close()`. Returns at once, because the
            # sentinel already shows the worker is gone; leaves `exitcode` unknown (None) when a
            # concurrent sweep (see `_wait_for_exit`) collected the status first.
            proc.join()

        diagnostics = WorkerDiagnostics(
            wall_seconds=time.monotonic() - started,
            exit_code=proc.exitcode,
            stderr_text=_read_capped(stderr_path),
            timed_out=timed_out,
        )

        if timed_out:
            return _STATUS_TIMEOUT, timeout_payload, diagnostics

        try:
            status, payload = result_queue.get(timeout=_RESULT_QUEUE_DRAIN_TIMEOUT_SECONDS)
        except queue.Empty:
            # The process has already exited (its sentinel was ready, so not `timed_out`) but
            # put nothing on the queue -- an `os._exit`, a segfault, or an OS-level kill. There
            # is no exception to catch for this; absence of a message is the only signal.
            detail = f": {diagnostics.stderr_text}" if diagnostics.stderr_text else ""
            code = "unknown" if diagnostics.exit_code is None else diagnostics.exit_code
            return (
                _STATUS_CRASHED,
                {"message": f"the synthesis worker exited (code {code}) without a result{detail}"},
                diagnostics,
            )

        if status == pyttsx3_worker.STATUS_OK:
            try:
                audio = Path(output_path).read_bytes()
            except OSError as exc:
                return (
                    pyttsx3_worker.STATUS_ERROR,
                    {"message": f"the driver wrote no output file: {exc}"},
                    diagnostics,
                )
            payload = dict(payload, audio=audio)

        return status, payload, diagnostics

    @staticmethod
    def _close_queue(result_queue: "multiprocessing.Queue[tuple[str, dict]]") -> None:
        """Release this call's queue so it cannot accumulate across repeated calls.

        `close()` releases the parent's own handle on the underlying pipe; `join_thread()`
        then waits for this process's feeder thread, if `put()` was ever called *here*, to
        finish flushing before the queue is discarded. The parent only ever calls `get()` on
        this queue, never `put()`, so in practice `join_thread()` is always a safe no-op --
        it is still called, both because that is the documented-safe pairing for `close()`
        and so that remains true even if that invariant ever changes.
        """
        result_queue.close()
        result_queue.join_thread()

    @staticmethod
    def _close_process(proc: multiprocessing.process.BaseProcess) -> None:
        """Release this call's process handle once the worker is confirmed gone.

        `Process.close()` raises `ValueError` unless this object itself has collected the
        worker's exit status, so it is called only then -- and for a process that never
        started (a `proc.start()` failure), where it has nothing to release and only marks the
        object closed, which keeps this safe to call unconditionally from the `finally` in
        `_spawn_and_wait`. Two cases deliberately leave the handle for garbage collection:

        * still running even after `kill()` (its sentinel is not ready) -- never closed out
          from under a running process;
        * exited, but its status was collected by a concurrent sweep (see `_wait_for_exit`)
          that has not yet published it to this object. That sweep finishes publishing it and
          drops the process from `multiprocessing`'s child registry itself; the object's own
          finalizer then releases its handle. `is_alive()` cannot tell this case apart from
          the first: it reports both as running.
        """
        if proc.pid is None:
            proc.close()
            return
        if not _wait_for_exit(proc, 0):
            logger.warning("a pyttsx3 synthesis worker process was still alive after cleanup; leaking its handle")
            return
        if proc.exitcode is None:
            logger.debug("a pyttsx3 synthesis worker's exit status was collected by another thread; not closing it here")
            return
        proc.close()

    @staticmethod
    def _default_engine() -> Any:
        import pyttsx3

        # No driverName: pyttsx3 picks the platform default -- sapi5 on Windows, nsss on
        # macOS, espeak everywhere else. Naming one here would make this module
        # platform-specific, which it is not; the host is what decides.
        return pyttsx3.init()

    def _start_engine(self, voice: Optional[str] = None) -> Any:
        engine = self._create_engine()
        # The actual fix. Before this, the engine went straight to save_to_file, so the
        # driver spoke with the host's system default -- "Microsoft David Desktop" here, a
        # male voice, for a product specified as a female career coach.
        self._observed_voices = available_voice_ids(engine)
        choice = select_voice(engine, voice=voice)
        self.last_voice_choice = choice

        from app.core.config import settings

        # A voice that is missing, unmatched or refused is knowable before synthesis, so a
        # deployment that requires its voice fails here rather than after spending a
        # synthesis it is going to throw away.
        if choice.outcome.is_fallback:
            log_choice(choice, where=self.name)
            self._enforce_voice(choice)

        apply_rate(engine, settings.tts_voice_rate)
        return engine

    def _confirm_voice(self, engine: Any) -> None:
        """Resolve the queued voice write now that `runAndWait` has drained the queue.

        pyttsx3 queues property writes, so the selection made in `_start_engine` is only
        observable here. This is also the only point at which a driver that silently kept a
        different voice can be caught -- `setProperty` returning without raising does not mean
        the voice changed.
        """
        choice = self.last_voice_choice
        if choice is None:
            return
        confirmed = confirm_selection(engine, choice)
        self.last_voice_choice = confirmed
        log_choice(confirmed, where=self.name)
        self._enforce_voice(confirmed)

    def _enforce_voice(self, choice: VoiceChoice) -> None:
        """Turn an unmet voice preference into a typed failure, when configured to.

        Default is off: a student would rather hear the wrong voice than silence. But the
        fallback is always logged as a warning and always reported by the diagnostics script
        -- it was the *silence* about the fallback, not the fallback itself, that let this
        defect survive a configuration setting, a code fix and a passing test.
        """
        from app.core.config import settings

        if not (choice.outcome.is_fallback and settings.tts_voice_required):
            return
        # Unavailable rather than Failed: the fix is installing a voice on the host or
        # relaxing the requirement, not retrying the request.
        raise SpeechUnavailable(
            self.name,
            f"the configured voice could not be selected ({choice.describe()}); "
            "set TTS_VOICE_REQUIRED=false to speak with the host default instead",
        )

    def _create_engine(self) -> Any:
        factory = self._engine_factory or self._default_engine
        try:
            return factory()
        except Exception as exc:
            # On Linux this is what a missing espeak-ng OS package looks like: pyttsx3 loads
            # libespeak through ctypes and surfaces the failure as an OSError or its own
            # EngineError, so the type is not reliable enough to match on. Unavailable, not
            # failed -- the fix is installing a package, and the typed difference is what
            # tells an operator that rather than sending them to look at the request.
            raise SpeechUnavailable(
                self.name, f"the host speech driver could not be initialised: {exc}"
            ) from exc

    def observed_output_format(self, audio: bytes) -> Optional[AudioFormat]:
        """The format of audio this adapter produced, read from its header.

        Exposed because the declared capability is a statement about *this* host. A caller
        about to resample should ask the bytes, not the declaration.
        """
        try:
            _samples, fmt = read_wav(audio)
            return fmt
        except MalformedProviderOutput:
            return None
