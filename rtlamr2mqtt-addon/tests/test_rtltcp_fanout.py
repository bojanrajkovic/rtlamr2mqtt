import asyncio
import struct

import pytest

from rtltcp_fanout import RtlTcpFanout

HEADER = b'RTL0' + struct.pack('>II', 5, 29)


def command(cmd: int, value: int) -> bytes:
    return struct.pack('>BI', cmd, value)


class FakeRtlTcp:
    """Accepts one client at a time, like rtl_tcp: sends the header, then samples on demand."""

    def __init__(self):
        self.commands: list[bytes] = []
        self.connections = 0
        self.connected = asyncio.Event()
        self.disconnected = asyncio.Event()
        self._writer: asyncio.StreamWriter | None = None
        self._server: asyncio.Server | None = None
        self.port = 0

    async def start(self):
        self._server = await asyncio.start_server(self._handle, '127.0.0.1', 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer):
        self.connections += 1
        self.disconnected.clear()
        self._writer = writer
        writer.write(HEADER)
        await writer.drain()
        self.connected.set()
        try:
            while True:
                self.commands.append(await reader.readexactly(5))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        self._writer = None
        self.connected.clear()
        self.disconnected.set()
        writer.close()

    async def send(self, data: bytes):
        self._writer.write(data)
        await self._writer.drain()

    def hang_up(self):
        self._writer.close()

    async def close(self):
        self._server.close()


@pytest.fixture
async def upstream():
    fake = FakeRtlTcp()
    await fake.start()
    yield fake
    await fake.close()


@pytest.fixture
async def fanout(upstream):
    fan = RtlTcpFanout(f'127.0.0.1:{upstream.port}', listen_port=0)
    await fan.start()
    yield fan
    await fan.close()


async def connect(fan: RtlTcpFanout):
    reader, writer = await asyncio.open_connection('127.0.0.1', fan.port)
    assert await asyncio.wait_for(reader.readexactly(12), 2) == HEADER
    return reader, writer


async def wait_for(predicate, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


class TestSamples:
    async def test_every_client_gets_the_header_and_the_same_samples(self, fanout, upstream):
        a_reader, a_writer = await connect(fanout)
        b_reader, b_writer = await connect(fanout)
        await wait_for(lambda: fanout.client_count == 2)

        await upstream.send(b'\x01\x02\x03\x04')

        assert await asyncio.wait_for(a_reader.readexactly(4), 2) == b'\x01\x02\x03\x04'
        assert await asyncio.wait_for(b_reader.readexactly(4), 2) == b'\x01\x02\x03\x04'
        assert upstream.connections == 1
        a_writer.close()
        b_writer.close()

    async def test_a_client_that_stops_reading_is_dropped_and_the_rest_keep_going(self, upstream):
        fan = RtlTcpFanout(f'127.0.0.1:{upstream.port}', listen_port=0, queue_blocks=4)
        await fan.start()
        try:
            _, stuck_writer = await connect(fan)
            live_reader, live_writer = await connect(fan)
            await wait_for(lambda: fan.client_count == 2)

            block = b'\x00' * 65536
            received = 0

            async def read_live():
                nonlocal received
                while True:
                    received += len(await live_reader.read(65536))

            reading = asyncio.create_task(read_live())
            # Enough to fill the stuck client's socket buffers and then its queue
            for _ in range(400):
                await upstream.send(block)
                if fan.client_count == 1:
                    break
            await wait_for(lambda: fan.client_count == 1)
            await upstream.send(b'\x07' * 10)
            await wait_for(lambda: received >= 10)
            reading.cancel()
            assert fan.dropped_clients == 1
            stuck_writer.close()
            live_writer.close()
        finally:
            await fan.close()


class TestCommands:
    async def test_a_repeated_command_reaches_rtl_tcp_once(self, fanout, upstream):
        _, a_writer = await connect(fanout)
        _, b_writer = await connect(fanout)

        a_writer.write(command(1, 912_600_155))
        b_writer.write(command(1, 912_600_155))
        b_writer.write(command(2, 2_359_296))
        await a_writer.drain()
        await b_writer.drain()

        await wait_for(lambda: len(upstream.commands) == 2)
        await asyncio.sleep(0.05)
        assert upstream.commands == [command(1, 912_600_155), command(2, 2_359_296)]
        a_writer.close()
        b_writer.close()

    async def test_a_changed_value_is_forwarded_with_a_warning(self, fanout, upstream, caplog):
        _, writer = await connect(fanout)
        writer.write(command(1, 912_600_155) + command(1, 912_380_000))
        await writer.drain()

        await wait_for(lambda: len(upstream.commands) == 2)
        assert upstream.commands[-1] == command(1, 912_380_000)
        assert 'rtl_tcp command 1 changed from 912600155 to 912380000' in caplog.text
        writer.close()


class TestUpstreamLifecycle:
    async def test_rtl_tcp_is_free_until_a_client_connects_and_after_the_last_leaves(
        self, fanout, upstream,
    ):
        # tickle_rtl_tcp needs rtl_tcp to itself between rtlamr sessions
        assert upstream.connections == 0

        _, writer = await connect(fanout)
        assert upstream.connections == 1
        writer.close()

        await asyncio.wait_for(upstream.disconnected.wait(), 2)
        await wait_for(lambda: fanout.client_count == 0)

    async def test_a_new_session_tunes_rtl_tcp_again(self, fanout, upstream):
        _, writer = await connect(fanout)
        writer.write(command(1, 912_600_155))
        await writer.drain()
        await wait_for(lambda: len(upstream.commands) == 1)
        writer.close()
        await asyncio.wait_for(upstream.disconnected.wait(), 2)

        _, writer = await connect(fanout)
        writer.write(command(1, 912_600_155))
        await writer.drain()
        await wait_for(lambda: len(upstream.commands) == 2)
        writer.close()

    async def test_rtl_tcp_hanging_up_disconnects_every_client(self, fanout, upstream):
        a_reader, a_writer = await connect(fanout)
        b_reader, b_writer = await connect(fanout)
        await wait_for(lambda: fanout.client_count == 2)

        upstream.hang_up()

        assert await asyncio.wait_for(a_reader.read(), 2) == b''
        assert await asyncio.wait_for(b_reader.read(), 2) == b''
        a_writer.close()
        b_writer.close()

    async def test_a_client_is_refused_when_rtl_tcp_is_down(self, upstream):
        await upstream.close()
        fan = RtlTcpFanout(f'127.0.0.1:{upstream.port}', listen_port=0)
        await fan.start()
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', fan.port)
            assert await asyncio.wait_for(reader.read(), 2) == b''
            writer.close()
        finally:
            await fan.close()


class TestSampleAlignment:
    async def test_a_client_joining_mid_stream_starts_on_an_i_sample(self, fanout, upstream):
        # Samples are interleaved I/Q byte pairs. A read can return an odd number of bytes,
        # and a client that joins after one must not start on a Q byte.
        a_reader, a_writer = await connect(fanout)
        await upstream.send(b'\x01\x02\x03')
        assert await asyncio.wait_for(a_reader.readexactly(2), 2) == b'\x01\x02'

        b_reader, b_writer = await connect(fanout)
        await wait_for(lambda: fanout.client_count == 2)
        await upstream.send(b'\x04\x05')

        assert await asyncio.wait_for(b_reader.readexactly(2), 2) == b'\x03\x04'
        a_writer.close()
        b_writer.close()
