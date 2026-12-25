"""The function that runs inside one pyttsx3 synthesis worker process.

Why a separate process per call. `pyttsx3.init()` wraps a native driver (SAPI5/COM on Windows,
espeak-ng through ctypes on Linux) whose completion is delivered through a callback the driver
calls on its own schedule -- not necessarily before `Engine.runAndWait()` returns. `DriverProxy`
holds only a `weakref.proxy` to itself (`pyttsx3/driver.py`), and on Windows the SAPI5 event sink
holds a second weak reference to the driver. Neither `engine.py` nor any driver exposes a hook
that proves a callback has finished before the engine object is torn down and the next call's
engine reuses the same process-wide native handle. A real race from this was observed in CI (see
the fix/tts-engine-lifecycle investigation): two `ReferenceError: weakly-referenced object no
longer exists` warnings inside espeak's `_onSynth`, immediately preceding a 0-byte WAV on an
unrelated-looking later call. A process-wide lock plus forced `gc.collect()` (the earlier fix)
narrows the race; it cannot close it, because the hazard is an asynchronous native callback,
which Python-level serialisation does not control.

One process per call closes it structurally: the native handle dies with the process, so there
is no "next call" for a stray callback to reach. The cost is a process spawn per synthesis,
measured in the investigation at well under one second on both platforms.

Why `spawn`, and why a dotted-path factory reference rather than a closure. `multiprocessing`'s
`spawn` start method (the only one available on Windows, and used here on Linux too for parity)
starts a fresh interpreter and re-imports this module rather than forking the parent's memory, so
a closure captured in the parent -- including a test's fake engine -- cannot cross into the
worker; only picklable values can. A factory is therefore passed as a `"module:attribute"`
string and resolved fresh inside the worker via `resolve_factory`, which keeps the real
production factory (`default_engine`, below) and any test-only fault-injection factory on equal
footing: both are just importable callables, named by a string instead of captured by a closure.
This is deliberately a *different* seam from `Pyttsx3TextToSpeech`'s existing `engine_factory`
constructor argument, which stays in-process and unchanged for the adapter's own fast, synchronous
unit tests (see `app/speech/pyttsx3_tts.py`).
"""

from __future__ import annotations

import importlib
import sys
from typing import Any, Callable

from app.core.voice_selection import (
    VoiceChoice,
    apply_rate,
    available_voice_ids,
    confirm_selection,
    select_voice,
)

#: Status values put on `result_queue`, first element of the tuple.
STATUS_OK = "ok"
STATUS_VOICE_BLOCKED = "voice_blocked"
STATUS_UNAVAILABLE = "unavailable"
STATUS_ERROR = "error"


def default_engine() -> Any:
    """The real production factory: the host's own pyttsx3 driver.

    No `driverName`: pyttsx3 picks the platform default -- sapi5 on Windows, espeak everywhere
    else -- because the host, not this code, decides which driver exists.
    """
    import pyttsx3

    return pyttsx3.init()


#: The reference `Pyttsx3TextToSpeech` uses when no factory override is given -- i.e. every
#: real deployment call. A test overrides this with its own "module:attribute" string to inject
#: a fault (a hang, a crash, an empty file) at the one layer that cannot be reached from the
#: same-process `engine_factory` seam: inside the spawned worker itself.
DEFAULT_ENGINE_FACTORY_REF = "app.speech.pyttsx3_worker:default_engine"


def resolve_factory(ref: str) -> Callable[[], Any]:
    """Resolve a `"module:attribute"` reference to a callable, fresh, inside the worker.

    A string crosses the `spawn` boundary; a closure does not. Raising `ValueError` on a bad
    reference (rather than letting `ImportError`/`AttributeError` escape) keeps the one error
    message the worker ever needs to report upward for this step.
    """
    module_name, sep, attr = ref.partition(":")
    if not sep or not module_name or not attr:
        raise ValueError(f"invalid engine factory reference {ref!r}; expected 'module:attribute'")
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        raise ValueError(f"engine factory module {module_name!r} could not be imported: {exc}") from exc
    try:
        factory = getattr(module, attr)
    except AttributeError as exc:
        raise ValueError(f"engine factory {ref!r} has no such attribute") from exc
    if not callable(factory):
        raise ValueError(f"engine factory {ref!r} is not callable")
    return factory


def run_worker(
    factory_ref: str,
    text: str,
    voice: "str | None",
    rate: int,
    voice_required: bool,
    output_path: str,
    stderr_path: str,
    result_queue: Any,
) -> None:
    """The multiprocessing target. Runs entirely inside the spawned worker.

    Exactly one synthesis request per call, matching the engine's own lifecycle one-to-one --
    never more than one `save_to_file`/`runAndWait` per process, which is the whole point.

    `voice_required` decides whether an unsatisfiable voice preference skips synthesis
    entirely (`STATUS_VOICE_BLOCKED`) or proceeds and reports the fallback (`STATUS_OK`) --
    mirroring `Pyttsx3TextToSpeech._enforce_voice`'s own condition, evaluated here so a doomed
    request does not pay for a synthesis call it is going to reject anyway. The actual raising
    stays in the parent process (`_enforce_voice`, unchanged), which is the single place that
    decides what a fallback outcome means -- this just decides whether to spend the call.

    Every exit writes exactly one message to `result_queue`, except a process-ending crash
    (`os._exit`, a segfault, an OS kill): the parent detects that by the *absence* of a message
    once this process has exited, not by catching anything here.
    """
    # Redirected before anything native-adjacent runs, so a warning the native layer emits
    # through stderr -- the swallowed `ReferenceError` seen in the original investigation is
    # exactly this shape -- is captured rather than lost when the worker exits.
    stderr_file = open(stderr_path, "w", encoding="utf-8", errors="replace")
    sys.stderr = stderr_file
    try:
        try:
            factory = resolve_factory(factory_ref)
            engine = factory()
        except Exception as exc:  # noqa: BLE001 - driver-specific; see Pyttsx3TextToSpeech._create_engine
            result_queue.put((STATUS_UNAVAILABLE, {"message": str(exc)}))
            return

        observed_voices = available_voice_ids(engine)
        choice = select_voice(engine, voice=voice)

        if choice.outcome.is_fallback and voice_required:
            result_queue.put(
                (STATUS_VOICE_BLOCKED, {"observed_voices": observed_voices, "choice": choice})
            )
            return

        apply_rate(engine, rate)

        try:
            engine.save_to_file(text, output_path)
            engine.runAndWait()
        except Exception as exc:  # noqa: BLE001 - driver-specific; see Pyttsx3TextToSpeech._write_wav
            result_queue.put(
                (STATUS_ERROR, {"message": f"the speech driver failed while writing audio: {exc}"})
            )
            return

        confirmed: VoiceChoice = confirm_selection(engine, choice)
        result_queue.put((STATUS_OK, {"observed_voices": observed_voices, "choice": confirmed}))
    finally:
        stderr_file.flush()
        stderr_file.close()
