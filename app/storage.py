"""Atomic publication with bounded retries for Windows file sharing conflicts."""
import os
import time


def publish(source, target):
    for delay in (0.02, 0.05, 0.1, 0.2, 0.4, None):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)
