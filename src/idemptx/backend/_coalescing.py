"""
The Redis side of @coalesce (see idemptx.coalescing): its keys, the six operations on them, and the payload in which a
response goes from one process to another. Each operation is a Lua script, for redis.Redis (_SyncRedisCoalescing) and
redis.asyncio.Redis (_AsyncRedisCoalescing) alike: the two classes do the same, step for step. A server that does not
run scripts gets none of them: its requests are coalesced within each event loop only (see _RedisCoalescing).

Per request digest D (64 hex digits), under the prefix of the backend:

    {prefix}coalesce:{D}:active     'G.T' while generation G runs and may be joined: T is the token of the process
                                    that claimed it
    {prefix}coalesce:{D}:joined     'G' once a process joined generation G
    {prefix}coalesce:{D}:gen        the last generation Redis assigned for D
    {prefix}coalesce:{D}:result:G   'G.T' once G is closed and its outcome is still to come, then that outcome, for
                                    the processes that joined G

A process that claims D while nobody runs it gets a new generation from Redis (CLAIM): the counter `gen` plus one, as
an exact decimal string, never a generation whose result:G still exists; it then runs the endpoint, keeps `active`
alive (REFRESH), and closes the generation once the endpoint has given a result (FINISH): it deletes `active`, so that
a claim of D from then on starts another generation, and, if another process joined G, leaves the mark 'G.T' in
result:G, which those processes wait on. Only once FINISH answered does it write the outcome over the mark (PUBLISH),
which only the processes that joined G, before it closed, can read (POLL). A process that claims D while a generation
runs joins it. Every write of an owner compares the whole 'G.T', so a process whose generation ended changes nothing.
RELEASE gives up a claim, or a closed generation whose outcome will not come: its followers then claim again.

What these scripts keep to:

- Only what idemptx writes counts: `active` is a valid owner only if it is a string of at most 49 bytes, 'G.T' with G
  canonical (1 to 16 ASCII digits, the first not 0) and T 32 lowercase hex digits, with a time to live of at most the
  lease. Anything else is malformed: nobody joins it, waits for it or deletes it.
- Every key is written with its time to live, in the same command: none is ever left without one.
- A counter or a result that is not what idemptx writes is malformed, and nothing is written.
- No generation may be joined and have an outcome to read at once: FINISH deletes `active` before it writes anything,
  and PUBLISH writes over the mark that FINISH left only. Redis runs no other command while a script runs, but does not
  roll a script back when one of its commands fails, so this holds command by command: what a failure leaves is a
  generation that may be joined and has no outcome, or one that is closed and has none.
- An operation sends EVALSHA of its script, and only if Redis answered that it does not hold that script (NOSCRIPT: it
  restarted, or its scripts were flushed), SCRIPT LOAD, then EVALSHA once more (see _next_step). Each of the three is
  one call of the adapter, which sends that command only, if its budget lets it (see _OpBudget), and returns what Redis
  answered: the request starts the next one, if any (see idemptx.coalescing._RedisOps.run). Nothing is ever sent again
  for a reply that did not come.

The adapters use the client and prefix of the backend object only: they call none of its methods, so a subclass that
overrides get, set, acquire_lock or the others does not change what they do; nor do they read or change what the
backend found out about scripts for its own lock (`_scripting_supported`).
"""

import base64
import binascii
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any, NamedTuple, Protocol

import redis

from .redis import _ttl_ms

logger: logging.Logger = logging.getLogger('idemptx.coalescing')

# How long, in seconds, the claim of a generation lasts unless its owner refreshes it. A process that died leaves
# `active` behind for at most this long after its last refresh. The validation of `active` compares its time to live
# with it: a process with another lease would find the claims of the others malformed, so changing it means changing
# the version of the digests (see idemptx.coalescing._Coalescer._key).
_REDIS_LEASE = 3.0
# How long a published result stays readable, for the processes that joined its generation and poll for it.
_RESULT_RETENTION = 2.0
# The time to live of the counter `gen`, from its last write: a generation and the retention of its result.
_GEN_TTL = _REDIS_LEASE + _RESULT_RETENTION
# A generation: 1 to 16 decimal digits.
_MAX_GEN = 16
_HEX = frozenset('0123456789abcdef')
_DIGITS = frozenset('0123456789')
# How an error of Redis starts when it does not know a command: a server that runs no scripts if that command is the
# one sent to run a script or to load one (one where they are renamed or disabled, or fakeredis without lupa), not a
# user that may not run them (NOPERM), nor a script that it does not hold (NOSCRIPT), nor a script that ran a command it
# does not know. redis-py drops the code ERR in front, which is allowed for; Redis 7 quotes the name as it was sent,
# older ones in backquotes, a pair of either. The name is compared whole with the command sent (see _failed).
_NO_SCRIPTING = re.compile(r"(?:ERR )?unknown command (['`])([^'`]*)\1(?:,|$)", re.IGNORECASE)
# The fields of a payload, by kind.
_SNAPSHOT_FIELDS = frozenset({'v', 'g', 'kind', 'status', 'headers', 'body', 'vary'})
_BYPASS_FIELDS = frozenset({'v', 'g', 'kind'})

