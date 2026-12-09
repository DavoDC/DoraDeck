"""atomic_io: write a file so a reader sees the old content or the new content, never half of either.

The data goes to a temp file in the same folder, is flushed and fsynced, then os.replace moves it over the target.
On Windows os.replace can fail with PermissionError while another process has the target open (a sync client, an
antivirus scan), so it is retried. A permanent failure removes the temp file and re-raises.
"""
import os
import tempfile
import time
from pathlib import Path

REPLACE_WAITS_S = (0.1, 0.2, 0.3, 0.4, 0.5, 0.5)  # backoff between os.replace attempts: 2.0 s in total (seven attempts)


def atomic_write(path, data):
    """Replace the file at path with data (str is written as UTF-8, bytes as they are)."""
    path = Path(path)
    if isinstance(data, str):
        payload = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray)):
        payload = bytes(data)
    else:
        raise TypeError(f"atomic_write takes str or bytes, got {type(data).__name__}")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        for wait in (*REPLACE_WAITS_S, None):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:   # a failed cleanup must not replace the original error
            pass
        raise
