"""
A TCP proxy between a Redis client and a real Redis server, for tests only, that injects the faults of a network: it
forwards (the default), accepts connections and answers nothing ('blackhole'), refuses connections, holds a command on
its way to the server, or loses or holds the reply to a command that it lets reach the server. It listens on 127.0.0.1,
on a port of its own, and runs its own event loop in a thread, so that it serves sync and async clients alike, and goes
on while the test's event loop waits.

It reads the commands each client sends and the replies the server sends back (RESP2 and RESP3), and pairs them in
order, as Redis answers them, so that a fault can name the command whose reply it is for. It records every command it
receives, so that a test can count them.

    with RedisFaultProxy(redis_url) as proxy:
        client = redis.Redis.from_url(proxy.url)
        lost = proxy.lose_reply(lambda command: command[0] == b'EVALSHA')   # the script runs; its reply never arrives
        ...
        assert lost.wait()
"""

import asyncio
import threading
import urllib.parse
from collections import deque
from collections.abc import Callable, Iterator
from typing import Any, cast

from tests.test_locking import STEP_TIMEOUT

Command = list[bytes]


class Fault:
    """
    What happens to the next command that `matches`: its reply is lost (the connection to the client is then closed,
    unless `close` is false, when it is only left out), or held until `release()`, or the command itself is held on its
    way to the server until `release()` ('delay'). `seen` is set once that command has reached the server, and
    `replied` once its reply, then in `reply`, came from the server.
    """

    def __init__(self, matches: Callable[[Command], bool], action: str, *, close: bool = True) -> None:
        self.matches = matches
        self.action = action
        self.close = close
        self.seen = threading.Event()
        self.replied = threading.Event()
        self.released = threading.Event()
        self.command: Command | None = None
        self.reply: Any = None

    def wait(self, timeout: float = STEP_TIMEOUT) -> bool:
        """Waits until the reply came from the server (and was lost, or is held)."""
        return self.replied.wait(timeout)

    def release(self) -> None:
        """Sends what is held on, and whatever came after it on its connection."""
        self.released.set()


class _Incomplete(Exception):
    pass


def _parse(buffer: bytes, start: int = 0) -> tuple[Any, int]:
    """One RESP2 or RESP3 value of `buffer` from `start`: the value (commands as lists of bytes) and where it ends."""
    end = buffer.find(b'\r\n', start)
    if end < 0:
        raise _Incomplete
    kind, line, after = buffer[start : start + 1], buffer[start + 1 : end], end + 2
    if kind in (b'+', b'-', b':', b'_', b',', b'#', b'('):
        return line, after
    if kind in (b'$', b'!', b'='):
        size = int(line)
        if size < 0:
            return None, after
        if len(buffer) < after + size + 2:
            raise _Incomplete
        return buffer[after : after + size], after + size + 2
    if kind in (b'*', b'~', b'>', b'%', b'|'):
        count = int(line)
        if count < 0:
            return None, after
        count *= 2 if kind in (b'%', b'|') else 1
        items = []
        for _ in range(count):
            item, after = _parse(buffer, after)
            items.append(item)
        if kind == b'|':  # attributes come before the value they describe
            _, after = _parse(buffer, after)
        return items, after
    raise ValueError(f'not RESP: {buffer[start:start + 20]!r}')


def _split(buffer: bytearray) -> Iterator[tuple[bytes, Any]]:
    """Takes the complete values off the front of `buffer`: each as its bytes and its parsed value."""
    while buffer:
        try:
            value, end = _parse(bytes(buffer))
        except _Incomplete:
            return
        raw = bytes(buffer[:end])
        del buffer[:end]
        yield raw, value


