import asyncio
import io

import pytest
from django.http import FileResponse, StreamingHttpResponse
from django.test import AsyncRequestFactory, RequestFactory

from flat_file_exporter.responses import BLOCK_SIZE, file_response, iter_file

# response.close() sends request_finished, whose receiver closes old database connections.
pytestmark = pytest.mark.django_db


class TrackedFile(io.BytesIO):
    """In-memory file that remembers whether it was closed and exposes ``size`` like a Django ``File``."""

    def __init__(self, data: bytes):
        super().__init__(data)
        self.size = len(data)
        self.closes = 0

    def close(self) -> None:
        self.closes += 1
        super().close()


async def _collect(iterator) -> list[bytes]:
    return [chunk async for chunk in iterator]


def test_wsgi_request_gets_file_response():
    tracked = TrackedFile(b"abc")
    response = file_response(RequestFactory().get("/"), tracked, "people.csv.zip", "application/zip")
    assert isinstance(response, FileResponse)
    assert not response.is_async
    assert b"".join(response.streaming_content) == b"abc"
    assert 'attachment; filename="people.csv.zip"' == response["Content-Disposition"]
    response.close()
    assert tracked.closed


def test_asgi_request_gets_async_streaming_response():
    data = b"x" * (BLOCK_SIZE * 2 + 10)
    tracked = TrackedFile(data)
    response = file_response(AsyncRequestFactory().get("/"), tracked, "relatório.xlsx", "application/xlsx")
    assert isinstance(response, StreamingHttpResponse)
    assert response.is_async
    assert response["Content-Type"] == "application/xlsx"
    assert response["Content-Length"] == str(len(data))
    assert response["Content-Disposition"].startswith("attachment; filename*=utf-8''relat")
    chunks = asyncio.run(_collect(response.streaming_content))
    assert [len(chunk) for chunk in chunks] == [BLOCK_SIZE, BLOCK_SIZE, 10]
    assert b"".join(chunks) == data
    assert tracked.closed


def test_asgi_response_without_size_has_no_content_length():
    plain = io.BytesIO(b"abc")
    response = file_response(AsyncRequestFactory().get("/"), plain, "a.csv", "text/csv")
    assert "Content-Length" not in response
    response.close()
    assert plain.closed


def test_asgi_response_closed_without_iterating_closes_file():
    tracked = TrackedFile(b"abc")
    response = file_response(AsyncRequestFactory().get("/"), tracked, "a.csv", "text/csv")
    response.close()
    assert tracked.closed


def test_iterator_closed_before_the_end_closes_file():
    tracked = TrackedFile(b"y" * (BLOCK_SIZE * 3))

    async def read_one_block_then_stop() -> bytes:
        iterator = iter_file(tracked)
        first = await anext(iterator)
        await iterator.aclose()
        return first

    assert len(asyncio.run(read_one_block_then_stop())) == BLOCK_SIZE
    assert tracked.closed
    assert tracked.closes == 1


def test_iterator_cancelled_closes_file():
    tracked = TrackedFile(b"z" * (BLOCK_SIZE * 3))

    async def cancel_while_streaming() -> None:
        started = asyncio.Event()

        async def consume() -> None:
            async for _chunk in iter_file(tracked, block_size=1):
                started.set()
                await asyncio.sleep(1)

        task = asyncio.create_task(consume())
        await started.wait()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(cancel_while_streaming())
    assert tracked.closed
