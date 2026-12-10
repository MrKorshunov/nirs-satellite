"""Monotonic deadlines and process isolation for planning computations."""

import multiprocessing as mp
import pickle
from dataclasses import dataclass
from math import inf, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from traceback import format_exc


POLL_SECONDS = 0.02
REAP_GRACE_SECONDS = 0.25


class DeadlineExceeded(TimeoutError):
    pass


@dataclass(frozen=True)
class Deadline:
    end: float

    @classmethod
    def after(cls, seconds: float | None):
        if seconds is None:
            return cls(inf)
        if not isfinite(seconds) or seconds <= 0:
            raise ValueError("the wall-clock budget must be positive and finite")
        return cls(perf_counter() + seconds)

    def remaining(self) -> float:
        return max(0.0, self.end - perf_counter())

    def check(self) -> None:
        if self.remaining() == 0:
            raise DeadlineExceeded("monotonic deadline reached")

    def portion(self, seconds: float | None):
        return self if seconds is None else Deadline(min(self.end, perf_counter() + seconds))


class WorkerClock:
    """Write complete messages atomically so a killed worker cannot block a reader."""

    def __init__(self, directory: Path, deadline: Deadline):
        self.directory = directory
        self.deadline = deadline
        self.index = 0

    def emit(self, kind, value=None, *, stamp=None):
        path = self.directory / f"{self.index:06}.pkl"
        temporary = path.with_suffix(".tmp")
        with temporary.open("wb") as stream:
            pickle.dump((kind, perf_counter() if stamp is None else stamp, value), stream)
        temporary.replace(path)
        self.index += 1

    def measure(self, name, function, *args, **kwargs):
        begin = perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            self.emit("phase", (name, perf_counter() - begin))


def _worker(directory, deadline, function, args):
    clock = WorkerClock(directory, deadline)
    try:
        deadline.check()
        result = function(clock, *args)
        deadline.check()
        clock.emit("result", result)
    except DeadlineExceeded as exc:
        clock.emit("deadline", str(exc))
    except Exception:
        clock.emit("error", format_exc())


@dataclass(frozen=True)
class Supervised:
    result: object
    checkpoint: object
    trace: tuple
    native_calls: tuple
    phases: dict
    status: str
    reason: str | None
    started_at: float
    decision_s: float
    cleanup_s: float
    overall_s: float
    exitcode: int | None
    forced: bool
    native_incumbent: object = None
    verified_seed: object = None


def supervise(function, args: tuple, seconds: float | None, *, stop_after_native_incumbent=False) -> Supervised:
    """Own one spawn worker. The worker may use native threads, never child processes."""
    begin = perf_counter()
    deadline = Deadline.after(seconds)
    with TemporaryDirectory(prefix="rocha-deadline-") as directory_name:
        directory = Path(directory_name)
        process = mp.get_context("spawn").Process(
            target=_worker, args=(directory, deadline, function, args), daemon=True,
        )
        index = 0
        native_end = None
        result = checkpoint = native_incumbent = verified_seed = reason = None
        trace = []
        native_calls = []
        phases = {}
        status = "external_limit"
        forced = False
        try:
            if deadline.remaining() > 0:
                process.start()
                while True:
                    now = perf_counter()
                    # Check the overall deadline before consuming a new result.
                    if now >= deadline.end:
                        reason = "planning deadline reached"
                        break
                    file = directory / f"{index:06}.pkl"
                    if file.exists():
                        with file.open("rb") as stream:
                            kind, stamp, value = pickle.load(stream)
                        index += 1
                        if perf_counter() >= deadline.end or stamp >= deadline.end:
                            reason = "planning message received after the deadline"
                            break
                        if native_end is not None and stamp >= native_end:
                            reason = "native solve missed its deadline"
                            break
                        if kind == "solve_started":
                            native_end = min(value, deadline.end)
                            native_calls.append({"start_s": stamp - begin,
                                                 "deadline_s": native_end - begin if isfinite(native_end) else None,
                                                 "finished_s": None})
                        elif kind == "solve_finished":
                            native_end = None
                            native_calls[-1]["finished_s"] = stamp - begin
                        elif kind == "checkpoint":
                            checkpoint = value
                            if getattr(getattr(value, "solver", None), "status", None) == "verified_seed":
                                verified_seed = value
                        elif kind == "native_incumbent":
                            native_incumbent = value
                            if stop_after_native_incumbent:
                                reason = "diagnostic stop after verified native incumbent"
                                break
                        elif kind == "step":
                            trace.append(value)
                        elif kind == "phase":
                            name, elapsed = value
                            phases[name] = phases.get(name, 0.0) + elapsed
                        elif kind in {"result", "deadline", "error"}:
                            if kind == "result":
                                result, status = value, "completed"
                            elif kind == "deadline":
                                reason = value
                            else:
                                status, reason = "worker_error", value
                            break
                        continue
                    end = min(deadline.end, native_end or deadline.end)
                    if not process.is_alive():
                        # The rename may have happened between the first lookup and exit.
                        if file.exists():
                            continue
                        status = "worker_error"
                        reason = f"worker exited without a result (exitcode {process.exitcode})"
                        break
                    if now >= end:
                        reason = "native solve missed its deadline"
                        break
                    process.join(min(POLL_SECONDS, end - now))
            else:
                reason = "planning deadline reached before spawn"
        except (OSError, EOFError, pickle.UnpicklingError) as exc:
            result, status, reason = None, "worker_error", str(exc)
        finally:
            decided = perf_counter()
            exitcode = None
            if process.pid is not None:
                if status in {"completed", "worker_error"}:
                    process.join(REAP_GRACE_SECONDS)
                if process.is_alive():
                    forced = True
                    process.terminate()
                    process.join(REAP_GRACE_SECONDS)
                    if process.is_alive():
                        process.kill()
                        process.join()
                exitcode = process.exitcode
            process.close()
        reaped = perf_counter()
        if status == "completed" and not forced and exitcode != 0:
            result, status, reason = None, "worker_error", f"worker exitcode {exitcode} after result"
    return Supervised(result, checkpoint, tuple(trace), tuple(native_calls), phases, status, reason, begin, decided - begin,
                      reaped - decided, perf_counter() - begin, exitcode, forced, native_incumbent, verified_seed)