# Shared by CLAIM and POLL. canonical: the form of a generation. succ: the canonical string one above, digit by digit
# (a Lua number is a double, which cannot hold every 16-digit number). inspect: 0 if `active` does not exist, 1 and its
# G and T if it is a valid owner, -1 if it is anything else (its length is checked before it is read).
_COMMON = r"""
local function canonical(s)
  return #s >= 1 and #s <= 16 and string.match(s, '^[1-9][0-9]*$') ~= nil
end
local function succ(s)
  local i = #s
  while i > 0 and string.sub(s, i, i) == '9' do i = i - 1 end
  if i == 0 then return '1' .. string.rep('0', #s) end
  return string.sub(s, 1, i - 1) .. string.char(string.byte(s, i) + 1) .. string.rep('0', #s - i)
end
local function inspect(key, lease)
  local kind = redis.call('type', key)['ok']
  if kind == 'none' then return 0 end
  if kind ~= 'string' or redis.call('strlen', key) > 49 then return -1 end
  local owner = redis.call('get', key)
  local g, t = string.match(owner, '^([0-9]+)%.([0-9a-f]+)$')
  if not g or not canonical(g) or #t ~= 32 then return -1 end
  local ttl = redis.call('pttl', key)
  if ttl < 0 or ttl > tonumber(lease) then return -1 end
  return 1, g, t
end
"""

# KEYS: active, joined, gen. ARGV: token, lease in ms, time to live of gen in ms, the name of result:G without G.
# Returns {1, G} for the owner, {0, G} for a process that joined G, {4} if something is malformed (nothing written).
# The one key not passed in KEYS is result:G of each candidate G, which is only known here: it has the hash tag {D} of
# the others, so it is in their slot (idemptx does not support Redis Cluster). Redis 7 and later replicate a script by
# its effects, so it may call TIME before it writes.
_CLAIM_SCRIPT = (
    _COMMON
    + r"""
local state, g, t = inspect(KEYS[1], ARGV[2])
if state == -1 then return {4} end
if state == 1 then
  if t == ARGV[1] then return {1, g} end
  redis.call('set', KEYS[2], g, 'PX', ARGV[2])
  return {0, g}
end
local kind = redis.call('type', KEYS[3])['ok']
local current
if kind == 'none' then
  local now = redis.call('time')
  current = now[1] .. string.format('%06d', tonumber(now[2]))
elseif kind == 'string' then
  current = redis.call('get', KEYS[3])
else
  return {4}
end
if not canonical(current) then return {4} end
for _ = 1, 3 do
  current = succ(current)
  if #current > 16 then return {4} end
  if redis.call('exists', ARGV[4] .. current) == 0 then
    redis.call('set', KEYS[3], current, 'PX', ARGV[3])
    redis.call('set', KEYS[1], current .. '.' .. ARGV[1], 'PX', ARGV[2])
    return {1, current}
  end
end
return {4}
"""
)

# KEYS: active, joined. ARGV: G.T, lease in ms, G. Returns 1 if the claim was extended, 0 if it is not ours any more.
_REFRESH_SCRIPT = r"""
if redis.call('get', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('pexpire', KEYS[1], ARGV[2])
if redis.call('get', KEYS[2]) == ARGV[3] then redis.call('pexpire', KEYS[2], ARGV[2]) end
return 1
"""

