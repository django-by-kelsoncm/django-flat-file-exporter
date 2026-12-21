"""Download responses that do not buffer the whole file in memory, under WSGI or ASGI.

Django reads a synchronous ``FileResponse`` fully into memory when served under ASGI, and consumes an asynchronous
iterator fully when served under WSGI. :func:`file_response` picks the right kind of response for the request.
"""

from collections.abc import AsyncIterator
from typing import IO

from asgiref.sync import sync_to_async
from django.core.handlers.asgi import ASGIRequest
from django.http import FileResponse, HttpRequest, HttpResponseBase, StreamingHttpResponse
from django.utils.http import content_disposition_header

BLOCK_SIZE = 64 * 1024


async def iter_file(file: IO[bytes], block_size: int = BLOCK_SIZE) -> AsyncIterator[bytes]:
    """Yield ``file`` in blocks of ``block_size`` bytes, reading in a worker thread; always close the file at the end.

    The file is closed in ``finally``, so it is also closed when the client disconnects (the iterator is cancelled or
    closed before the end).
    """
    read = sync_to_async(file.read, thread_sensitive=False)
    try:
        while chunk := await read(block_size):
            yield chunk
    finally:
        file.close()


def _size(file: IO[bytes]) -> int | None:
    size = getattr(file, "size", None)
    return size if isinstance(size, int) else None


def file_response(request: HttpRequest, file: IO[bytes], name: str, content_type: str) -> HttpResponseBase:
    """Download response for ``file`` as an attachment called ``name``.

    Under WSGI it is a ``FileResponse``; under ASGI, a ``StreamingHttpResponse`` over :func:`iter_file`. In both cases
    the file is closed when the response is closed, even if it was never read.
    """
    if not isinstance(request, ASGIRequest):
        return FileResponse(file, as_attachment=True, filename=name, content_type=content_type)
    response = StreamingHttpResponse(iter_file(file), content_type=content_type)
    response["Content-Disposition"] = content_disposition_header(True, name)
    size = _size(file)
    if size is not None:
        response["Content-Length"] = str(size)
    # The iterator closes the file when it runs to the end or is closed; this also covers a response that is never
    # iterated (e.g. the client goes away before the first block). Closing a file twice is harmless.
    response._resource_closers.append(file.close)
    return response
