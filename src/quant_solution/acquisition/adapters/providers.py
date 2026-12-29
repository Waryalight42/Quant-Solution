"""Compatibility entry points for one explicitly authorized metadata request."""

from .. import queries
from .metadata import doi, parse
from .transport import LIMIT, fetch

__all__ = ["LIMIT", "doi", "parse", "search"]


def search(provider: str, query: str, *, online: bool = False, api_key: str | None = None) -> dict:
    """Validate and return one JSON page. Use Queue for durable accounting."""
    from ..jobs import decode_page

    if online is not True:
        raise PermissionError("Network disabled")
    request = queries.plan(provider, query)
    page = decode_page(fetch(request, online=True, api_key=api_key))
    list(parse(provider, page))
    queries.next_cursor(provider, page, request.size)
    return page
