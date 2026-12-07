"""atomic_io: write a file so a reader sees the old content or the new content, never half of either.

The data goes to a temp file in the same folder, is flushed and fsynced, then os.replace moves it over the target.
On Windows os.replace can fail with PermissionError while another process has the target open (a sync client, an
antivirus scan), so it is retried. A permanent failure removes the temp file and re-raises.
"""
import os
import tempfile
import time
from pathlib import Path

REPLACE_RETRIES = 5     # extra attempts after the first os.replace (six attempts in all)
REPLACE_WAIT_S = 0.05


def atomic_write(path, data):
    """Replace the file at path with data (str is written as UTF-8, bytes as they are)."""
    path = Path(path)
    payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(REPLACE_RETRIES + 1):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == REPLACE_RETRIES:
                    raise
                time.sleep(REPLACE_WAIT_S)
    except BaseException:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        raise
