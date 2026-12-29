"""In-process REST-style dispatch for a trusted local UI. No socket or HTTP server."""

from .tools import MAX_BYTES, Tools, decode


def dispatch(tools: Tools, method: str, path: str, body: bytes = b"") -> tuple[int, dict]:
    """Use exact routes. Callers supply raw JSON bytes and manage their own UI."""
    if type(method) is not str or type(path) is not str or type(body) is not bytes:
        return 400, {"error": "invalid_request"}
    if len(body) > MAX_BYTES:
        return 413, {"error": "request_too_large"}
    if path == "/v1/tools":
        if method != "GET":
            return 405, {"error": "method_not_allowed"}
        if body:
            return 400, {"error": "invalid_request"}
        return 200, {"tools": tools.list_tools()}
    routes = {"/v1/tools/" + name: name for name in tools.allow}
    if path not in routes:
        return 404, {"error": "not_found"}
    if method != "POST":
        return 405, {"error": "method_not_allowed"}
    try:
        return 200, tools.call(routes[path], decode(body))
    except ValueError:
        return 400, {"error": "invalid_request"}
    except PermissionError:
        return 403, {"error": "unavailable"}
    except Exception:  # noqa: BLE001 - keep local paths and exception data out of responses
        return 500, {"error": "tool_failed"}