# KEYS: active, joined, result:G. ARGV: G.T, G, lease in ms. Closes G: returns -1 if the claim is not ours any more
# (nothing changed), 0 if nobody joined G (the claim is deleted: G ended), 1 if a process joined G (the claim is
# deleted, and result:G holds the mark 'G.T' until PUBLISH writes the outcome over it). The claim goes first: a command
# that fails after it leaves G closed.
_FINISH_SCRIPT = r"""
if redis.call('get', KEYS[1]) ~= ARGV[1] then return -1 end
local joined = redis.call('get', KEYS[2]) == ARGV[2]
redis.call('del', KEYS[1])
if not joined then return 0 end
redis.call('set', KEYS[3], ARGV[1], 'PX', ARGV[3])
redis.call('del', KEYS[2])
return 1
"""

# KEYS: result:G. ARGV: G.T, payload, retention in ms. Returns 1 if the outcome was written over the mark that FINISH
# left, -1 if result:G does not hold that mark (nothing written): G did not close as ours, or was released.
_PUBLISH_SCRIPT = r"""
if redis.call('get', KEYS[1]) ~= ARGV[1] then return -1 end
redis.call('set', KEYS[1], ARGV[2], 'PX', ARGV[3])
return 1
"""

# KEYS: active, result:G. ARGV: G.T. Deletes the claim G.T, and the mark of G.T in result:G: G ends without an outcome,
# and its followers claim again. Returns 1 if it deleted either, 0 if neither is ours.
_RELEASE_SCRIPT = r"""
local released = 0
if redis.call('get', KEYS[1]) == ARGV[1] then
  redis.call('del', KEYS[1])
  released = 1
end
if redis.call('get', KEYS[2]) == ARGV[1] then
  redis.call('del', KEYS[2])
  released = 1
end
return released
"""

# KEYS: active, result:G. ARGV: G, the largest payload to read in bytes, lease in ms. Returns {2, payload} if G's
# outcome is there, {5} if G is closed and its outcome still to come (the mark of a claim of G, with a time to live of
# at most the lease), {1} if G still runs, {0} if it does not, {3} if its result is larger than the limit (not read),
# {4} if something is malformed. What result:G holds is read whatever `active` holds.
_POLL_SCRIPT = (
    _COMMON
    + r"""
local kind = redis.call('type', KEYS[2])['ok']
if kind ~= 'none' then
  if kind ~= 'string' then return {4} end
  if redis.call('strlen', KEYS[2]) > tonumber(ARGV[2]) then return {3} end
  local result = redis.call('get', KEYS[2])
  if result == '' or string.find(result, '[\128-\255]') then return {4} end
  local g, t = string.match(result, '^([0-9]+)%.([0-9a-f]+)$')
  if not g then return {2, result} end
  if g ~= ARGV[1] or #t ~= 32 then return {4} end
  local ttl = redis.call('pttl', KEYS[2])
  if ttl < 0 or ttl > tonumber(ARGV[3]) then return {4} end
  return {5}
end
local state, g = inspect(KEYS[1], ARGV[3])
if state == -1 then return {4} end
if state == 1 and g == ARGV[1] then return {1} end
return {0}
"""
)

# Each script as Redis gets it, in bytes, so that the encoding of the client does not change it, and its SHA1, by which
# EVALSHA names it.
_SCRIPTS = {
    name: text.encode('ascii')
    for name, text in {
        'claim': _CLAIM_SCRIPT,
        'refresh': _REFRESH_SCRIPT,
        'release': _RELEASE_SCRIPT,
        'finish': _FINISH_SCRIPT,
        'publish': _PUBLISH_SCRIPT,
        'poll': _POLL_SCRIPT,
    }.items()
}
_SHAS = {name: hashlib.sha1(script, usedforsecurity=False).hexdigest() for name, script in _SCRIPTS.items()}


class _CoalesceUnavailable(Exception):
    """
    An operation that did not run, or whose outcome is unknown, as `kind`: 'stopped' (the work it belongs to was
    stopped, or its caller gave up on it), 'deadline' (the request's deadline came first), 'timeout' (the operation's
    own time limit came first), 'error' (Redis failed, or answered with an error) or 'unsupported' (the server runs no
    scripts: see _RedisCoalescing).
    """

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class _CoalesceMalformed(Exception):
    """Redis answered with something that idemptx did not write, or refused to assign a generation: it is reachable."""


class _Stoppable(Protocol):
    stopped: bool


