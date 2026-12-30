"""Cancelled CDN downloads must hand their share of the connection window back."""

from __future__ import annotations

import asyncio

from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.errors import ErrorCodes
from h2.events import DataReceived, RequestReceived, StreamEnded, StreamReset

from tests.test_h2_cdn_native_passthrough import (
    _HOST,  # pyright: ignore[reportPrivateUsage]
    _h2_session,  # pyright: ignore[reportPrivateUsage]
)

# Together more than the 16 MiB connection window, at 2 MiB in flight each
_CANCELLED = 10

# Lets the bridge read everything Roblox has sent so far
_QUEUE_SECONDS = 0.1
_PAYLOAD = b'x' * (1024 * 1024)


async def _serve_downloads(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Send every request 4 MiB as fast as its flow control windows allow."""
    connection = H2Connection(H2Configuration(client_side=False))
    connection.initiate_connection()
    remaining: dict[int, int] = {}
    while data := await reader.read(65536):
        for event in connection.receive_data(data):
            if isinstance(event, RequestReceived):
                connection.send_headers(event.stream_id, [(b':status', b'200')])
                remaining[event.stream_id] = 4
            elif isinstance(event, StreamReset):
                remaining.pop(event.stream_id, None)

        # Whole chunks only, to keep the arithmetic of what is in flight simple
        for stream, chunks in list(remaining.items()):
            left = chunks
            while left and connection.local_flow_control_window(stream) >= len(_PAYLOAD):
                left -= 1
                for start in range(0, len(_PAYLOAD), 16384):
                    end = not left and start + 16384 == len(_PAYLOAD)
                    connection.send_data(stream, _PAYLOAD[start : start + 16384], end_stream=end)
            remaining[stream] = left
            if not left:
                del remaining[stream]
        writer.write(connection.data_to_send())
        await writer.drain()
    writer.close()


def test_downloads_continue_after_many_cancelled_ones() -> None:
    async def run() -> int:
        async with _h2_session(_serve_downloads) as (reader, writer):
            client = H2Connection()
            client.initiate_connection()

            async def exchange() -> list[object]:
                writer.write(client.data_to_send())
                await writer.drain()
                data = await asyncio.wait_for(reader.read(65536), timeout=5)
                assert data
                return list(client.receive_data(data))

            def request() -> int:
                stream = client.get_next_available_stream_id()
                client.send_headers(
                    stream,
                    [
                        (b':method', b'GET'),
                        (b':scheme', b'https'),
                        (b':authority', _HOST.encode()),
                        (b':path', b'/asset'),
                    ],
                    end_stream=True,
                )
                return stream

            # Cancel while the bridge holds data the client has no window for
            for _ in range(_CANCELLED):
                stream = request()
                while client.remote_flow_control_window(stream):
                    await exchange()
                await asyncio.sleep(_QUEUE_SECONDS)
                client.reset_stream(stream, ErrorCodes.CANCEL)
                client.increment_flow_control_window(65535)

            # The next download needs the connection window of the cancelled ones
            stream = request()
            received = 0
            while True:
                for event in await exchange():
                    if not isinstance(event, (DataReceived, StreamEnded)):
                        continue
                    if event.stream_id == stream and isinstance(event, StreamEnded):
                        return received
                    if isinstance(event, DataReceived):
                        received += len(event.data)
                        client.acknowledge_received_data(
                            event.flow_controlled_length, event.stream_id
                        )

    assert asyncio.run(run()) == 4 * len(_PAYLOAD)
