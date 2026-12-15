# Process-isolated TTS synthesis -- experiment, not a production candidate

## Why this exists

PR #26 (`fix/tts-engine-lifecycle`) serializes pyttsx3 access behind a process-wide lock and
forces `del engine; gc.collect()` right after `runAndWait()` returns. CI still caught, once, a
`PytestUnraisableExceptionWarning` -- `ReferenceError: weakly-referenced object no longer
exists` -- inside pyttsx3's own native callback (`EspeakDriver._onSynth`), on the same run that
produced a zero-byte WAV. Reading pyttsx3's source (`driver.py`, `drivers/espeak.py`,
`drivers/sapi5.py`) confirmed the hazard is structural, not platform-specific: every driver's
`self._proxy` is a `weakref.proxy` of its owning `DriverProxy` (`driver.py:43`), and pyttsx3
exposes no mechanism anywhere in `engine.py`/`driver.py` to prove native callback delivery has
finished before that proxy is torn down. `Engine.isBusy()` is not such a mechanism either --
`Engine.runAndWait()` forces it to `False` unconditionally the moment the native call returns,
regardless of the driver's own internal state.

Five mitigation approaches were compared (full write-up delivered separately). This directory
is approach 4: **one throwaway OS process per synthesis call**, which is the only approach that
converts the hazard from "probabilistic, dependent on native callback timing" into
"structurally impossible, by process-boundary construction" -- a stray callback in a process
that no longer exists cannot reach any other request, ever, regardless of what pyttsx3 or
espeak-ng do internally.

## What this is not

- **Not wired into `app/`.** `app/speech/pyttsx3_tts.py` is untouched. Nothing under `app/`
  imports anything from `experiments/`.
- **Not a drop-in replacement.** `ProcessIsolatedPyttsx3TextToSpeech` is a standalone,
  parallel implementation that reuses the existing provider-neutral contracts
  (`SpeechTimeout`/`SpeechUnavailable`/`SpeechFailed`/`SpeechCancelled`, `read_wav`) but does
  not reuse `Pyttsx3TextToSpeech`'s voice-selection/rate-configuration logic -- that stays in
  the production adapter; this experiment is only about whether moving the native call across
  a process boundary closes the lifecycle hazard.
- **Not merged, deployed, or a basis for modifying PR #26.** Results below are for review.

## The one real design fork: `engine_factory`

Production's `engine_factory` is an injected Python *callable*, passed by reference within one
process. `multiprocessing.get_context("spawn")` cannot carry a closure across the process
boundary it creates -- `spawn` re-imports the target module in a fresh interpreter and
unpickles only the arguments, and a closure/bound method is not reliably picklable. So here the
factory crosses as a *name* (a string) and is resolved back into a callable, by that name,
*inside* the worker, via `engine_factories.resolve()`.

This is a real, load-bearing difference from the production injection seam, not a cosmetic one,
and it is why this experiment does not claim to "preserve the existing injected engine_factory
test path" by reusing the same object -- it reuses the same *idea* (pluggable, test-visible
engine construction, so failure modes are reachable without a working host driver) in the only
shape that can actually cross a `spawn` boundary. Promoting this approach to production would
need an explicit decision about how `app/speech/pyttsx3_tts.py`'s own test seam maps onto this
one; it does not fall out automatically. See `engine_factories.py` for the five named factories
used here (`default`, `hang`, `empty_wav`, `crash`, `slow_valid`).

## Files

- `engine_factories.py` -- named, by-reference-resolvable engine constructors (real driver, and
  four deterministic failure simulators).
- `worker.py` -- the function that runs inside the spawned child: construct an engine,
  `save_to_file`, `runAndWait`, report the outcome, with stderr redirected to a file so a
  swallowed native-callback warning is actually captured.
- `process_isolated_tts.py` -- the parent-side orchestrator: one process per call, a
  `threading.BoundedSemaphore` worker cap, hard `join(timeout)` → `terminate()` →
  grace period → `kill()`, parent-side WAV validation via the existing `read_wav`.
- `run_experiment.py` -- standalone measurement script (latency, concurrency, failure-mode
  timing), independent of pytest.
- `results_windows.json` / `results_linux.json` -- raw output of `run_experiment.py` on each
  platform that was actually run (see Results below for which this is).

## Results

Full write-up delivered alongside this branch. Raw numbers, actually measured on this machine
(`experiments/tts_process_isolation/results_windows.json`), not estimated:

- **Windows/SAPI5, 60 repeated real-driver syntheses**: 60/60 succeeded, 0 malformed WAVs, 0
  native-callback warnings captured in any worker's stderr. Per-call latency: min 0.59s, mean
  0.77s, median 0.75s, max 1.05s, stdev 0.11s.
- **Concurrency cap**: 4 simultaneous requests through `max_workers=2` took 2.77s wall-clock
  (vs. ~1.0s for one request alone, or ~4.0s if fully serial) and the peak number of
  concurrently-running worker processes observed by an external poller was exactly 2 -- the cap
  held, not merely "probably held."
- **Hang → timeout → terminate**: resolved in 2.02s against a 2.0s budget, `terminate()` alone
  was sufficient (exit code -15 = SIGTERM; `kill()` was never needed).
- **Crash → detected, not hung forever**: resolved in 5.36s (see the limitations note below for
  why that number is high -- it is this implementation's own queue-timeout constant, not spawn
  cost), reported as `SpeechFailed` with exit code 139, never hung.
- **Empty WAV → rejected**: resolved in 0.42s, reported as `SpeechUnavailable`, matching
  production's own wording for the same condition.

**Linux/espeak: not run.** This investigation has no Linux machine available locally. The
Linux-specific path (`TestRealDriverRepeated`, same code, gated the same way as
`tests/unit/test_speech_real_model.py`) is on this branch and will run unskipped the moment it
executes somewhere with `espeak-ng` installed (e.g. this repo's own Linux CI image), but doing
that from here means pushing this branch, which was not part of what was approved. Flagged as
an open item for review, not silently assumed to be fine.

## Known limitations of this experiment

- Measured per-call latency (0.6-1.0s, see results below) already includes `spawn` re-importing
  this process's module graph -- under pytest that includes pytest's own import chain plus
  every module this test file imports (FastAPI, SQLAlchemy, PyAV, numpy...). It turned out not
  to dominate: the real cost is in that 0.6-1.0s band together with normal engine
  construction/voice-selection/synthesis time. The one clear outlier (5.36s to detect the
  simulated crash, see `results_windows.json`) is **not** spawn or import cost -- it is this
  implementation's own `result_queue.get(timeout=5.0)` in `process_isolated_tts.py`, which has
  to wait out its full timeout before concluding "no message is ever coming" when the worker
  calls `os._exit()` before it can `put()` a result. That timeout is a tunable constant, not a
  structural cost of process isolation; a production version would likely set it much lower.
- The worker-concurrency cap is a `threading.BoundedSemaphore` in the parent process. It bounds
  how many children *this one Python process* spawns; it says nothing about multiple FastAPI
  worker processes each running their own instance of this class, which would need a
  cross-process bound (a filesystem lock, a shared counter, or simply sizing each process's cap
  down) if this were ever promoted.
- The crash simulation (`os._exit(139)`) is a clean, deliberate hard exit. It demonstrates that
  the parent correctly treats "process gone, no result in the queue" as a failure rather than
  hanging forever, but it does not reproduce an actual native segfault's side effects (e.g.
  partially-written shared memory) -- there is no way to manufacture a real one from Python to
  test against.
