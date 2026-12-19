"""
@idempotent right above @coalesce: a request with an Idempotency-Key gets idempotency alone, exactly as without
@coalesce, and one without a key gets coalescing alone, with no lock or cache operation. Any other order, or a plain def
endpoint, is refused when the decorators are applied.

Races are ordered with events, never with sleeps.
"""

import asyncio
import functools
import logging
import threading
import types
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request, Response
from idemptx import coalesce, coalescing, idempotent, install_exception_handlers
from idemptx import decorator as decorator_module
from idemptx.backend.memory import InMemoryBackend
from starlette.concurrency import run_in_threadpool

from tests.coalescing_helpers import (
    NAMED_CANCEL_SOURCES,
    REQUEST_NAME,
    Handler,
    Watch,
    adding_header_lines,
    apart,
    hooks_of,
    named,
    stop_requests,
    together,
)
from tests.conftest import BACKENDS
from tests.helpers import STEP_TIMEOUT, client_for, ended, wait_for, wait_until
from tests.locking_helpers import HookedBackend

pytestmark = [
    pytest.mark.usefixtures('coalescing_state'),
    pytest.mark.filterwarnings('error:coroutine .* was never awaited:RuntimeWarning'),
    pytest.mark.filterwarnings('error::pytest.PytestUnraisableExceptionWarning'),
]

KEY = {'Idempotency-Key': 'k-1'}


@pytest_asyncio.fixture(autouse=True)
async def requests_end_with_their_test(coalescing_state: Any) -> AsyncIterator[None]:
    """Ends what a test left under way, held or waiting, while its event loop still runs (see stop_requests)."""
    yield
    await stop_requests(coalescing_state)


def endpoint_of(handler: Handler, *, own_response: bool = False) -> Any:
    """An async endpoint that runs `handler`, with a Response parameter of its own if `own_response`."""
    if own_response:

        async def with_response(request: Request, response: Response) -> Any:
            response.headers['x-own'] = REQUEST_NAME.get()
            return await handler.run_async(request)

        return with_response

    async def endpoint(request: Request) -> Any:
        return await handler.run_async(request)

    return endpoint


def stacked(storage: Any, handler: Handler, *, own_response: bool = False, **options: Any) -> tuple[FastAPI, Any]:
    """An app with the endpoint at /r under @idempotent(storage, required=False, **options) and @coalesce()."""
    app = FastAPI()
    install_exception_handlers(app)
    inner = coalesce()(endpoint_of(handler, own_response=own_response))
    app.add_api_route('/r', idempotent(storage, **{'required': False, **options})(inner), methods=['GET'])
    return app, inner


