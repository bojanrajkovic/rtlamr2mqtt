"""
Share one rtl_tcp stream between several rtlamr processes.

rtlamr decodes every protocol it's given on one thread, so several protocols at once can
outrun a core. Running one rtlamr per protocol spreads the work, but rtl_tcp serves one
client, so this server sits between them:

    rtl_tcp ──► RtlTcpFanout ─┬─► rtlamr -msgtype=idm
                              └─► rtlamr -msgtype=r900

rtl_tcp's protocol: the server sends a 12-byte header (b'RTL0', tuner type, gain count),
then raw 8-bit I/Q samples. Clients send 5-byte commands: a command byte and a big-endian
uint32 value (frequency, sample rate, gain, ...).
"""

import asyncio
import logging

from helpers import metrics
from helpers.config import split_rtltcp_host

logger = logging.getLogger('rtlamr2mqtt').getChild('fanout')

HEADER_LEN = 12
COMMAND_LEN = 5
BLOCK_SIZE = 64 * 1024
# 64 blocks of 64 KiB is about a second of samples at rtlamr's 2.36 MS/s
QUEUE_BLOCKS = 64


class _Client:  # pylint: disable=too-few-public-methods
    def __init__(self, writer: asyncio.StreamWriter, queue_blocks: int):
        self.writer = writer
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=queue_blocks)
        self.closed = False

    def close(self):
        """
        End the session: discard queued samples, wake the writer with an end marker, and
        abort the socket, since a client that stopped reading leaves the writer stuck in
        drain() with nothing else to wake it.
        """
        if self.closed:
            return
        self.closed = True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)
        self.writer.transport.abort()


class RtlTcpFanout:  # pylint: disable=too-many-instance-attributes
    """
    Serves rtl_tcp's stream to any number of local clients over one upstream connection.

    The upstream connection is open only while a client is connected, so rtl_tcp is free
    for tickle_rtl_tcp() between rtlamr sessions. A command is forwarded only when it
    changes the value last sent upstream, so identical rtlamr processes tune the dongle
    once. When a client's queue fills, the fan-out disconnects it so it can't stall the
    others. rtlamr exits on the closed connection, and MeterReader restarts it.

    shortcut: with a remote rtltcp_host, the watchdog's tickle_rtl_tcp() can run before
    the last client's teardown closes the upstream connection, and then never reaches
    rtl_tcp. Add a close-and-wait call before the tickle if remote setups use the fan-out.
    """

    def __init__(self, upstream: str, listen_port: int, queue_blocks: int = QUEUE_BLOCKS):
        host, port = split_rtltcp_host(upstream)
        self._upstream_host = host
        self._upstream_port = int(port or 1234)
        self._listen_port = listen_port
        self._queue_blocks = queue_blocks
        self._server: asyncio.Server | None = None
        self._lock = asyncio.Lock()
        self._clients: set[_Client] = set()
        self._up_writer: asyncio.StreamWriter | None = None
        self._pump: asyncio.Task | None = None
        self._header = b''
        self._last_values: dict[int, bytes] = {}
        self.dropped_clients = 0

    @property
    def port(self) -> int:
        return self._server.sockets[0].getsockname()[1]

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def start(self):
        self._server = await asyncio.start_server(self._serve, '127.0.0.1', self._listen_port)
        logger.info(
            'Sharing rtl_tcp at %s:%d on 127.0.0.1:%d',
            self._upstream_host, self._upstream_port, self.port,
        )

    async def close(self):
        if self._server is not None:
            self._server.close()
        for client in list(self._clients):
            client.close()
        async with self._lock:
            await self._disconnect()

    async def _connect(self):
        # Bounded, since _serve holds the lock: a remote rtl_tcp that drops SYNs would
        # otherwise stall every other client and close() for the kernel's connect timeout
        async with asyncio.timeout(10):
            reader, writer = await asyncio.open_connection(
                self._upstream_host, self._upstream_port)
            try:
                self._header = await reader.readexactly(HEADER_LEN)
            except BaseException:
                writer.close()
                raise
        self._up_writer = writer
        self._last_values = {}
        self._pump = asyncio.create_task(self._broadcast(reader))
        logger.info('Connected to rtl_tcp')

    async def _disconnect(self):
        if self._pump is not None:
            self._pump.cancel()
            await asyncio.gather(self._pump, return_exceptions=True)
            self._pump = None
        if self._up_writer is not None:
            self._up_writer.close()
            self._up_writer = None
            logger.info('Disconnected from rtl_tcp')

    async def _broadcast(self, reader: asyncio.StreamReader):
        # Samples are interleaved I/Q byte pairs, and a read can end mid-pair. Send only
        # whole pairs, so a client joining between blocks starts on an I byte.
        carry = b''
        try:
            while data := await reader.read(BLOCK_SIZE):
                block = carry + data
                cut = len(block) - len(block) % 2
                block, carry = block[:cut], block[cut:]
                if not block:
                    continue
                for client in list(self._clients):
                    try:
                        client.queue.put_nowait(block)
                    except asyncio.QueueFull:
                        logger.warning('A client fell behind rtl_tcp, disconnecting it')
                        self.dropped_clients += 1
                        metrics.FANOUT_DROPPED_CLIENTS.inc()
                        self._clients.discard(client)
                        client.close()
        except ConnectionError as e:
            logger.warning('rtl_tcp connection failed: %s', e)
        logger.warning('rtl_tcp closed the connection, disconnecting %d client(s)',
                       len(self._clients))
        for client in list(self._clients):
            client.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        client = _Client(writer, self._queue_blocks)
        async with self._lock:
            if self._pump is None or self._pump.done():
                await self._disconnect()
                try:
                    await self._connect()
                except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError) as e:
                    logger.error('Cannot reach rtl_tcp at %s:%d: %s',
                                 self._upstream_host, self._upstream_port, e)
                    writer.close()
                    return
            self._clients.add(client)
            metrics.FANOUT_CLIENTS.set(len(self._clients))

        commands = asyncio.create_task(self._forward_commands(reader, client))
        try:
            writer.write(self._header)
            while (block := await client.queue.get()) is not None:
                writer.write(block)
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            commands.cancel()
            await asyncio.gather(commands, return_exceptions=True)
            writer.close()
            async with self._lock:
                self._clients.discard(client)
                metrics.FANOUT_CLIENTS.set(len(self._clients))
                if not self._clients:
                    await self._disconnect()

    async def _forward_commands(self, reader: asyncio.StreamReader, client: _Client):
        try:
            while True:
                command = await reader.readexactly(COMMAND_LEN)
                last = self._last_values.get(command[0])
                if last == command[1:]:
                    continue
                if last is not None:
                    # The clients disagree on a dongle setting and will retune it against
                    # each other, e.g. rtlamr processes with different -centerfreq
                    logger.warning(
                        'rtl_tcp command %d changed from %d to %d',
                        command[0], int.from_bytes(last), int.from_bytes(command[1:]),
                    )
                self._last_values[command[0]] = command[1:]
                if self._up_writer is not None:
                    self._up_writer.write(command)
                    await self._up_writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            # The client hung up; end its session
            client.close()
