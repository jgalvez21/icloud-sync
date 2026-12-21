"""What went wrong, in terms the rest of the app can act on."""
import re
from enum import Enum
from pathlib import Path

class ErrorKind(Enum):
    OFFLINE = "offline"
    AUTH = "auth"
    NEEDS_RESYNC = "needs_resync"
    MASS_DELETE = "mass_delete"
    OTHER = "other"

class RcloneError(Exception):
    def __init__(self, kind, detail):
        self.kind, self.raw, self.detail = kind, detail, scrub(detail)     # raw is never shown or logged
        super().__init__(self.detail)

# Checked in order: without a network, sign-in errors mean nothing.
_PATTERNS = [
    (ErrorKind.OFFLINE, r"no such host|network is unreachable|no route to host|connection refused"
                        r"|connection reset|i/o timeout|tls handshake timeout|server misbehaving"
                        r"|temporary failure in name resolution|context deadline exceeded"),
    (ErrorKind.AUTH, r"trust token expired|invalid global session|missing pcs cookies|requestpcs:"
                     r"|http error 421|requires 2fa|please reauth"),
    (ErrorKind.MASS_DELETE, r"too many deletes|empty current path[12] listing"),
    (ErrorKind.NEEDS_RESYNC, r"must run --resync|cannot find prior path[12] or path[12] listings"),
]

def classify(text):
    for kind, pattern in _PATTERNS:
        if re.search(pattern, text, re.I):
            return kind
    return ErrorKind.OTHER

_SECRET = re.compile(
    r"""(["']?(?:cookies|trust_token|password|_auth_session|result)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,}]+)""", re.I)

def scrub(text):
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    text = re.sub(r"""(https?://[^/\s"']+)[^\s"']*""", r"\1", text)      # iCloud links carry access tokens
    text = _SECRET.sub(r"\1***", text)
    return re.sub(r"[\w.%+-]+@[\w-]+\.[\w.-]+", "<email>", text)

def explain(error):
    """One or two plain sentences for the user."""
    if isinstance(error, RcloneError):
        if error.kind is ErrorKind.OFFLINE:
            return "Can't reach iCloud. Check your connection and try again."
        if error.kind is ErrorKind.AUTH:
            return "Your iCloud sign-in has ended. Sign in again to continue."
        if "sizes differ" in error.detail:
            return "iCloud sent an incomplete file. This can happen with Pages, Numbers and Keynote files."
        return error.detail.splitlines()[0][:300]
    if isinstance(error, FileExistsError):
        return f"\u201c{error.args[0] if len(error.args) == 1 else Path(error.filename or '').name}\u201d already exists here."
    if isinstance(error, FileNotFoundError):
        return "That item is no longer here. Refresh and try again."
    if isinstance(error, OSError):
        return error.strerror or str(error)
    return str(error)
