"""Writing files so that a power cut leaves either the old version or the new one, never half of it."""
import ctypes, os
from pathlib import Path

_libc = ctypes.CDLL(None, use_errno=True)

def flush(folder):
    """Wait until everything written to this disk is really on it."""
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if _libc.syncfs(handle):
            raise OSError(ctypes.get_errno(), "The disk couldn't save the files", str(folder))
    finally:
        os.close(handle)

def save(path, text, mode=0o600):
    path = Path(path)
    part = path.with_suffix(".part")
    with open(part, "w") as f:
        os.chmod(part, mode)
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    part.replace(path)
