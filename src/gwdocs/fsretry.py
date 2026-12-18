"""Retry file operations that Windows denies for a moment."""

import time
from collections.abc import Callable, Iterable

# Seconds to wait before each retry of a swap rename that Windows denied: antivirus scanners and the
# search indexer briefly lock freshly written files.
RENAME_RETRY_DELAYS = (0.5, 1, 2, 4, 8)


def retry_on_permission_error[T](operation: Callable[[], T], delays: Iterable[float]) -> T:
    """Run `operation`, retrying it after each delay while it raises PermissionError; the last error propagates."""
    for delay in (*delays, None):
        try:
            return operation()
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)