class RedisFaultProxy:
    """See the module's docstring. Use it as a context manager: it stops, and closes every connection, on exit."""

    def __init__(self, upstream_url: str) -> None:
        upstream = urllib.parse.urlsplit(upstream_url)
        self.upstream = (upstream.hostname or '127.0.0.1', upstream.port or 6379)
        self._upstream_url = upstream
        self.mode = 'forward'
        self.commands: list[Command] = []
        self.lock = threading.Lock()
        self.faults: list[Fault] = []
        self.connections = 0
        # While a fault's `matches` runs: the number of the connection that sent the command, counted from 1.
        self.sender = 0
        self.port = 0
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name='redis-fault-proxy', daemon=True)
        self._server: asyncio.base_events.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._handlers: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------------------------------------ the test's side

    def __enter__(self) -> 'RedisFaultProxy':
        self._thread.start()
        self._call(self._listen())
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._call(self._stop())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(STEP_TIMEOUT)
        self._loop.close()

    @property
    def url(self) -> str:
        """The URL of the upstream server, through this proxy."""
        return self._upstream_url._replace(netloc=self._netloc()).geturl()

    def _netloc(self) -> str:
        credentials = self._upstream_url.netloc.rpartition('@')[0]
        return f'{credentials}@127.0.0.1:{self.port}' if credentials else f'127.0.0.1:{self.port}'

    def blackhole(self) -> None:
        """From now on, what clients send goes nowhere, and nothing comes back: on every connection, old and new."""
        self.mode = 'blackhole'

    def forward(self) -> None:
        self.mode = 'forward'

    def refuse(self) -> None:
        """Stops listening, and closes every connection: a client that connects is refused."""
        self._call(self._stop())

    def accept(self) -> None:
        """Listens again, on the same port, after refuse()."""
        self._call(self._listen())

    def lose_reply(self, matches: Callable[[Command], bool], *, close: bool = True) -> Fault:
        """The next command that `matches` runs on the server, and its reply never reaches the client."""
        return self._add(Fault(matches, 'lose', close=close))

    def hold_reply(self, matches: Callable[[Command], bool]) -> Fault:
        """The next command that `matches` runs on the server; its reply waits until the fault is released."""
        return self._add(Fault(matches, 'hold'))

    def delay_command(self, matches: Callable[[Command], bool]) -> Fault:
        """The next command that `matches`: it reaches the server, and its reply the client, once it is released."""
        return self._add(Fault(matches, 'delay'))

    def count(self, name: str) -> int:
        """
        How many commands named `name` (case-insensitive) the proxy received: a command that it holds on its way to the
        server is counted already. In 'blackhole' mode it reads what it receives without recording it.
        """
        wanted = name.upper().encode()
        with self.lock:
            return sum(1 for command in self.commands if command and command[0].upper() == wanted)

    def _add(self, fault: Fault) -> Fault:
        with self.lock:
            self.faults.append(fault)
        return fault

    def _call(self, coroutine: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(STEP_TIMEOUT)

    # ------------------------------------------------------------------------------------------------ the proxy's side

    async def _listen(self) -> None:
        self._server = await asyncio.start_server(self._serve, '127.0.0.1', self.port, reuse_address=True)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        for writer in list(self._writers):
            writer.close()
        # Before Python 3.12.1, Server.wait_closed() does not wait for the handlers of the connections: stop them, and
        # wait until they have returned, so that none is left pending, nor its tasks' exceptions unretrieved, when the
        # proxy's loop stops.
        handlers = list(self._handlers)
        for handler in handlers:
            handler.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        if server is not None:
            await server.wait_closed()

    async def _serve(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        handler = cast('asyncio.Task[None]', asyncio.current_task())
        self._handlers.add(handler)
        try:
            await self._handle(client_reader, client_writer)
        finally:
            self._handlers.discard(handler)

    async def _handle(self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        number = self.connections
        self._writers.add(client_writer)
        try:
            if self.mode == 'blackhole':
                while await client_reader.read(65536):
                    pass
                return
            server_reader, server_writer = await asyncio.open_connection(*self.upstream)
        except OSError:
            client_writer.close()
            self._writers.discard(client_writer)
            return
        self._writers.add(server_writer)
        pending: deque[Fault | None] = deque()  # for each command forwarded, in order, its fault if it has one
        relays = [
            asyncio.ensure_future(self._upstream(client_reader, server_writer, pending, number)),
            asyncio.ensure_future(self._downstream(server_reader, client_writer, pending)),
        ]
        try:
            await asyncio.wait(relays, return_when=asyncio.FIRST_COMPLETED)  # one side closed, or failed
        finally:
            for writer in (client_writer, server_writer):
                writer.close()
                self._writers.discard(writer)
            for relay in relays:
                relay.cancel()
            outcomes = await asyncio.gather(*relays, return_exceptions=True)
        for outcome in outcomes:
            if not isinstance(outcome, OSError | asyncio.IncompleteReadError | _Closed | asyncio.CancelledError):
                raise cast(BaseException, outcome)  # a fault of the proxy itself: the relays only end with one of those

    async def _upstream(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, pending: deque, number: int
    ) -> None:
        buffer = bytearray()
        while True:
            data = await reader.read(65536)
            if not data:
                raise _Closed
            if self.mode == 'blackhole':
                continue
            buffer += data
            for raw, command in _split(buffer):
                with self.lock:
                    self.commands.append(command)
                    self.sender = number
                    fault = next((fault for fault in self.faults if fault.matches(command)), None)
                    if fault is not None:
                        self.faults.remove(fault)
                        fault.command = command
                pending.append(fault)
                if fault is not None and fault.action == 'delay':
                    while not fault.released.is_set():
                        await asyncio.sleep(0.001)
                writer.write(raw)
                await writer.drain()
                if fault is not None:
                    fault.seen.set()

    async def _downstream(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, pending: deque) -> None:
        buffer = bytearray()
        while True:
            data = await reader.read(65536)
            if not data:
                raise _Closed
            buffer += data
            for raw, value in _split(buffer):
                if isinstance(value, list) and raw[:1] == b'>':
                    fault = None  # a push message answers no command
                else:
                    fault = pending.popleft() if pending else None
                if self.mode != 'blackhole' and await self._passes(fault, value):
                    writer.write(raw)
                    await writer.drain()

    @staticmethod
    async def _passes(fault: Fault | None, reply: Any) -> bool:
        """Whether `reply` goes on to the client, once the fault of its command, if it has one, lets it."""
        if fault is None:
            return True
        fault.reply = reply
        fault.replied.set()
        if fault.action == 'lose':
            if fault.close:
                raise _Closed
            return False
        if fault.action == 'hold':
            while not fault.released.is_set():
                await asyncio.sleep(0.001)
        return True


class _Closed(Exception):
    pass