@pytest.fixture
def coalesced(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the requests that went through @coalesce, in the order they did."""
    names: list[str] = []
    handle = coalescing._Coalescer.handle

    async def counted(self: Any, args: Any, kwargs: Any) -> Response:
        names.append(REQUEST_NAME.get())
        return await handle(self, args, kwargs)

    monkeypatch.setattr(coalescing._Coalescer, 'handle', counted)
    return names


# ------------------------------------------------------------------------------------------------ in the right order


@pytest.mark.asyncio
async def test_requests_without_a_key_are_coalesced_without_any_lock_or_cache_operation(backend, coalesced):
    storage = HookedBackend(backend)
    handler = Handler('async')
    app, inner = stacked(storage, handler)
    async with client_for(app) as client:
        a, b = await together(handler, Watch(inner), lambda: client.get('/r'), lambda: client.get('/r'))
    assert handler.calls == ['a']
    assert a.json() == b.json() == {'ran': 'a'}
    assert sum(storage.counts.values()) == 0
    assert coalesced == ['a', 'b']


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', [kind for kind in BACKENDS if kind != 'memory'], indirect=True)  # Redis only
async def test_coalesce_on_redis_below_idempotent_claims_for_requests_without_a_key_only(
    backend, coalesced, monkeypatch
):
    monkeypatch.setattr(coalescing, '_REDIS_OP_TIMEOUT', STEP_TIMEOUT)
    storage = HookedBackend(backend)
    spy = type(backend)(backend.redis, prefix=f'{backend.prefix}coalesce-spy:')  # keys apart from those of storage
    handler = Handler('async')
    app = FastAPI()
    install_exception_handlers(app)
    inner = coalesce(storage_backend=spy, namespace='tests')(endpoint_of(handler))
    app.add_api_route('/r', idempotent(storage, required=False)(inner), methods=['GET'])
    sent: list[tuple[str, str]] = []
    hooks_of(inner).after_redis = lambda op, reply: sent.append((op, reply.kind))
    async with client_for(app) as client:
        a, b = await together(handler, Watch(inner), lambda: client.get('/r'), lambda: client.get('/r'))
        assert (a.json(), b.json()) == ({'ran': 'a'}, {'ran': 'a'})
        assert sent == [('claim', 'owner'), ('finish', 'value')]
        assert sum(storage.counts.values()) == 0
        sent.clear()
        keyed = await named('c', lambda: client.get('/r', headers=KEY))
    assert (keyed.headers['x-idempotency-status'], keyed.json()) == ('new', {'ran': 'c'})
    assert sent == [] and coalesced == ['a', 'b'] and handler.calls == ['a', 'c']
    # A key on a line whose name is not lowercase: @idempotent finds it, and calls the endpoint itself; an empty one,
    # which it takes for no key, @coalesce finds, and runs the request alone. Neither sends a coalescing operation to
    # Redis.
    lines = {'d': [(b'Idempotency-Key', b'k-2')], 'e': [(b'IDEMPOTENCY-KEY', b'')]}
    async with client_for(adding_header_lines(app, lambda name: lines[name])) as client:
        mixed = await named('d', lambda: client.get('/r'))
        empty = await named('e', lambda: client.get('/r'))
    assert (mixed.headers['x-idempotency-status'], mixed.json(), empty.json()) == ('new', {'ran': 'd'}, {'ran': 'e'})
    assert sent == [] and coalesced == ['a', 'b', 'e'] and handler.calls == ['a', 'c', 'd', 'e']


@pytest.mark.asyncio
@pytest.mark.parametrize('own_response', [False, True])
async def test_requests_with_a_key_get_idempotency_alone(backend, coalesced, own_response):
    handler = Handler('async')
    app, inner = stacked(backend, handler, own_response=own_response, wait_timeout=0)
    watch = Watch(inner)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r', headers=KEY))
        await wait_for(gate.entered)
        b = named('b', lambda: client.get('/r', headers=KEY))
        await ended(b)
        in_progress = b.result()
        gate.open()
        await ended(a)
        first = a.result()
        replay = await named('c', lambda: client.get('/r', headers=KEY))
        conflict = await named('d', lambda: client.get('/r?other=1', headers=KEY))
    assert (first.status_code, first.headers['x-idempotency-status'], first.json()) == (200, 'new', {'ran': 'a'})
    assert in_progress.status_code == 409
    assert (replay.headers['x-idempotency-status'], replay.json()) == ('hit', {'ran': 'a'})
    assert conflict.status_code == 422  # the same key for another request
    if own_response:
        assert first.headers['x-own'] == replay.headers['x-own'] == 'a'
    assert handler.calls == ['a']
    assert coalesced == [] and watch.joined == {} and watch.drove == []


@pytest.mark.asyncio
async def test_request_with_a_key_and_another_body_is_refused_as_without_coalesce(backend, coalesced):
    handler = Handler('async')
    app, _ = stacked(backend, handler)
    async with client_for(app) as client:
        first = await client.request('GET', '/r', headers=KEY, content=b'one')
        other = await client.request('GET', '/r', headers=KEY, content=b'two')
    assert first.status_code == 200
    assert other.status_code == 422
    assert coalesced == []


@pytest.mark.asyncio
async def test_lock_of_a_request_with_a_key_is_kept_alive_as_without_coalesce(backend):
    storage = HookedBackend(backend)
    handler = Handler('async')
    app, _ = stacked(storage, handler, lock_ttl=0.3)
    gate = handler.hold('a')
    async with client_for(app) as client:
        a = named('a', lambda: client.get('/r', headers=KEY))
        await wait_for(gate.entered)
        await wait_until(lambda: storage.counts['refresh_lock'] >= 1)
        gate.open()
        await ended(a)
        assert a.result().json() == {'ran': 'a'}


@pytest.mark.asyncio
async def test_each_key_scope_is_called_only_for_the_requests_it_serves(backend):
    calls: list[str] = []

    def idempotency_scope(request: Request) -> str:
        calls.append(f'idempotent:{REQUEST_NAME.get()}')
        return 'tenant'

    def coalescing_scope(request: Request) -> str:
        calls.append(f'coalesce:{REQUEST_NAME.get()}')
        return 'tenant'

    handler = Handler('async')
    app = FastAPI()
    inner = coalesce(key_scope=coalescing_scope)(endpoint_of(handler))
    app.add_api_route('/r', idempotent(backend, required=False, key_scope=idempotency_scope)(inner), methods=['GET'])
    async with client_for(app) as client:
        await named('keyed', lambda: client.get('/r', headers=KEY))
        await named('keyless', lambda: client.get('/r'))
    assert calls == ['idempotent:keyed', 'coalesce:keyless']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', NAMED_CANCEL_SOURCES)
async def test_request_with_a_key_cancelled_while_its_endpoint_waits_is_interrupted_as_without_coalesce(
    backend, source
):
    handler = Handler('async')
    cancel = NAMED_CANCEL_SOURCES[source]()
    app, _ = stacked(backend, handler)
    gate = handler.hold('a')
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r', headers=KEY))
        await wait_for(gate.entered)
        cancel.cancel('a', a)
        await ended(a)
        await cancel.ended_cancelled(a)
        retry = await named('retry', lambda: client.get('/r', headers=KEY))
    assert (retry.headers['x-idempotency-status'], retry.json()) == ('new', {'ran': 'retry'})
    assert handler.calls == ['a', 'retry']


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['cancel-scope', 'base-http-middleware'])
async def test_response_of_a_request_with_a_key_whose_endpoint_returns_after_an_anyio_cancellation_is_stored(
    backend, source
):
    # The endpoint waits for work in a worker thread, which anyio does not interrupt: it returns in spite of the
    # cancellation, which anyio delivers at the request's next await.
    started, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def work() -> None:
        started.set()
        release.wait(STEP_TIMEOUT)

    async def endpoint(request: Request) -> dict[str, str]:
        calls.append(REQUEST_NAME.get())
        await run_in_threadpool(work)
        return {'ran': REQUEST_NAME.get()}

    cancel = NAMED_CANCEL_SOURCES[source]()
    app = FastAPI()
    app.add_api_route('/r', idempotent(backend, required=False)(coalesce()(endpoint)), methods=['GET'])
    async with client_for(cancel.install(app)) as client:
        a = named('a', lambda: client.get('/r', headers=KEY))
        try:
            assert await asyncio.to_thread(started.wait, STEP_TIMEOUT)
            cancel.cancel('a', a)
            await cancel.issued('a')
        finally:
            release.set()
        await ended(a)
        await cancel.ended_cancelled(a)
        retry = await named('retry', lambda: client.get('/r', headers=KEY))
    assert (retry.headers['x-idempotency-status'], retry.json()) == ('hit', {'ran': 'a'})
    assert calls == ['a']


# ------------------------------------------------------------------------------------------------ one inner wrapper


@pytest.mark.asyncio
@pytest.mark.parametrize('own_response', [False, True])
async def test_coalesce_wrapper_wrapped_by_idempotent_still_serves_a_route_of_its_own(backend, own_response):
    handler = Handler('async')
    inner = coalesce()(endpoint_of(handler, own_response=own_response))
    returned: list[Any] = []

    @functools.wraps(inner)
    async def recorded(*args: Any, **kwargs: Any) -> Any:
        returned.append(await inner(*args, **kwargs))
        return returned[-1]

    app = FastAPI()
    app.add_api_route('/stacked', idempotent(backend, required=False)(inner), methods=['GET'])
    app.add_api_route('/alone', recorded, methods=['GET'])
    async with client_for(app) as client:
        alone = await named('keyed', lambda: client.get('/alone', headers=KEY))
        handler.calls.clear()
        await apart(handler, lambda: client.get('/stacked'), lambda: client.get('/alone'))
    assert alone.json() == {'ran': 'keyed'}
    assert all(isinstance(value, Response) for value in returned)
    schema = app.openapi()
    for path in ('/stacked', '/alone'):
        parameters = schema['paths'][path]['get'].get('parameters', [])
        assert [parameter['name'] for parameter in parameters] == []


# ------------------------------------------------------------------------------------------------ when applied


async def async_endpoint(request: Request) -> dict[str, bool]:
    return {'ok': True}


def def_endpoint(request: Request) -> dict[str, bool]:
    return {'ok': True}


# How a decorator between them uses functools.wraps: copying the attributes of the function it wraps, as by default, or
# only naming it as `__wrapped__`.
UPDATED = {'copying-attributes': functools.WRAPPER_UPDATES, 'naming-it-only': ()}


def passing_through(func: Any, updated: tuple[str, ...] = functools.WRAPPER_UPDATES, *, times: int = 1) -> Any:
    """`func` under `times` decorators that pass every call through, each made with functools.wraps(updated=...)."""

    def wrap(inner: Any) -> Any:
        @functools.wraps(inner, updated=updated)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            return await inner(*args, **kwargs)

        return wrapper

    for _ in range(times):
        func = wrap(func)
    return func


@pytest.mark.parametrize('times', [1, 2])
@pytest.mark.parametrize('updated', UPDATED.values(), ids=UPDATED)
def test_coalesce_above_idempotent_is_refused(updated, times):
    with pytest.raises(TypeError, match='@coalesce must be applied below @idempotent, not above it'):
        coalesce()(idempotent(InMemoryBackend(), required=False)(async_endpoint))
    with pytest.raises(TypeError, match='@coalesce must be applied below @idempotent'):
        coalesce()(passing_through(idempotent(InMemoryBackend(), required=False)(async_endpoint), updated, times=times))


@pytest.mark.parametrize('times', [1, 2])
@pytest.mark.parametrize('updated', UPDATED.values(), ids=UPDATED)
def test_idempotent_with_another_decorator_between_it_and_coalesce_is_refused(updated, times):
    with pytest.raises(TypeError, match='right above @coalesce, with no decorator between them'):
        idempotent(InMemoryBackend(), required=False)(passing_through(coalesce()(async_endpoint), updated, times=times))


@pytest.mark.parametrize('updated', UPDATED.values(), ids=UPDATED)
def test_coalesce_applied_twice_with_another_decorator_between_is_refused(updated):
    with pytest.raises(TypeError, match='applied twice'):
        coalesce()(passing_through(coalesce()(async_endpoint), updated))


def test_wrapped_chain_ends_where_it_leads_back_or_after_64_functions():
    first = passing_through(async_endpoint, ())
    second = passing_through(first, ())
    first.__wrapped__ = second
    assert decorator_module._wrapped_chain(second) == [second, first]
    deepest = passing_through(async_endpoint, (), times=100)
    chain = decorator_module._wrapped_chain(deepest)
    assert len(chain) == 64 and chain[0] is deepest and chain[-1] is not async_endpoint


class Computed:
    """
    A decorator's wrapper whose class computes any attribute that it does not hold, double-underscore names included, as
    a mock can, and records each name it computes: `__wrapped__` and the rest are held in its own __dict__.
    """

    def __init__(self, func: Any) -> None:
        self.computed: list[str] = []
        functools.update_wrapper(self, func, updated=())

    def __getattr__(self, name: str) -> Any:
        self.__dict__['computed'].append(name)
        return Computed(async_endpoint)

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return await self.__wrapped__(*args, **kwargs)


def test_wrappers_are_read_through_their_own_attributes_only():
    between = Computed(coalesce()(async_endpoint))
    with pytest.raises(TypeError, match='right above @coalesce, with no decorator between them'):
        idempotent(InMemoryBackend(), required=False)(between)
    above = Computed(idempotent(InMemoryBackend(), required=False)(async_endpoint))
    with pytest.raises(TypeError, match='@coalesce must be applied below @idempotent'):
        coalesce()(above)
    marks = {'__wrapped__', '__idemptx_coalesce__', '__idemptx_idempotent__', '__dict__'}
    assert marks.isdisjoint(between.computed + above.computed)


# ------------------------------------------------------------------------------------------------ bound methods
#
# Endpoints written as methods and registered bound to an object (`app.add_api_route('/r', obj.method)`). A bound method
# holds no attribute itself: Python reads its attributes, `__wrapped__` and the markers among them, on the function it
# binds.


def wrongly_stacked_methods() -> Any:
    """An object whose methods are decorated in the class: a decorator applied to one of them once bound is wrong."""

    class Methods:
        @idempotent(InMemoryBackend(), required=False)
        async def kept(self, request: Request) -> dict[str, bool]:
            return {'ok': True}

        @coalesce()
        async def coalesced(self, request: Request) -> dict[str, bool]:
            return {'ok': True}

        @coalesce()
        def coalesced_def(self, request: Request) -> dict[str, bool]:
            return {'ok': True}

    return Methods()


# What stands between a bound method and the decorator applied to it: nothing, or a decorator made with functools.wraps.
BETWEEN = {'nothing': None, **UPDATED}


@pytest.mark.parametrize('updated', BETWEEN.values(), ids=BETWEEN)
def test_wrong_stacking_on_a_bound_method_is_refused(updated):
    obj = wrongly_stacked_methods()

    def through(method: Any) -> Any:
        return method if updated is None else passing_through(method, updated)

    with pytest.raises(TypeError, match='@coalesce must be applied below @idempotent, not above it'):
        coalesce()(through(obj.kept))
    with pytest.raises(TypeError, match='applied twice'):
        coalesce()(through(obj.coalesced))
    # @idempotent would call the endpoint below @coalesce without the object the method is bound to.
    refused = 'cannot be applied to a method bound from @coalesce' if updated is None else 'no decorator between them'
    for method in (obj.coalesced, obj.coalesced_def):
        with pytest.raises(TypeError, match=refused):
            idempotent(InMemoryBackend(), required=False)(through(method))


def test_bound_method_is_read_through_the_function_it_binds_only():
    obj = wrongly_stacked_methods()
    with pytest.raises(TypeError, match='applied twice'):
        coalesce()(types.MethodType(obj.coalesced, obj))  # bound twice: read on the function at the end, as Python does
    between = Computed(coalesce()(async_endpoint))
    with pytest.raises(TypeError, match='cannot be applied to a method bound from @coalesce'):
        idempotent(InMemoryBackend(), required=False)(types.MethodType(between, obj))
    above = Computed(idempotent(InMemoryBackend(), required=False)(async_endpoint))
    with pytest.raises(TypeError, match='@coalesce must be applied below @idempotent'):
        coalesce()(types.MethodType(above, obj))
    marks = {'__wrapped__', '__idemptx_coalesce__', '__idemptx_idempotent__', '__dict__', '__func__'}
    assert marks.isdisjoint(between.computed + above.computed)


def methods_of(handler: Handler) -> Any:
    """A class whose method `run` (of handler's kind) runs `handler` and names the object it is bound to."""

    class Endpoints:
        def __init__(self) -> None:
            self.name = 'obj'

        if handler.kind == 'async':

            async def run(self, request: Request) -> Any:
                return {'by': self.name, **await handler.run_async(request)}

        else:

            def run(self, request: Request) -> Any:
                return {'by': self.name, **handler.run_sync(request)}

    return Endpoints


# Where the decorators are applied: to the function in the class, which requests get bound (as `@coalesce()` written
# above `def run` does), or to the method once bound.
FORMS = ['in-the-class', 'once-bound']


def decorated(cls: Any, form: str, decorate: Callable[[Any], Any]) -> Any:
    """The endpoint that the route gets: `cls().run` with `decorate` applied as `form` says."""
    if form == 'in-the-class':
        cls.run = decorate(cls.run)
        return cls().run
    return decorate(cls().run)


@pytest.mark.asyncio
@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('kind', ['async', 'def'])
async def test_bound_method_under_coalesce_alone_is_coalesced(kind, form):
    handler = Handler(kind)
    endpoint = decorated(methods_of(handler), form, coalesce())
    app = FastAPI()
    app.add_api_route('/r', endpoint, methods=['GET'])
    async with client_for(app) as client:
        a, b = await together(handler, Watch(endpoint), lambda: client.get('/r'), lambda: client.get('/r'))
    assert handler.calls == ['a']
    assert a.json() == b.json() == {'by': 'obj', 'ran': 'a'}


@pytest.mark.asyncio
@pytest.mark.parametrize('form', FORMS)
@pytest.mark.parametrize('kind', ['async', 'def'])
async def test_bound_method_under_idempotent_alone_is_replayed(backend, kind, form):
    handler = Handler(kind)
    endpoint = decorated(methods_of(handler), form, idempotent(backend))
    app = FastAPI()
    app.add_api_route('/r', endpoint, methods=['GET'])
    async with client_for(app) as client:
        first = await named('a', lambda: client.get('/r', headers=KEY))
        replay = await named('b', lambda: client.get('/r', headers=KEY))
    assert (first.headers['x-idempotency-status'], first.json()) == ('new', {'by': 'obj', 'ran': 'a'})
    assert (replay.headers['x-idempotency-status'], replay.json()) == ('hit', {'by': 'obj', 'ran': 'a'})
    assert handler.calls == ['a']


@pytest.mark.asyncio
@pytest.mark.parametrize('form', FORMS)
async def test_bound_method_under_idempotent_above_coalesce_gets_both(backend, coalesced, form):
    handler = Handler('async')
    inner: list[Any] = []

    def both(func: Any) -> Any:
        inner.append(coalesce()(func))
        return idempotent(backend, required=False)(inner[0])

    endpoint = decorated(methods_of(handler), form, both)
    app = FastAPI()
    app.add_api_route('/r', endpoint, methods=['GET'])
    async with client_for(app) as client:
        a, b = await together(handler, Watch(inner[0]), lambda: client.get('/r'), lambda: client.get('/r'))
        first = await named('c', lambda: client.get('/r', headers=KEY))
        replay = await named('d', lambda: client.get('/r', headers=KEY))
    assert a.json() == b.json() == {'by': 'obj', 'ran': 'a'}
    assert (first.headers['x-idempotency-status'], first.json()) == ('new', {'by': 'obj', 'ran': 'c'})
    assert (replay.headers['x-idempotency-status'], replay.json()) == ('hit', {'by': 'obj', 'ran': 'c'})
    assert handler.calls == ['a', 'c']
    assert coalesced == ['a', 'b']


def test_idempotent_above_coalesce_over_a_def_endpoint_is_refused():
    with pytest.raises(TypeError, match='supports only an async def endpoint'):
        idempotent(InMemoryBackend(), required=False)(coalesce()(def_endpoint))


def test_idempotent_requiring_a_key_above_coalesce_warns_once_when_applied(caplog):
    idempotent(InMemoryBackend())(coalesce()(async_endpoint))
    idempotent(InMemoryBackend(), required=False)(coalesce()(async_endpoint))
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        '@idempotent(required=True) is applied above @coalesce on tests.test_coalescing_stacking.async_endpoint: every '
        'request without an Idempotency-Key is refused, so @coalesce never coalesces any. Pass required=False.'
    ]


# ------------------------------------------------------------------------------------------------ an empty key


@pytest.mark.asyncio
async def test_request_without_a_key_or_with_an_empty_one_is_refused_when_a_key_is_required(backend, coalesced):
    handler = Handler('async')
    app, _ = stacked(backend, handler, required=True)
    async with client_for(app) as client:
        missing = await client.get('/r')
        empty = await client.get('/r', headers={'Idempotency-Key': ''})
    assert missing.status_code == empty.status_code == 400
    assert handler.calls == [] and coalesced == []


@pytest.mark.asyncio
async def test_empty_idempotency_key_is_neither_cached_nor_coalesced_when_none_is_required(backend):
    storage = HookedBackend(backend)
    handler = Handler('async')
    app, _ = stacked(storage, handler)
    empty = {'Idempotency-Key': ''}
    async with client_for(app) as client:
        await apart(handler, lambda: client.get('/r', headers=empty), lambda: client.get('/r', headers=empty))
    assert sum(storage.counts.values()) == 0


@pytest.mark.asyncio
async def test_request_whose_idempotency_key_name_is_not_lowercase_gets_idempotency_alone(backend, coalesced):
    # A middleware added the line with its name as it is: @idempotent finds it whatever its case, as without @coalesce.
    handler = Handler('async')
    app, _ = stacked(backend, handler)
    async with client_for(adding_header_lines(app, lambda name: [(b'Idempotency-Key', b'k-1')])) as client:
        first = await named('a', lambda: client.get('/r'))
        replay = await named('b', lambda: client.get('/r'))
    assert (first.headers['x-idempotency-status'], replay.headers['x-idempotency-status']) == ('new', 'hit')
    assert replay.json() == {'ran': 'a'}
    assert handler.calls == ['a'] and coalesced == []


@pytest.mark.asyncio
async def test_empty_idempotency_key_whose_name_is_not_lowercase_is_never_coalesced(backend, coalesced):
    # @idempotent hands the request on as one without a key, and @coalesce, which sees a key, runs it alone.
    handler = Handler('async')
    app, _ = stacked(backend, handler)
    async with client_for(adding_header_lines(app, lambda name: [(b'Idempotency-Key', b'')])) as client:
        await apart(handler, lambda: client.get('/r'), lambda: client.get('/r'))
    assert coalesced == ['a', 'b']
