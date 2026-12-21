"""Bounded execution for probes and exports on the detector load path."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class OperationTimeout(TimeoutError):
    """Raised when a bounded operation did not finish in time."""


def call_with_timeout(
    func: Callable[[], T], timeout: float | None, description: str
) -> T:
    """Run a callable on a worker thread and stop waiting after timeout seconds.

    A worker that ignores the deadline keeps running in the background; the
    caller only stops waiting for it, which is what keeps a hung probe or
    export from holding up detector startup.

    Args:
        func: The callable to run
        timeout: Seconds to wait, or a value <= 0 to run without a deadline
        description: What is being run, used in the timeout message

    Returns:
        Whatever func returns

    Raises:
        OperationTimeout: If func did not finish before the deadline
    """
    if timeout is None or timeout <= 0:
        return func()

    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="detector-adapt")
    future = executor.submit(func)

    try:
        return future.result(timeout=timeout)
    except FuturesTimeoutError as err:
        raise OperationTimeout(
            f"{description} did not finish within {timeout:g} seconds"
        ) from err
    finally:
        executor.shutdown(wait=False)
