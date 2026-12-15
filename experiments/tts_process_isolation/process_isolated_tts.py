"""Parent-side orchestrator for the process-isolated synthesis experiment.

One OS process per `synthesize()` call, via `multiprocessing.get_context("spawn")` -- `spawn`
rather than the POSIX-default `fork`, because this is explicitly cross-platform: `fork` does
not exist on Windows at all, and `spawn` is the only start method both platforms share.

This is a standalone, parallel implementation -- it does not subclass or modify
`app.speech.pyttsx3_tts.Pyttsx3TextToSpeech`, and nothing in `app/` imports it. It reuses that
module's *contracts* (`SpeechTimeout` / `SpeechUnavailable` / `SpeechFailed` / `SpeechCancelled`,
and `app.speech.audio.read_wav` for WAV validation) because those are the stable, provider-
neutral interface a caller depends on, not pyttsx3-specific plumbing.
"""

from __future__ import annotations

import multiprocessing
import queue as queue_module
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.speech.audio import read_wav, wav_duration_seconds
from app.speech.contracts import (
    AudioEncoding,
    AudioFormat,
    CancellationToken,
    Deadline,
    MalformedProviderOutput,
    Speech,
    SpeechFailed,
    SpeechTimeout,
    SpeechUnavailable,
    SynthesizeRequest,
)
from experiments.tts_process_isolation.worker import run_worker

#: Measured on this host's SAPI5 driver by the production adapter; the "default" factory here
#: uses the same driver, so the same declared format applies. Not re-measured per call: that is
#: exactly the thing the parent-side `read_wav` check below exists to catch if it ever differs.
DECLARED_OUTPUT_FORMAT = AudioFormat(AudioEncoding.WAV, 22_050, 1)

DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_WORKERS = 2
#: Grace period between SIGTERM-equivalent (`terminate()`) and SIGKILL-equivalent (`kill()`)
#: for a worker that ignored the timeout.
_TERMINATE_GRACE_SECONDS = 5.0


@dataclass(frozen=True)
class WorkerDiagnostics:
    """What the experiment measured for one call -- kept separate from `Speech` because
    production callers never need it; the experiment's own report does."""

    wall_seconds: float
    exit_code: Optional[int]
    stderr_text: str
    timed_out: bool


class ProcessIsolatedPyttsx3TextToSpeech:
    """Experimental twin of `Pyttsx3TextToSpeech`. Not registered anywhere in `app/`."""

    name = "pyttsx3-process-isolated-experiment"

    def __init__(
        self,
        *,
        factory_name: str = "default",
        max_workers: int = DEFAULT_MAX_WORKERS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._factory_name = factory_name
        self._timeout_seconds = timeout_seconds
        # A thread-level bound, not a multiprocessing one: the parent is one process (the
        # FastAPI worker) fielding concurrent requests on its own thread pool; what needs
        # bounding is how many *children* that one process spawns at once.
        self._slot = threading.BoundedSemaphore(max_workers)
        self.last_diagnostics: Optional[WorkerDiagnostics] = None

    def synthesize(self, request: SynthesizeRequest) -> Speech:
        if not request.text.strip():
            raise SpeechUnavailable(self.name, "no text was supplied")
        deadline = Deadline(request.budget_seconds or self._timeout_seconds)
        cancellation = request.cancellation or CancellationToken()
        cancellation.raise_if_cancelled(self.name, "starting synthesis")

        acquired = self._slot.acquire(timeout=max(deadline.budget_seconds - deadline.elapsed_seconds, 0))
        if not acquired:
            raise SpeechTimeout(self.name, deadline.elapsed_seconds, deadline.budget_seconds)
        try:
            cancellation.raise_if_cancelled(self.name, "waiting for a worker slot")
            audio, diagnostics = self._run_one(request, deadline)
        finally:
            self._slot.release()
        self.last_diagnostics = diagnostics

        try:
            _samples, actual = read_wav(audio)
        except MalformedProviderOutput as exc:
            raise SpeechUnavailable(
                self.name, f"the host speech driver produced no usable WAV ({exc})"
            ) from exc

        return Speech(
            audio=audio,
            audio_format=actual,
            audio_seconds=wav_duration_seconds(audio),
            first_audio_latency_seconds=diagnostics.wall_seconds,
        )

    def _run_one(self, request: SynthesizeRequest, deadline: Deadline) -> tuple[bytes, WorkerDiagnostics]:
        ctx = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory(prefix="tts-isolated-") as tmp_dir:
            output_path = str(Path(tmp_dir) / "out.wav")
            stderr_path = str(Path(tmp_dir) / "stderr.log")
            result_queue = ctx.Queue()

            proc = ctx.Process(
                target=run_worker,
                args=(self._factory_name, request.text, request.voice, output_path, stderr_path, result_queue),
            )
            started = time.monotonic()
            try:
                proc.start()
            except OSError as exc:
                raise SpeechUnavailable(self.name, f"could not start a synthesis worker process: {exc}") from exc

            remaining = min(self._timeout_seconds, max(deadline.budget_seconds - deadline.elapsed_seconds, 0))
            proc.join(remaining)
            timed_out = proc.is_alive()
            if timed_out:
                proc.terminate()
                proc.join(_TERMINATE_GRACE_SECONDS)
                if proc.is_alive():
                    proc.kill()
                    proc.join(_TERMINATE_GRACE_SECONDS)
            wall_seconds = time.monotonic() - started

            stderr_text = Path(stderr_path).read_text(encoding="utf-8", errors="replace") if Path(stderr_path).exists() else ""
            diagnostics = WorkerDiagnostics(
                wall_seconds=wall_seconds,
                exit_code=proc.exitcode,
                stderr_text=stderr_text,
                timed_out=timed_out,
            )
            # Set as soon as it exists, not only on the success return below: every raise
            # path past this point still leaves the caller able to inspect what happened.
            self.last_diagnostics = diagnostics

            if timed_out:
                raise SpeechTimeout(self.name, wall_seconds, self._timeout_seconds)

            try:
                status, detail = result_queue.get(timeout=5.0)
            except queue_module.Empty:
                # No message and the process is gone: the only way to reach this (run_worker's
                # own try/except/finally reports every other outcome) is the hard-crash factory
                # calling os._exit before reaching its own result_queue.put -- a genuine native
                # crash, not a Python exception we can inspect.
                raise SpeechFailed(
                    self.name,
                    f"worker process exited (code {proc.exitcode}) without reporting a result; "
                    f"stderr: {stderr_text[:2000] or '(empty)'}",
                )

            if status == "error":
                raise SpeechFailed(self.name, f"worker process reported: {detail}")

            try:
                audio = Path(output_path).read_bytes()
            except OSError as exc:
                raise SpeechFailed(self.name, f"worker reported success but wrote no file: {exc}") from exc

            return audio, diagnostics
