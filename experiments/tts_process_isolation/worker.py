"""The function that runs *inside* the spawned worker process.

Exactly one call. It does the minimum needed to reproduce the native lifecycle this
investigation is about (construct an engine, save_to_file, runAndWait) and nothing else --
no voice selection, no rate configuration, no cancellation checks, none of the surrounding
policy in `app.speech.pyttsx3_tts`. Those stay in the production adapter; this experiment is
about whether moving the native call across a process boundary closes the callback-outliving-
the-engine hazard, not about re-implementing the adapter.
"""

from __future__ import annotations

import sys
from typing import Optional

from experiments.tts_process_isolation import engine_factories


def run_worker(
    factory_name: str,
    text: str,
    voice: Optional[str],
    output_path: str,
    stderr_path: str,
    result_queue: "object",
) -> None:
    """Entry point for `multiprocessing.get_context('spawn').Process`.

    Every path out of this function puts exactly one `(status, detail)` tuple on
    `result_queue`, *except* the one path this experiment exists to test: a hard native crash
    (`os._exit`), which by construction cannot run any more Python, including this function's
    own `finally`. The parent treats "process exited and the queue has nothing in it" as that
    same crash case -- it does not wait forever for a message that will never come.
    """
    # Redirect stderr to a file *before* anything native-adjacent runs, so a swallowed/ignored
    # ctypes-callback exception (the exact `PytestUnraisableExceptionWarning` shape found in
    # the original CI failure) is captured here instead of vanishing into the spawned
    # process's own, otherwise-undiscoverable stderr.
    stderr_file = open(stderr_path, "w", encoding="utf-8", errors="replace")
    sys.stderr = stderr_file
    try:
        factory = engine_factories.resolve(factory_name)
        engine = factory()
        if voice:
            try:
                engine.setProperty("voice", voice)
            except Exception:  # noqa: BLE001 - a bad voice id is not what this experiment tests
                pass
        engine.save_to_file(text, output_path)
        engine.runAndWait()
        result_queue.put(("ok", None))
    except BaseException as exc:  # noqa: BLE001 - report every failure shape to the parent
        result_queue.put(("error", f"{type(exc).__name__}: {exc}"))
    finally:
        stderr_file.flush()
        stderr_file.close()
