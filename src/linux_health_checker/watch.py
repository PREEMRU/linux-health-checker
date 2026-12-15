import os
import signal
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from select import POLLIN, poll


@contextmanager
def watch_stop():
    """Wake the main thread's wait when a stop signal arrives."""
    stopped = False
    reader, writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)

    def request_stop(_signum, _frame):
        nonlocal stopped
        if not stopped:
            stopped = True
            os.write(writer, b"\0")

    with ExitStack() as cleanup:
        cleanup.callback(os.close, reader)
        cleanup.callback(os.close, writer)
        waiter = poll()
        waiter.register(reader, POLLIN)

        def wait(seconds):
            waiter.poll(seconds * 1_000)

        for signum in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(signum, request_stop)
            cleanup.callback(signal.signal, signum, previous)
        yield lambda: stopped, wait


def run_watch(
    run_once: Callable[[], int],
    interval: int,
    stopped: Callable[[], bool],
    wait: Callable[[int], None],
) -> int:
    while not stopped():
        code = run_once()
        if code == 4:
            return code
        if not stopped():
            wait(interval)
    return 0
