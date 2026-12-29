"""One bounded HTTPS request. The caller owns scheduling, budgets and retries."""

import re
import ssl
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPResponse, HTTPSConnection, IncompleteRead
from time import monotonic

from ..queries import Request, plan

LIMIT = 2_000_000


class TransientError(OSError):
    """A caller may retry after checking both its budget and this delay in seconds."""

    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = float(retry_after)


def _retry_after(header: str | None) -> float:
    if not header or len(header) > 128:
        return 0.0
    header = header.strip()
    if re.fullmatch(r"[0-9]{1,10}", header):
        return float(header)
    try:
        when = parsedate_to_datetime(header)
        return max(0.0, (when - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _check_time(connection: HTTPSConnection, deadline: float) -> None:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    if connection.sock is not None:
        connection.sock.settimeout(remaining)


def _read(
    response: HTTPResponse, connection: HTTPSConnection, deadline: float, limit: int
) -> bytes:
    encoding = response.getheader("Content-Encoding")
    if encoding and encoding.lower() != "identity":
        raise ValueError("Unexpected metadata encoding")
    media = response.getheader("Content-Type")
    if media:
        mime = media.partition(";")[0].strip().lower()
        if mime != "application/json" and not mime.endswith("+json"):
            raise ValueError("Expected JSON metadata")
    length = response.getheader("Content-Length")
    transfer = response.getheader("Transfer-Encoding")
    if transfer and (length is not None or transfer.lower() != "chunked"):
        raise ValueError("Ambiguous metadata framing")
    expected = None
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,20}", length):
            raise ValueError("Invalid metadata length")
        expected = int(length)
        if expected > limit:
            raise ValueError("Metadata page too large")

    data = bytearray()
    ceiling = limit if expected is None else expected
    while len(data) < ceiling:
        _check_time(connection, deadline)
        amount = min(65_536, ceiling - len(data))
        chunk = response.read1(amount)
        if not chunk:
            break
        if len(chunk) > amount:
            raise ValueError("Metadata page too large")
        data.extend(chunk)

    _check_time(connection, deadline)
    if expected is None and len(data) == limit:
        # Do not spend an extra byte of the caller's budget probing for EOF.
        raise ValueError("Cannot confirm end of metadata within byte budget")
    if expected is not None and len(data) != expected:
        raise IncompleteRead(b"")
    return bytes(data)


def fetch(
    request: Request,
    *,
    online: bool = False,
    max_bytes: int = LIMIT,
    timeout: float = 10,
    api_key: str | None = None,
) -> bytes:
    """Fetch one planned page only with explicit consent. Never follow redirects."""
    if online is not True:
        raise PermissionError("Network disabled")
    if type(request) is not Request:
        raise ValueError("Expected a planned request")
    if type(max_bytes) is not int or not 1 <= max_bytes <= LIMIT:
        raise ValueError("Invalid response byte budget")
    if type(timeout) not in (int, float) or not 0 < timeout <= 86_400:
        raise ValueError("Timeout must be positive and at most one day")

    # A public dataclass can be reconstructed with a substituted endpoint.
    safe = plan(request.provider, request.query, cursor=request.cursor, size=request.size)
    if request != safe:
        raise ValueError("Request does not match its plan")
    headers = {"User-Agent": "QuantSolution/0.1", "Accept": "application/json"}
    if api_key is not None:
        if safe.provider != "openalex":
            raise ValueError("API keys are supported only for OpenAlex")
        if type(api_key) is not str or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,512}={0,2}", api_key):
            raise ValueError("Invalid API key")
        headers["Authorization"] = f"Bearer {api_key}"
    elif safe.provider == "openalex" and safe.cursor != "*":
        raise PermissionError("OpenAlex continuation requires an explicit API key")

    deadline = monotonic() + timeout
    failure: OSError
    try:
        connection = HTTPSConnection(safe.host, timeout=timeout)
        try:
            connection.request("GET", safe.path, headers=headers)
            _check_time(connection, deadline)
            response = connection.getresponse()
            try:
                status = response.status
                if status == 200:
                    return _read(response, connection, deadline, max_bytes)
                message = f"{safe.provider} returned HTTP {status}"
                if status in (408, 425, 429, 500, 502, 503, 504):
                    delay = _retry_after(response.getheader("Retry-After"))
                    failure = TransientError(message, delay)
                else:
                    failure = OSError(message)
            finally:
                response.close()
        finally:
            connection.close()
    except ssl.SSLError:
        failure = OSError("TLS connection failed")
    except (OSError, IncompleteRead):
        failure = TransientError("Provider connection interrupted")
    except HTTPException:
        failure = OSError("Invalid provider response")
    # Keep upstream exception messages and response text out of caller logs.
    raise failure