class _Reply(NamedTuple):
    """
    What an operation came to (see idemptx.coalescing._RedisOps.run), as `kind`: 'owner' or 'follower' (CLAIM, with
    `gen`), 'ready' (POLL, with `payload`), 'closed', 'pending', 'lost', 'too_large' (POLL), 'value' (REFRESH,
    RELEASE, FINISH and PUBLISH, with `value`), 'malformed', or one of the kinds of _CoalesceUnavailable, or 'open' (the
    circuit breaker let it through to Redis no more). One step of an operation may also come to 'noscript' (Redis does
    not hold its script) or 'loaded' (SCRIPT LOAD answered), after which the operation goes on (see _next_step).
    """

    kind: str
    gen: str | None = None
    payload: str | None = None
    value: int | None = None


_NOSCRIPT = _Reply('noscript')
_LOADED = _Reply('loaded')
# The steps of an operation, each one command (see _next_step).
_RUN, _LOAD, _RERUN = 'run', 'load', 'rerun'


def _next_step(step: str, reply: _Reply) -> str | None:
    """
    The step of an operation that follows `step`, which came to `reply`, or None if `reply` is what the operation came
    to: EVALSHA of its script (_RUN), and only if Redis does not hold it, SCRIPT LOAD (_LOAD), then EVALSHA once more
    (_RERUN), whose NOSCRIPT is an error.
    """
    if step == _RUN and reply.kind == 'noscript':
        return _LOAD
    if step == _LOAD and reply.kind == 'loaded':
        return _RERUN
    return None


class _OpBudget:
    """
    Until when one operation may still send a command to Redis, checked right before each one it sends (see check):
    `op_deadline`, its own time limit, and `request_deadline`, that of the request it runs for, if any, both on `clock`;
    and until `stopped` is set, or the work that it runs in (`parent`) is stopped. Every step of the operation has the
    same budget (see _next_step).

    It keeps the adapter from sending the command of a step once its caller gave up on the operation, or the request it
    runs for was cancelled (`stopped`), nothing more: whether a next step starts at all is up to the request (see
    idemptx.coalescing._RedisOps.run), as is how long it waits for a reply (see _RedisCall.wait), and a command once
    handed to redis-py is redis-py's, with the connection it takes from its pool and the retries that the client's own
    settings make it send (`retry`, `retry_on_timeout` and the like), so that it may reach Redis after its caller gave
    up on it.
    """

    __slots__ = ('clock', 'op_deadline', 'parent', 'request_deadline', 'stopped')

    def __init__(
        self,
        op_seconds: float,
        request_deadline: float | None,
        *,
        parent: _Stoppable | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.clock = clock
        self.op_deadline = clock() + op_seconds
        self.request_deadline = request_deadline
        self.parent = parent
        self.stopped = False

    def earliest(self) -> tuple[float, str]:
        """When the operation must end, on `clock`, and the kind it ends with then: the earlier deadline, the request's
        if both are the same."""
        if self.request_deadline is not None and self.request_deadline <= self.op_deadline:
            return self.request_deadline, 'deadline'
        return self.op_deadline, 'timeout'

    def check(self) -> None:
        """Raises _CoalesceUnavailable if the operation may send nothing more."""
        if self.stopped or (self.parent is not None and self.parent.stopped):
            raise _CoalesceUnavailable('stopped')
        end, kind = self.earliest()
        if self.clock() >= end:
            raise _CoalesceUnavailable(kind)


def _ascii(value: object) -> str:
    """A reply as text, if it is ASCII, else malformed (a client with decode_responses gives a str, not bytes)."""
    if isinstance(value, bytes):
        try:
            return value.decode('ascii')
        except UnicodeDecodeError:
            raise _CoalesceMalformed('not ASCII') from None
    if isinstance(value, str) and value.isascii():
        return value
    raise _CoalesceMalformed('not ASCII')


def _canonical(text: str) -> bool:
    """Whether `text` is a generation: 1 to 16 ASCII digits, the first not 0 (the Lua `canonical`)."""
    return 1 <= len(text) <= _MAX_GEN and set(text) <= _DIGITS and text[0] != '0'


def _generation(value: object) -> str:
    gen = _ascii(value)
    if not _canonical(gen):
        raise _CoalesceMalformed('generation')
    return gen


def _classified(exc: Exception) -> Exception:
    """What an exception of the client means: malformed data (it cannot be decoded, has another type), or an error."""
    if isinstance(exc, UnicodeError) or (isinstance(exc, redis.ResponseError) and 'WRONGTYPE' in str(exc)):
        return _CoalesceMalformed(type(exc).__name__)
    return _CoalesceUnavailable('error')


# ------------------------------------------------------------------------------------------------ payloads


class _RemoteResponse(NamedTuple):
    """A response that another process shared, as its payload holds it (see _decode_payload)."""

    status_code: int
    raw_headers: tuple[tuple[bytes, bytes], ...]
    body: bytes
    vary: tuple[tuple[str, str], ...]


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode('ascii')


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'))


def _encode_payload(
    gen: str,
    status_code: int,
    raw_headers: tuple[tuple[bytes, bytes], ...],
    body: bytes,
    vary: tuple[tuple[str, str], ...],
) -> str:
    """The payload of a response to share, ASCII only: header names and values, and the body, in base64."""
    return _json(
        {
            'v': 1,
            'g': gen,
            'kind': 'snapshot',
            'status': status_code,
            'headers': [[_b64(name), _b64(value)] for name, value in raw_headers],
            'body': _b64(body),
            'vary': [[name, digest] for name, digest in vary],
        }
    )


def _encode_bypass(gen: str) -> str:
    """The payload that tells the processes that joined `gen` to run the endpoint themselves."""
    return _json({'v': 1, 'g': gen, 'kind': 'bypass'})


def _decode_payload(text: str, gen: str) -> _RemoteResponse | None:
    """
    The response that a payload of generation `gen` holds, or None if it tells the reader to run the endpoint itself.
    Raises _CoalesceMalformed unless it is exactly what _encode_payload or _encode_bypass writes for `gen`.
    """
    try:
        data = json.loads(text)
        if not isinstance(data, dict) or not _is_int(data.get('v'), 1) or data.get('g') != gen:
            raise _CoalesceMalformed('payload')
        kind = data.get('kind')
        if kind == 'bypass' and data.keys() == _BYPASS_FIELDS:
            return None
        if kind != 'snapshot' or data.keys() != _SNAPSHOT_FIELDS:
            raise _CoalesceMalformed('payload')
        status, headers, body, vary = data['status'], data['headers'], data['body'], data['vary']
        if not _is_int(status) or not 100 <= status <= 599:
            raise _CoalesceMalformed('status')
        if not isinstance(headers, list) or not isinstance(vary, list) or not isinstance(body, str):
            raise _CoalesceMalformed('payload')
        return _RemoteResponse(
            status,
            tuple((_unb64(name), _unb64(value)) for name, value in (_pair(line) for line in headers)),
            _unb64(body),
            tuple(_vary_entry(entry) for entry in vary),
        )
    except (ValueError, KeyError, TypeError, RecursionError):  # JSON; RecursionError: nested too deep
        raise _CoalesceMalformed('payload') from None


def _is_int(value: object, expected: int | None = None) -> bool:
    """Whether `value` is an int that JSON gave, not a bool or a float, and `expected` if that is given."""
    return isinstance(value, int) and not isinstance(value, bool) and (expected is None or value == expected)


def _pair(line: object) -> tuple[str, str]:
    if not isinstance(line, list) or len(line) != 2 or not all(isinstance(part, str) for part in line):
        raise _CoalesceMalformed('header')
    return line[0], line[1]


def _unb64(text: object) -> bytes:
    if not isinstance(text, str) or not text.isascii():
        raise _CoalesceMalformed('base64')
    try:
        return base64.b64decode(text, validate=True)
    except binascii.Error:
        raise _CoalesceMalformed('base64') from None


def _vary_entry(entry: object) -> tuple[str, str]:
    name, digest = _pair(entry)
    if not name or not name.isascii() or name != name.lower() or len(digest) != 64 or not set(digest) <= _HEX:
        raise _CoalesceMalformed('vary')
    return name, digest


# ------------------------------------------------------------------------------------------------ adapters


def _claim_reply(raw: Any) -> _Reply:
    code = int(raw[0])
    if code not in (0, 1):
        raise _CoalesceMalformed('claim')
    return _Reply('owner' if code == 1 else 'follower', gen=_generation(raw[1]))


def _poll_reply(raw: Any) -> _Reply:
    code = int(raw[0])
    if code == 2:
        return _Reply('ready', payload=_ascii(raw[1]))
    kind = {5: 'closed', 1: 'pending', 0: 'lost', 3: 'too_large'}.get(code)
    if kind is None:
        raise _CoalesceMalformed('poll')
    return _Reply(kind)


def _value_reply(raw: Any) -> _Reply:
    return _Reply('value', value=int(raw))


class _Call(NamedTuple):
    """One run of a script: its name (see _SCRIPTS), its keys and arguments, and what makes a _Reply of its reply."""

    script: str
    keys: tuple[str, ...]
    args: tuple[Any, ...]
    parse: Callable[[Any], _Reply]


class _RedisCoalescing:
    """
    What the sync and async adapters share: the client and the prefix of one backend object, the names of the keys, the
    call of each operation's script, and whether the server is known not to run scripts (`lua`).

    A server that answers that it does not know EVALSHA or SCRIPT (see _NO_SCRIPTING) runs no scripts: the operation
    comes to 'unsupported', one WARNING says so, and `lua` turns false, for as long as this adapter, that of one backend
    object, is used. idemptx.coalescing then claims nothing more in Redis through it: the requests of that backend
    object are coalesced within each event loop only, until a new backend object, which a restart of the process makes,
    finds out again. Any other error, a user that may not run the scripts included, is a failure of that operation only
    ('error'), which the circuit breaker sees. This is the adapter's own finding: it neither comes from nor changes what
    the backend found out for its lock.
    """

    def __init__(self, client: Any, prefix: str, name: str) -> None:
        self.client = client
        self.prefix = prefix
        self.name = name
        self.lua = True

    def _keys(self, digest: str) -> tuple[str, str, str]:
        base = f'{self.prefix}coalesce:{{{digest}}}:'
        return base + 'active', base + 'joined', base + 'gen'

    def _result(self, digest: str, gen: str) -> str:
        return f'{self.prefix}coalesce:{{{digest}}}:result:{gen}'

    def _failed(self, exc: Exception, command: str) -> Exception:
        """
        What an exception that an operation raised while it sent `command` (EVALSHA or SCRIPT) means, as
        _CoalesceUnavailable or _CoalesceMalformed: 'unsupported' only if Redis answered that it does not know that
        very command (see _NO_SCRIPTING).
        """
        if isinstance(exc, _CoalesceUnavailable | _CoalesceMalformed):
            return exc
        found = _NO_SCRIPTING.match(str(exc)) if isinstance(exc, redis.ResponseError) else None
        if found is None or found.group(2).upper() != command:
            return _classified(exc)
        if self.lua:
            self.lua = False
            logger.warning(
                '@coalesce: the Redis server of a %s does not run Lua scripts (it answered that %s is an unknown '
                'command), so requests are coalesced within each event loop only, for as long as this backend object '
                'is used: a new one, such as the one of a process that starts, tries again.',
                self.name,
                command,
            )
        return _CoalesceUnavailable('unsupported')

    def _claim(self, digest: str, token: str) -> _Call:
        active, joined, gen_key = self._keys(digest)
        args = (token, _ttl_ms(_REDIS_LEASE), _ttl_ms(_GEN_TTL), self._result(digest, ''))
        return _Call('claim', (active, joined, gen_key), args, _claim_reply)

    def _refresh(self, digest: str, value: str, gen: str) -> _Call:
        active, joined, _ = self._keys(digest)
        return _Call('refresh', (active, joined), (value, _ttl_ms(_REDIS_LEASE), gen), _value_reply)

    def _release(self, digest: str, value: str, gen: str) -> _Call:
        active, _, _ = self._keys(digest)
        return _Call('release', (active, self._result(digest, gen)), (value,), _value_reply)

    def _finish(self, digest: str, value: str, gen: str) -> _Call:
        active, joined, _ = self._keys(digest)
        keys = (active, joined, self._result(digest, gen))
        return _Call('finish', keys, (value, gen, _ttl_ms(_REDIS_LEASE)), _value_reply)

    def _publish(self, digest: str, value: str, gen: str, payload: str) -> _Call:
        args = (value, payload, _ttl_ms(_RESULT_RETENTION))
        return _Call('publish', (self._result(digest, gen),), args, _value_reply)

    def _poll(self, digest: str, gen: str, limit: int) -> _Call:
        active, _, _ = self._keys(digest)
        args = (gen, limit, _ttl_ms(_REDIS_LEASE))
        return _Call('poll', (active, self._result(digest, gen)), args, _poll_reply)


class _SyncRedisCoalescing(_RedisCoalescing):
    """
    The six operations on a redis.Redis client, one step at a time (see _next_step), each in a worker thread of its own
    (see idemptx.coalescing._RedisCall).
    """

    def _run(self, call: _Call, step: str, budget: _OpBudget) -> _Reply:
        """
        Sends the one command of `step` of `call`, if the budget lets it, and returns what it came to: the reply of the
        script, or _NOSCRIPT (a first EVALSHA of a script that Redis does not hold), or _LOADED. Raises
        _CoalesceUnavailable or _CoalesceMalformed.
        """
        command = 'SCRIPT' if step == _LOAD else 'EVALSHA'
        try:
            budget.check()
            if step == _LOAD:
                self.client.script_load(_SCRIPTS[call.script])
                return _LOADED
            try:
                raw = self.client.evalsha(_SHAS[call.script], len(call.keys), *call.keys, *call.args)
            except redis.exceptions.NoScriptError:
                if step != _RUN:
                    raise  # lost again right after it was loaded: a failure
                return _NOSCRIPT
            return call.parse(raw)
        except Exception as exc:
            failed = self._failed(exc, command)
            if failed is exc:
                raise
            raise failed from exc

    def claim(self, digest: str, token: str, *, step: str, budget: _OpBudget) -> _Reply:
        return self._run(self._claim(digest, token), step, budget)

    def refresh(self, digest: str, value: str, gen: str, *, step: str, budget: _OpBudget) -> _Reply:
        return self._run(self._refresh(digest, value, gen), step, budget)

    def release(self, digest: str, value: str, gen: str, *, step: str, budget: _OpBudget) -> _Reply:
        return self._run(self._release(digest, value, gen), step, budget)

    def finish(self, digest: str, value: str, gen: str, *, step: str, budget: _OpBudget) -> _Reply:
        return self._run(self._finish(digest, value, gen), step, budget)

    def publish(self, digest: str, value: str, gen: str, payload: str, *, step: str, budget: _OpBudget) -> _Reply:
        return self._run(self._publish(digest, value, gen, payload), step, budget)

    def poll(self, digest: str, gen: str, limit: int, *, step: str, budget: _OpBudget) -> _Reply:
        return self._run(self._poll(digest, gen, limit), step, budget)


class _AsyncRedisCoalescing(_RedisCoalescing):
    """The six operations on a redis.asyncio.Redis client: _SyncRedisCoalescing, step for step, awaited."""

    async def _run(self, call: _Call, step: str, budget: _OpBudget) -> _Reply:
        command = 'SCRIPT' if step == _LOAD else 'EVALSHA'
        try:
            budget.check()
            if step == _LOAD:
                await self.client.script_load(_SCRIPTS[call.script])
                return _LOADED
            try:
                raw = await self.client.evalsha(_SHAS[call.script], len(call.keys), *call.keys, *call.args)
            except redis.exceptions.NoScriptError:
                if step != _RUN:
                    raise  # lost again right after it was loaded: a failure
                return _NOSCRIPT
            return call.parse(raw)
        except Exception as exc:
            failed = self._failed(exc, command)
            if failed is exc:
                raise
            raise failed from exc

    async def claim(self, digest: str, token: str, *, step: str, budget: _OpBudget) -> _Reply:
        return await self._run(self._claim(digest, token), step, budget)

    async def refresh(self, digest: str, value: str, gen: str, *, step: str, budget: _OpBudget) -> _Reply:
        return await self._run(self._refresh(digest, value, gen), step, budget)

    async def release(self, digest: str, value: str, gen: str, *, step: str, budget: _OpBudget) -> _Reply:
        return await self._run(self._release(digest, value, gen), step, budget)

    async def finish(self, digest: str, value: str, gen: str, *, step: str, budget: _OpBudget) -> _Reply:
        return await self._run(self._finish(digest, value, gen), step, budget)

    async def publish(self, digest: str, value: str, gen: str, payload: str, *, step: str, budget: _OpBudget) -> _Reply:
        return await self._run(self._publish(digest, value, gen, payload), step, budget)

    async def poll(self, digest: str, gen: str, limit: int, *, step: str, budget: _OpBudget) -> _Reply:
        return await self._run(self._poll(digest, gen, limit), step, budget)
