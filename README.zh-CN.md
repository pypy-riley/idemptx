<!-- source: README.md sha256:5465f5690550df8d84a6c557c3691a1e6659c1ebbb741ebf20f1da2fb8f16d2b -->

[English](README.md) | [繁體中文](README.zh-TW.md) | **简体中文** | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文档译自英文版 [README.md](README.md)，两者如有出入，以英文版为准。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> 一个轻量、后端可插拔的 FastAPI 幂等性（idempotency）装饰器，专为支付和需要安全重试的 API 设计。

支持使用 Redis 作为后端，实现去重、分布式锁和响应缓存。

---

## ✨ 功能特性

- ✅ 开箱即用地支持 `Idempotency-Key` 请求头
- 🔒 基于 Redis 的锁，防止重复执行
- ⚡️ 同步和异步后端，自动识别
- 🧠 请求签名校验（HTTP 方法 + 路径 + 排序后的查询参数 + 请求体，默认还包括 `Authorization` 和 `Cookie` 请求头）
- 👥 可选的 `key_scope`，让不同用户或租户的键彼此分开
- 🤝 可选的 `@coalesce`，让没有 `Idempotency-Key` 的并发相同 `GET` 请求共用端点的一次执行，可以在每个工作进程内，也可以通过能执行 Lua 脚本的 Redis 跨工作进程和 pod
- ⏳ 可配置的 `wait_timeout` 行为
- 🔁 从缓存中原样重放响应（响应体字节、状态码和响应头），适用于 dict、list、Pydantic 模型、`response_model` 路由以及任何非流式的 `Response`
- 🚫 默认不缓存 5xx 响应，因此出现临时错误后，重试仍有可能成功
- 🧵 支持 `async def` 和普通 `def` 端点
- 🔢 内存后端，用于测试或本地使用

---

## 📦 安装

```bash
pip install idemptx
```

需要 Python 3.10 及以上版本，并会安装 redis-py `>=4.5.5,<9`。支持哪些 Redis 服务器、哪些客户端配置需要注意，请参阅 [Redis 兼容性](#-redis-兼容性)。

---

## 🚀 快速开始

```python
import redis
from fastapi import FastAPI, Request
from idemptx import idempotent, install_exception_handlers
from idemptx.backend import RedisBackend

app = FastAPI()
install_exception_handlers(app)  # turn idempotency errors into 400/409/422 responses instead of 500
client = redis.Redis(host='localhost', port=6379, db=0)
redis_backend = RedisBackend(client)

@app.post('/orders')
@idempotent(storage_backend=redis_backend)
async def create_order(request: Request):
    return {'status': 'created'}
```

> ⚠️ 端点需要一个类型注解为 `Request` 的参数，名称随意（例如 `req: Request`）。

客户端为每个操作在 `Idempotency-Key` 请求头中发送一个新的随机值，例如 UUID v4，并在每次重试该操作时，用同一个键发送同一个请求。键为什么不能是可预测的，请参见“限制”中的“用户之间的隔离”。

---

## 💡 示例

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) 是一个在 Docker Compose 中与 Redis 一起运行的支付 API，使用本文档为支付推荐的设置。用 `docker compose up --build` 启动它，再运行它的演示程序 `python3 client.py`：演示程序会重试一笔支付、把这笔支付的幂等键用于另一笔不同的支付、在一笔支付仍在处理时重试，并发送一笔不带幂等键的支付，最后打印每个响应，以及每笔支付被扣款的次数。示例的 README 解释了每个响应和每项设置。

---

## 🚦 错误响应

`@idempotent` 通过抛出异常来报告问题。`install_exception_handlers(app)` 会注册一个处理器，用 IETF 草案 [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) 推荐的状态码来响应这些异常。如果不注册，FastAPI 会把它们当作未处理的错误，客户端会收到 `500 Internal Server Error`。

| 场景 | 异常 | 状态码 | 额外响应头 |
|---|---|---|---|
| 缺少 `Idempotency-Key` 请求头（且 `required=True`） | `MissingKeyException` | `400` | |
| 同一个键被用于签名不同的请求（且 `validate_signature=True`） | `ConflictRequestException` | `422` | |
| 该键仍在被另一个请求处理 | `RequestInProgressException` | `409` | `Retry-After: 1` |

响应体采用 FastAPI 惯用的错误格式，例如 `{"detail": "Missing Idempotency-Key"}`。每个异常还提供 `status_code`、`detail` 和 `headers`，你可以用它们自行构造响应。

`key_scope` 抛出的 `HTTPException` 会原样到达客户端。如果它抛出其他任何异常，或者返回的值不是有效的范围（不是空白、并且能以 UTF-8 编码的字符串），请求会以 `RuntimeError` 失败；无论是否安装了处理器，结果都是 `500`：参见[用 `key_scope` 按用户或租户隔离键](#用-key_scope-按用户或租户隔离键)。

请求比较的对象是其键所存储的响应，因此在带有该键的第一个请求仍在执行时，发来的另一个不同请求会得到 `409`（设置了 `wait_timeout` 时则会等待），而不是 `422`。第一个响应存储之后，它才会得到 `422`；如果那个响应不会被缓存（参见 `cache_status_codes`），它则会作为一个新请求执行。

> ⚠️ 0.3.0 的行为变更：同一个键被用于不同的请求时，结果是 **422**。0.2.x 没有提供处理器，而本项目自己的测试把这种情况映射为 409。如果要保持 409，请为 `ConflictRequestException` 注册你自己的处理器。

你自己为其中某个异常注册的处理器，优先于 `install_exception_handlers` 注册的处理器。为它们的基类 `IdempotencyException` 注册的处理器，只有在调用 `install_exception_handlers(app)` 之后注册时才会优先：如果在之前注册，它会被替换。要修改 `Retry-After` 的值，请设置 `RequestInProgressException.default_retry_after`（单位为秒）。

---

## 🔧 高级用法

```python
@idempotent(
    storage_backend=redis_backend,
    key_ttl=86400,
    required=True,
    wait_timeout=3.0,
    validate_signature=True,
    signature_headers=('authorization', 'cookie', 'x-api-key'),
    cache_status_codes=range(200, 500),
    lock_ttl=30,
    on_cache_error='hold_lock',
    key_scope=user_scope,
)
```

这个示例按照 `idempotent()` 参数的顺序列出了所有选项。最后一个选项 `key_scope` 只能按名称传入；`user_scope` 代表一个函数，例如[用 `key_scope` 按用户或租户隔离键](#用-key_scope-按用户或租户隔离键)中的那个。

- `key_ttl`（默认 `3600`，即 1 小时）：已完成的响应保留在缓存中以供重放的秒数。必须大于 0。参见[如何选择 `key_ttl`](#如何选择-key_ttl)。
- `wait_timeout`（默认 `0`）：当另一个请求持有同一个键的锁时，最多等待这么多秒（每 0.1 秒检查一次）：该请求的缓存响应一出现就立即重放；如果那个请求释放了键却没有缓存任何响应（它失败了，或者它的响应不会被缓存），本请求会接管这个键并执行端点。`0` 会立即以 `RequestInProgressException`（409）响应；等待结束时另一个请求仍持有锁的，也是如此。
- `validate_signature`（默认 `True`）：将请求的哈希与该键存储的哈希进行比较，两者不同时抛出 `ConflictRequestException`（422）。哈希涵盖 HTTP 方法、路径、按名称排序的查询参数、原始请求体字节，以及 `signature_headers` 中列出的请求头。设为 `False` 时不计算哈希，任何复用某个键的请求都会拿到缓存的响应，无论是谁发送的（使用 `key_scope` 时，则是任何范围相同的请求）。
- `signature_headers`（默认 `('authorization', 'cookie')`）：纳入签名的请求头（不区分大小写）。使用默认值时，用其他凭据（另一个用户的令牌或会话 cookie）复用某个键的请求会得到 422，而不是第一个响应；除非 `key_scope` 让这两个请求的范围不同，这时第二个请求会作为新请求执行。发送相同凭据的用户，例如共用同一个 API 密钥的团队成员，签名也相同。缩减这个列表之前，请先阅读下文“限制”中的“用户之间的隔离”，并加入你的客户端用于身份验证的其他任何请求头。它必须是由名称组成的序列，不能是单个字符串。
- `cache_status_codes`（默认 `range(100, 500)`，即 5xx 以外的全部）：其响应会被缓存并重放的状态码。其他状态码的响应仍会返回，但不会被缓存，因此用同一个键重试时会再次执行端点。例如 `range(200, 300)` 只缓存成功的响应，`range(100, 600)` 则缓存全部。
- `lock_ttl`（默认 `30`）：端点执行期间，请求对其键所持有的锁的存活时间，单位为秒（须大于 0）。只要请求仍在处理，锁就会每 `lock_ttl / 3` 秒续期一次，因此端点的执行时间可以超过 `lock_ttl`；`lock_ttl` 只限定崩溃或卡住的进程最多让这个键保持锁定多久。在那之后，用同一个键重试会再次执行端点。
- `on_cache_error`（默认 `'hold_lock'`）：端点返回了要缓存的响应，但无法确认响应已存储时（因为后端抛出了异常，或者请求在此期间被取消，参见下文“存储失败”），锁如何处理。`'hold_lock'` 会尝试保留锁直到 `lock_ttl` 到期，因此在这段时间内的重试会得到 `RequestInProgressException`（409），而不是再次执行端点。`'release_lock'` 会尝试立即释放锁（fail-open：除非响应实际上已经存储，否则重试会再次执行端点）。两者都只作用于本请求仍持有的锁。
- `required`（默认 `True`）：设为 `False` 时，没有 `Idempotency-Key` 请求头的请求会照常执行端点，不加锁也不缓存，而不是抛出 `MissingKeyException`（400）。
- `key_scope`（默认 `None`，仅限关键字）：一个函数，接收请求并返回它的范围：一个不是空白、并且能以 UTF-8 编码的字符串，例如已认证的用户或租户的 ID。范围不同的请求绝不会共用锁或缓存的响应。每个带有 `Idempotency-Key` 的请求都会调用它一次。设为 `None` 时，键与不使用这个选项时相同。参见[用 `key_scope` 按用户或租户隔离键](#用-key_scope-按用户或租户隔离键)。

### 如何选择 `key_ttl`

只有在响应仍在缓存中时，也就是第一个请求存储响应后的 `key_ttl` 秒内，重试才能拿到已存储的响应。之后再用同一个 `Idempotency-Key` 发送的请求会作为新请求，再次执行端点。请选择比客户端可能再次发送请求的时间更长的 `key_ttl`：

- 默认的 1 小时覆盖客户端的自动重试，以及短暂中断后再次发送的请求，例如断线了几分钟的客户端发送的请求。
- 对于绝不能执行两次的操作，例如支付和订单，请使用 24 小时，并按下文所示为它预留 Redis 内存。作为对比，Stripe 的 API v1 会在幂等键存在至少 24 小时后将其删除（[Idempotent requests](https://docs.stripe.com/api/idempotent_requests)），而 Powertools for AWS Lambda 的幂等性工具默认将记录保留 1 小时（[Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)）。

`key_ttl` 按端点设置，因此只有需要更长 `key_ttl` 的端点才会为此多占用内存：

```python
@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60)  # 24 hours
async def create_payment(request: Request):
    return {'status': 'paid'}
```

**内存用量**：Redis 会保存最近 `key_ttl` 秒内缓存的每个响应，因此它们大约占用：

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

只统计会存储响应的请求：重放，以及不会被缓存的响应（参见 `cache_status_codes`），都不占用内存。如果流量有波动，请统计最繁忙的、长度为 `key_ttl` 的时间段内缓存的响应数，而不是用速率乘以 `key_ttl`。缓存的响应占用的内存比它的响应体多：idemptx 以 base64 编码存储响应体，使其变为原来的 4/3 倍，并把它放在一条包含状态码、响应头和请求签名的 JSON 记录中，而 Redis 还会为每个键加上自身的开销。用 Redis 7.4 和 8.12 实测，响应体不超过 4 KB 的响应占用响应体的 4/3 再加上最多约 1 KB，例如 2 KB 的 JSON 响应体占用 3.6 到 3.8 KB。更大的响应在此之外还会占用更多内存，因为 Redis 的内存分配器（allocator）会把每个值向上取整到它的某个大小等级（size class）：6 KB 的响应体占用响应体的 4/3 再加上 2.1 KB，64 KB 的响应体则是再加上 10.8 KB。要查看你的响应占用多少内存，请对 idemptx 存储的几个键（使用默认前缀时为 `idempotency:cache:{...}`）执行 `MEMORY USAGE`。

响应体为 2 KB、每条按 4 KB 计算时（1 KB = 1024 字节，1 MB = 1024 KB，1 GB = 1024 MB）：

| 每秒缓存的响应数 | `key_ttl=300`（5 分钟） | `key_ttl=3600`（1 小时，默认） | `key_ttl=86400`（24 小时） |
|---|---|---|---|
| 1 | 1.2 MB | 14 MB | 338 MB |
| 10 | 12 MB | 141 MB | 3.3 GB |
| 100 | 117 MB | 1.4 GB | 33 GB |

锁占用的内存很少：每个处理中的请求一个小键。请在估算值之上为 Redis 留出充足的余量，并防止它淘汰 idemptx 的键：参见 [Redis 兼容性](#-redis-兼容性)中的“内存上限与淘汰”。

> ⚠️ 0.3.0 的行为变更：0.2.x 默认将响应保留 300 秒，第一个候选版本 0.3.0rc1 也是如此。采用新的默认值后，在升级后一小时内，Redis 保存的缓存响应最多会变为原来的 12 倍。请确保它有足够的空间，或者传入 `key_ttl=300` 以保留旧的默认值。

### 用 `key_scope` 按用户或租户隔离键

没有 `key_scope` 时，请求按它的 HTTP 方法、路径和 `Idempotency-Key` 存储，因此两个用户发送相同的键时，他们的请求会共用同一个锁和同一个缓存的响应：只有签名检查能防止第二个用户收到第一个用户的响应（参见“限制”中的“用户之间的隔离”）。使用 `key_scope` 时，每个请求还会按它的范围（scope）存储，范围是你的函数为该请求返回的字符串，例如已认证的用户或租户的 ID。范围不同的请求绝不会共用锁或缓存的响应，无论它们的签名如何：每个用户或租户的每个键只会执行一次端点，并拿到自己的响应。

这个函数只接收 `Request`，不接收其他任何参数。idemptx 会在中间件（middleware）和端点的依赖项运行之后、读取缓存或获取锁之前，对每个带有 `Idempotency-Key` 的请求调用它一次。FastAPI 不会解析这个函数的参数，所以它不能声明自己的依赖项：它从 `request.state` 或 `request.user` 读取你的认证已经验证过的身份。FastAPI 只把依赖项的返回值交给端点，因此依赖项还必须把身份放进 `request.state`。如果想让你的认证依赖项保持原样，可以用另一个这样做的依赖项包装它：

```python
from dataclasses import dataclass

from fastapi import Depends, Request
from idemptx import idempotent


@dataclass(frozen=True)
class User:
    id: str  # stable, unique and never reused, e.g. the user's primary key


def get_current_user(request: Request) -> User:
    ...  # your authentication: verify the token or session, or raise HTTPException(status_code=401)


def payment_user(request: Request, user: User = Depends(get_current_user)) -> User:
    # Share the user that get_current_user verified with user_scope.
    request.state.payment_user = user
    return user


async def user_scope(request: Request) -> str:
    user = getattr(request.state, 'payment_user', None)
    if not isinstance(user, User):
        raise LookupError('payment_user did not run for this request')
    if not isinstance(user.id, str) or not user.id.strip():
        raise ValueError('the user has no valid ID')
    return f'user-v1:{user.id}'


@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60, key_scope=user_scope)
async def create_payment(request: Request, user: User = Depends(payment_user)):
    return {'status': 'paid', 'user': user.id}
```

`get_current_user` 也可以自己设置 `request.state`，但用 `app.dependency_overrides[get_current_user]` 替换它的测试就会跳过这一步，它们带有键的请求会得到 `500`。包装它的依赖项（例如 `payment_user`）在这些覆盖下仍能正常工作。如果端点用 `Security(get_current_user, scopes=[...])` 获取用户（这是 OAuth2 的 scope，与 `key_scope` 无关），请让包装它的依赖项以相同的 scopes 使用 `Security`，并且不要再添加不带这些 scopes 的 `get_current_user` 依赖项：否则 FastAPI 会对每个请求认证两次。

这个函数只能有 `Request` 这一个参数（另外可以有 `*args` 和 `**kwargs`），否则 `@idempotent` 在应用时就会抛出 `TypeError`。其他参数无论默认值或标注是什么，只要没有被 `functools.partial` 绑定，一律不接受：FastAPI 不会解析这些参数，所以其中的 `Depends(...)`、`Header()` 或 Pydantic 的 `Field()` 对每个请求都会保持同一个值，范围也会随之相同。经过 `functools.wraps` 包装的函数、绑定方法（bound method）及其 `__call__`，以及对象的 `__call__` 也是如此：idemptx 会沿着调用找到实际运行的函数，并从它的代码读取参数，不会读取或求值任何标注，也不会运行你的其他代码，例如 `property` 或 `__repr__`。无法继续追踪的调用会被拒绝：用 C 编写的函数或其他可调用对象，例如 `len`、`lru_cache` 的包装器，或者 `operator.call` 和 `Context.run`，后两者会把 `Request` 转交给 idemptx 无法检查的代码（`operator.attrgetter`、`itemgetter` 和 `methodcaller` 除外，它们只接收 `Request`）；由 `property` 计算出来的 `__call__`；重写了 `__call__` 的 `partial` 子类；被设为类的 `__call__` 的 `partial`（请改写成 `staticmethod(partial(...))`）；以及绕回自身的调用、需要超过 64 步的调用（途中每个 partial、方法、对象和包装器，以及最终到达的函数，各算一步），或者绑定超过 256 个参数的调用。如果要通过这些对象调用函数，请在你自己编写的函数里进行这次调用。如果要给函数其他值（例如前缀），不要写成带默认值的参数：`def user_scope(request, prefix='user-v1')` 会被拒绝。请改为在闭包（closure）里定义函数，例如由 `def make_scope(prefix)` 定义并返回它；或者用 `functools.partial` 绑定这个值，绑定其他参数后只留下一个位置给 `Request`：按关键字绑定，例如对 `def scope(request, prefix)` 使用 `partial(scope, prefix='user-v1')`；按位置绑定，例如对 `def scope(prefix, request)` 使用 `partial(scope, 'user-v1')`（位于 `Request` 之前的参数只能按位置绑定）；或者在 Python 3.14 及以后，在占住 `Request` 位置的 `functools.Placeholder` 之后按位置绑定，例如对 `def scope(request, prefix)` 使用 `partial(scope, Placeholder, 'user-v1')`。`partial` 必须绑定 `Request` 以外的每一个参数，而且绑定的值不能是 `Depends(...)`、`Header()` 或其他 FastAPI 会解析的值。

使用 Starlette 的 `AuthenticationMiddleware` 时，函数可以读取 `request.user`。请检查用户已经通过认证并且有 ID：匿名请求的用户是 `UnauthenticatedUser`，它的 `display_name` 是 `''`，因此 `f'user-v1:{request.user.display_name}'` 会让每个匿名请求都得到相同的范围 `'user-v1:'`。

```python
from fastapi import HTTPException
from starlette.authentication import SimpleUser


def require_user(request: Request) -> None:
    if not request.user.is_authenticated:
        raise HTTPException(status_code=401)


async def user_scope(request: Request) -> str:
    user = request.user
    if not user.is_authenticated or not isinstance(user, SimpleUser) or not user.username.strip():
        raise LookupError('no authenticated user')
    return f'user-v1:{user.username}'  # the user's ID, as your AuthenticationBackend sets it


@app.post('/orders', dependencies=[Depends(require_user)])
@idempotent(storage_backend=redis_backend, key_scope=user_scope)
async def create_order(request: Request):
    return {'status': 'created'}
```

在默认的签名检查（`validate_signature=True`）下，并且已调用 `install_exception_handlers(app)` 时，请求的处理方式如下：

| 请求 | 结果 |
|---|---|
| 没有 `Idempotency-Key` | 不调用 `key_scope`。`required=True` 时返回 `400`；`required=False` 时执行端点，不加锁也不缓存。 |
| `key_scope` 抛出 `HTTPException` | 该异常的响应，例如带有 `WWW-Authenticate` 响应头的 `401`，idemptx 的日志中不会有任何记录。请求不会读取缓存、获取锁或执行端点。 |
| `key_scope` 抛出其他异常，或者没有返回有效的范围 | `500`（`RuntimeError`，无论是否使用 `install_exception_handlers`），并在日志中记录一个错误。请求不会读取缓存、获取锁或执行端点。 |
| `key_scope` 运行期间被取消 | 取消照常生效，idemptx 的日志中不会有任何记录。请求不会读取缓存、获取锁或执行端点。 |
| 范围和键都与已存储的响应相同 | 重放已存储的响应（`X-Idempotency-Status: hit`）；如果请求的签名与已存储的请求不同，则为 `422`。第一个请求执行期间：`409`，或者在设置了 `wait_timeout` 时等待。 |
| 范围不同、键相同 | 新请求（`new`）：它不会等待另一个范围的请求，不会与之冲突，也不会重放它。 |

有效的范围是既不是空字符串、也不是只有空白字符，并且能以 UTF-8 编码的字符串：例如含有孤立代理字符（lone surrogate）的字符串就不是。没有使用 `install_exception_handlers` 时，`400`、`409` 和 `422` 都会变成 `500`（参见[错误响应](#-错误响应)）。设置 `validate_signature=False` 时，范围和键都与已存储的响应相同的请求会得到该响应，无论它的签名是什么。

需要注意的事项：

- **重放时不会执行端点**，所以端点函数体中的检查也不会执行。请在依赖项或中间件中对每个请求进行认证和授权，它们在重放时也会运行。否则，权限在此之后被缩减的请求，例如带着已经不能再付款的令牌、并且 `signature_headers=()` 的请求，仍会收到为它的范围存储的响应。
- **使用经过认证且稳定的身份**。范围决定了请求能收到谁的响应。请从你的认证验证过的信息推导范围，绝不要使用客户端可以随意设置的请求头或参数（在你的应用确认用户属于某个租户之后，就可以使用该租户请求头）。不要使用令牌、电子邮件地址或显示名称，它们会改变或可能被复用：请使用稳定、绝不会分配给其他人的 ID。
- **宁可失败，也不要共用**。请求没有身份时，请抛出异常。不要把 `None` 或空的 ID 格式化进字符串（`f'user-v1:{None}'` 是有效的范围，而且每个这样的请求都相同），也不要退回到共用的值，例如 `'anonymous'`。
- **每次尝试都使用相同的范围**。重试必须得到第一次尝试的范围，否则会再次执行端点：不要从尝试之间会变化的东西推导范围，例如令牌、会话 ID 或时间。
- **标明范围标识的对象，并加上版本**。以身份的种类和版本开头，例如 `user-v1:<id>` 或 `tenant-v1:<id>`，让不同种类的 ID，或者你替换掉的 ID 方案中的 ID，绝不会得到相同的范围。如果范围组合了多个值，请先逐一验证，再以不会产生歧义的方式组合，例如 `json.dumps(['user-v1', tenant_id, user_id])`。
- **使用 `request.state`，而不是 `ContextVar`**。普通的 `def` 依赖项在工作线程中运行，它设置的 `ContextVar` 在它返回时就会丢失。请通过 `request.state` 传递身份。
- **不要动请求体**。不要在函数中用 `request.stream()` 或 `request.form()` 读取请求：idemptx 将无法再次读取请求体来计算请求签名。
- **一个 `Request` 参数**。和任何使用 `@idempotent` 的端点一样，端点需要一个标注为 `Request` 的参数；函数收到的就是那个请求。
- **挂载的应用**。用 `app.mount(...)` 挂载的子应用不会运行它所挂载到的应用的依赖项（`FastAPI(dependencies=[...])`）：请在子应用或它的路由上声明设置 `request.state` 的依赖项，否则它每个带有键的请求都会得到 `500`。中间件则会覆盖挂载的应用。
- **除非会阻塞，否则使用 `async def`**。`async def` 函数在事件循环上运行；这种函数的 `partial` 或绑定方法，以及 `__call__` 是这种函数的对象，也都在事件循环上运行：idemptx 是根据调用最终到达的函数的代码来判断这一点的。普通的 `def` 函数在工作线程中运行，每个事件循环同时最多 40 个，与运行普通 `def` 端点和依赖项的线程池相互独立。它无法被中断：即使请求已被取消，它仍会占用其线程直到返回；被 anyio 取消作用域取消的请求，也要到那时才会结束。只读取 `request.state` 或 `request.user` 的函数最好写成 `async def`。如果函数返回可等待对象（awaitable），idemptx 会等待它一次。它返回的 `Task` 或 `Future` 仍归应用所有：即使请求被取消，idemptx 也绝不会取消它。它返回的协程如果在请求被取消时还没有开始，就会被关闭。每个带有键的请求都会运行它，重放也包括在内，所以请让它保持快速并且没有副作用。
- **隐私**。idemptx 只把范围哈希进键中：它既不会把范围写入日志，也不会存储它。函数失败时（抛出 `HTTPException` 以外的异常，或者没有返回有效的范围；`HTTPException` 会原样到达客户端，也不会记录到日志），idemptx 会在日志中记录一个错误，包含函数的名称、HTTP 方法、路由自身的路径模板、出了什么问题，以及异常或返回值的类型，例如 `key_scope user_scope failed for POST /payments: raised (LookupError)`，但不包含范围、请求的实际路径、异常的消息或它的 traceback。路径模板是路由在它自己的应用中的模板：对于用 `app.mount('/tenants/{tenant}', ...)` 挂载的应用，挂载匹配到的那段路径（例如租户的名称）不会记录到日志。

**配合 `key_scope` 使用 `signature_headers`**：在同一个范围内，签名检查仍然适用，所以除非你有理由更改，请保留默认值 `('authorization', 'cookie')`。使用默认值时，用更新后的访问令牌发送的重试会得到 `422`，和没有 `key_scope` 时一样。如果范围是已认证的用户，你可以去掉 `authorization`，即 `signature_headers=('cookie',)`，让这样的重试改为拿到已存储的响应，但前提是响应可以交给该用户的每一个令牌和会话：重试收到的响应与存储时完全相同，包括响应体和 `Set-Cookie` 响应头，因此权限较少的会话，或者另一台设备上的会话，会收到第一个会话拿到的内容。只有在相同的条件下才去掉 `cookie`，并保留你的响应所依赖的其他任何请求头。

**启用、更改或停用 `key_scope`**：从 0.3.x 或 0.4.0 升级到 0.4.1，且不设置 `key_scope`、也不更改其他选项时，请求头名称全为小写的请求会保留它们的存储用键和签名：已升级和未升级的进程对这类请求共用锁和已存储的响应，所以你可以逐个升级它们。在 0.4.1 之前，idemptx 只按小写名称查找 `Idempotency-Key` 和 `signature_headers` 中的请求头：如果服务器或中间件交给你的应用的名称有其他大小写形式，请在升级之前先阅读[更新日志中从 0.4.0 升级的说明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)。从 0.2.x 升级则不同：0.3.0 及之后的版本不会读取 0.2.x 存储的响应和锁，所以请在部署之前按照[更新日志中的升级步骤](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)操作。在端点上设置 `key_scope`、更改它的返回值或移除它，都会改变该端点请求的键：在更改之前发送的尝试和在更改之后发送的重试不再共用锁或已存储的响应，所以重试会再次执行端点，即使第一次尝试仍在执行也是如此。idemptx 绝不会用两个键查找同一个请求（不做双重读取）：它无法原子地同时检查两者，而且没有范围的已存储响应并没有记录它属于谁。等待 `lock_ttl` 或 `key_ttl` 过去，也不能让这个更改变得安全：请求在执行期间会一直持有它的锁，而客户端可能在超过 `key_ttl` 之后才重试。因此：

- 同时更改为该端点提供服务的每一个进程，或者对请求进行路由，让同一个操作的所有尝试都到达设置相同的进程：设置不同的进程看不到彼此的锁。
- 在该端点没有请求正在处理时进行更改，或者在客户端可能重试的期间内，持续把更改之前开始的操作的请求发送到使用旧设置的进程。
- 如[锁的已知限制](#锁的已知限制)所述，在记录该副作用的系统中也要防止不能发生两次的事情，让再次执行端点的重试无法重复它的副作用：在同一个数据库事务中记录该操作的唯一 ID，或者把该操作的 ID 交给支持幂等键的支付服务商。只有当服务商按与你的范围相同的身份把键分开时，例如每个租户都有自己的服务商账户，才把 `Idempotency-Key` 原样传给它：通过多个租户共用的账户，发送相同键的两个租户会得到同一个操作的结果。否则，请传递一个在租户之间、操作之间都不同，并且每次尝试都相同的 ID，例如 `json.dumps([tenant_id, idempotency_key])`，或者客户端每次尝试都会发送的订单 ID。
- 变更之前开始的操作沿用它们原来的下游 ID：如果你传给服务商的值会随设置改变，那么无论是启用 `key_scope` 还是再次停用它，这些操作的重试都要继续使用之前的 ID。

### 锁与并发

- 请求在执行端点之前，先获取其键（HTTP 方法、路径和 `Idempotency-Key`，使用 `key_scope` 时再加上它的范围）的锁，获取之后再检查一次缓存，因此如果在此期间已经存储了响应，就会改为重放该响应。
- 锁属于获取它的那个请求：锁已过期的请求，无法释放或续期接管了这个键的请求所持有的锁，也绝不会覆盖那个请求存储的响应。
- 如果发现锁在端点开始之前就已过期，端点不会执行：请求会重放已存储的响应，或者在其 `wait_timeout` 结束之前重新获取这个键，否则以 `RequestInProgressException`（409）响应。普通 `def` 端点在获得工作线程时会再检查一次，因为它可能等待过工作线程。
- 如果请求在端点返回之后、响应存储之前被取消，`on_cache_error` 与存储出错时一样适用。执行中被取消的 `async def` 端点会被中断，锁也会被释放，因此重试会再次执行它。普通 `def` 端点无法在其工作线程中被中断：请求会持有锁，直到端点返回，接着在时限内尝试存储其响应（参见下文“存储失败”），之后才让取消生效。只有响应确实存储了，重试才会重放它；如果无法确认是否存储，即适用 `on_cache_error`。
- 除了服务器会取消请求一次（例如在其关闭时），包住请求的 anyio 取消作用域（cancel scope）也可能取消请求：基于取消作用域实现的请求超时中间件（middleware），或者 Starlette 的 `BaseHTTPMiddleware` 在其 `dispatch` 放弃 `call_next` 时（例如 `asyncio.wait_for(call_next(request), timeout)` 抛出 `TimeoutError`）。anyio 不会中断在工作线程中运行的工作，`run_in_threadpool` 也不例外，但这项工作结束之后，`async def` 端点会在下一个会检查取消的 `await` 处被中断。只有返回了值的端点，其响应才会如上所述被存储。等待整个应用结束的超时中间件（基于取消作用域实现的就是如此），要等请求处理完毕才会响应：对 `def` 端点而言，就是端点返回、且请求已存储其响应或放弃存储之后。其他中间件何时响应，取决于其实现方式。
- 在 uvicorn 下，客户端断开连接不会取消请求：端点会执行到结束，其响应也会被存储，因此客户端的重试在端点执行期间会得到 `409`，之后则得到重放的响应。
- 锁是一种租约（lease），并不保证端点的副作用恰好只发生一次：参见[锁的已知限制](#锁的已知限制)。

### 存储失败

下面说明存储后端抛出异常时（例如无法连接 Redis）会发生什么。抛出异常的调用仍可能已经生效：连接可能在 Redis 执行了命令之后、回复到达之前断开。因此 idemptx 把这类调用的结果视为未知，而不是失败：

- 如果读取缓存或获取锁失败，异常会向上抛出（导致 `500`），端点不会执行。获取锁失败时，请求还会尝试用自己的令牌释放锁，以防后端在出错之前其实已经获取了锁；这样做无法释放其他请求持有的锁。
- 如果存储响应失败，错误会连同 traceback 记录到日志，客户端仍会收到响应，并带有 `X-Idempotency-Status: new`。响应是否已存储无法确认：它可能已经存储，那么重试就会重放它。如果没有存储，在 `on_cache_error='hold_lock'`（默认）下，请求会尝试保留锁直到 `lock_ttl` 到期，因此在这段时间内的重试会得到 `RequestInProgressException`（409）；在那之后，用同一个键重试就会再次执行端点；如果使用 `'release_lock'`（改为尝试释放锁），则立即就会如此。保留或释放都只作用于本请求仍持有的锁。
- 本来就不会被缓存的响应（其状态码不在 `cache_status_codes` 中，或者是流式响应或文件响应）绝不会写入后端，锁也会照常释放。无法序列化的返回值（例如未通过 `response_model` 验证）也一样，其错误会像端点本身的错误一样向上抛出。
- 如果续期锁失败，错误会记录到日志，并重试续期。如果释放锁失败，错误会记录到日志，响应照常返回；仍被持有的锁会在 `lock_ttl` 之后过期。
- 请求结束时，最多等待 5 秒处置锁（释放或保留）。如果请求在端点执行时被取消，它会先最多等待 5 秒序列化并存储端点的响应，因此端点返回之后总共最多等待 10 秒，不包括端点本身执行的时间。之后请求就不再等待，即使后端没有因取消而停下也一样，并按存储或处置失败继续执行；仍被持有的锁会在 `lock_ttl` 之后过期。这些时限只在事件循环还能执行其他工作时成立。阻塞事件循环的代码，例如 `render` 执行很久的响应类，会推迟它们：在那段代码返回之前，请求无法停止等待，因此时间到了之后响应仍可能被存储，锁的处置也会推迟同样长的时间。放弃等待并不会撤回已发送的写入：它仍可能稍后完成，但绝不会覆盖其他请求存储的响应。像 `RedisBackend` 这类同步后端的调用，如果到那时还没开始，就不会再开始；已经开始的调用则会占用其工作线程直到返回，仍计入每个事件循环 40 个工作线程的上限，因此在这么多调用卡住期间，其他后端调用（包括锁的续期）都要等待工作线程。

### 日志记录

idemptx 通过 `idemptx` logger 及其下级 logger（`idemptx.decorator`、...）的警告和错误，报告需要注意的情况，例如 `Lost idempotency lock ...`、无法存储的响应，或者失败的 `key_scope`。如果你的应用没有配置 logging，Python 会通过它的最后兜底处理器（last-resort handler）输出这些消息：只有消息本身，没有时间、级别或 logger 名称。uvicorn 默认的 logging 配置只覆盖 uvicorn 自己的 logger。下面是最简单的配置，请在应用启动时执行：

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🤝 合并没有 Idempotency-Key 的并发请求

### 它做什么，不做什么

`@coalesce()` 让没有 `Idempotency-Key` 的并发相同 `GET` 和 `HEAD` 请求共用端点的一次执行：其中一个请求执行端点时，键相同的其他请求会等待，并各自得到那个请求的响应的一份副本，而不是再次执行端点。当许多客户端同时请求同一样东西时，它对执行起来缓慢或代价高昂的端点有帮助，例如报表或对另一个服务的调用。它需要按路由显式启用。

- **它不是幂等性**。它不缓存任何东西：在响应分发出去之后才到达的请求会再次执行端点。它无法防止写操作（例如支付）发生两次；要做到这一点，请使用 `@idempotent`。
- **它是尽力而为的**。当响应无法共用、端点抛出异常、请求的 `wait_timeout` 用完，或者已经有 `max_in_flight` 个键正在合并时，请求会自己执行端点。`@coalesce` 绝不会用它自己的错误来响应。
- **请求在每个事件循环内合并**，通常也就是在每个工作进程内：到达另一个工作进程的请求会在那里执行端点。使用 Redis 的 `storage_backend`、并且它的服务器能执行 Lua 脚本时，请求也会跨工作进程和 pod 合并：请参阅[跨工作进程与 pod](#跨工作进程与-pod)。

要查看它节省了多少，请把 `idemptx.coalescing` logger 设为 `DEBUG`：每一组键相同的请求（没有其他请求加入的请求自成一组）在关闭时，它会记录一行日志，包含 HTTP 方法、路由的路径模板、有多少请求等待过、有多少请求得到了共用的响应，以及这组请求的端点开始执行了几次（执行端点的请求被取消时，会超过一次），但不包含请求本身的任何内容。使用 Redis 的 `storage_backend` 时，它还会记录这组请求尝试在 Redis 中认领执行的次数，无论认领是否真正发送到了 Redis：这不是发送的命令数。在可以合并的请求中，得到共用响应的请求所占的比例，就是它节省的部分；同时也请关注 p95 和 p99 延迟。

### 示例

```python
from fastapi import FastAPI, Request
from idemptx import coalesce

app = FastAPI()


@app.get('/reports/{report_id}')
@coalesce(ignore_headers=('traceparent', 'tracestate', 'x-request-id'))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

对同一份报表的并发请求，如果凭据相同，并且除这三个追踪请求头以外的请求头也都相同，只会执行一次 `build_report`。与 `@idempotent` 一样，端点需要一个标注为 `Request` 的参数，并且可以是 `async def` 或普通 `def`。

### 哪些请求算作相同

只有 `GET` 和 `HEAD` 请求会被合并，并且其中以下请求除外：

- 带有 `Idempotency-Key` 请求头的请求，即使它是空的；
- 带有 `Range` 请求头，或者带有条件请求头（`If-Match`、`If-None-Match`、`If-Modified-Since`、`If-Unmodified-Since` 或 `If-Range`）的请求；
- 请求体大小未知（`Transfer-Encoding`）或大于 64 KiB 的请求，或者请求体被某个依赖项以流的形式读取过的请求；
- 依赖项修改了 FastAPI 的临时 `Response` 的请求，例如设置了 cookie 或状态码：每个请求都有自己的临时 `Response`，而共用的响应不会带上它（每个端点记录一次警告）；
- 在端点的路由之外调用端点的请求。

这些请求会像没有这个装饰器时一样执行端点。不会为它们调用 `key_func` 或 `key_scope`，除非是请求体让请求不能合并：请求体在这两个函数都被调用之后才读取。两个可以合并的请求，在键相同时即为相同：键包括 HTTP 方法（`GET` 和 `HEAD` 分开）、URL 的协议（scheme）、根路径、路径和原始路径、原始查询字符串、每个请求头及其按原有顺序排列的值、`key_scope` 返回的范围，以及请求体，并且限于同一个应用和同一个路由之内。因此默认情况下，凭据不同的请求（`Authorization`、`Cookie`、API 密钥……）绝不会共用响应，其他请求头不同的请求也不会，例如 `User-Agent` 或 `Accept-Language` 不同的请求。

**`ignore_headers`** 把请求头排除在键之外，例如每个请求都不同、会让任意两个请求彼此分开的追踪请求头：`traceparent`、`tracestate`、`baggage`、`x-request-id`、`x-amzn-trace-id`、`cf-ray`、`x-cloud-trace-context`、`sentry-trace`。请只排除你的响应不依赖的请求头。`authorization`、`proxy-authorization`、`cookie`、`host` 和 `x-api-key` 不能排除（应用装饰器时会抛出 `ValueError`）。

**`key_scope`** 接收一个函数，其契约与 `@idempotent(key_scope=...)` 相同，如[用 `key_scope` 按用户或租户隔离键](#用-key_scope-按用户或租户隔离键)中所述：范围不同的请求绝不会共用响应。范围只是把请求分开，并不对它们进行授权。请在依赖项中进行认证和授权，并让 `key_scope` 读取该依赖项验证过的身份。对于每个可以合并的请求，它会在 `key_func` 之后被调用一次；它抛出的 `HTTPException` 会原样到达客户端，而它抛出的其他任何异常，或者它返回的任何不是有效范围的值，都会让请求以 `500` 失败，与 `@idempotent` 一样。有范围时，请求头仍然保留在键中：同一个租户中凭据不同的用户，仍然不会共用响应。

**`key_func`** 接收一个以 `Request` 为参数的函数，它和 `key_scope` 一样可以是同步或异步的，其结果在键中代替原始查询字符串，例如排好序、并去掉了 `utm_source` 这类跟踪参数的查询参数。它只替换查询字符串，不替换其他任何部分：HTTP 方法、路径、请求头、范围和请求体都保留在键中。如果它返回 `None`，请求会自己执行端点。它必须返回一个不是空白、以 UTF-8 编码最多 4,096 字节的字符串，或者 `None`；它的错误与 `key_scope` 的错误一样处理。如果凭据通过查询字符串传递（`?api_key=...`），结果必须保留它们。

**`public=True`** 声明响应与请求者是谁无关：键中只包含 `Host`、`Accept`、`Accept-Encoding` 和 `Accept-Language` 请求头，因此来自不同用户、带有不同凭据的请求也会共用这个响应。它附带两项保护：`3xx` 响应（它的 `Location` 可能因用户而异）和带有 `Cache-Control: private` 的响应（每个端点记录一次警告）绝不会被共用。它不能与 `key_scope` 一起使用，也不能与非空的 `ignore_headers` 一起使用（`TypeError`）。请只对每个人都相同的响应使用它，例如公开的目录。

**不在请求头中的身份**。客户端证书（mTLS）、客户端的地址、由代理添加而你用 `ignore_headers` 排除了的身份请求头，或者查询字符串中被 `key_func` 丢弃的令牌：只在这些地方不同的请求具有相同的键，并会共用响应。请用 `key_scope` 把这类身份放进范围。idemptx 无法得知应用识别其客户端的每一种方式。在各方面都相同的匿名请求会被合并，这正是预期的行为。

### 哪些响应会被共用

执行端点的请求会得到它自己的响应，与没有这个装饰器时一样。其他请求只有在这个响应通过下面每一项检查时，才会得到它的一份副本；否则它们会各自执行端点，而且是同时执行。只有在有请求等待响应时，才会检查这个响应：没有人等待的响应会原样发送，不会记录警告。

| 响应 | 是否共用 |
|---|---|
| 状态码在 `share_status_codes` 中（默认：除 `206` 以外的 `2xx`，以及 `5xx`） | 是，前提是通过其余检查 |
| `1xx` 或 `206`，无论 `share_status_codes` 如何设置；使用 `public=True` 时的 `3xx` | 绝不 |
| `StreamingResponse`、`FileResponse` 或重写了 `__call__` 的响应类 | 否，并记录警告 |
| 不是 `bytes`、`bytearray` 或 `memoryview` 的响应体 | 否，并记录警告 |
| 设置在响应本身上的 `background` 任务 | 否，并记录警告 |
| `Set-Cookie` | 否，并记录警告 |
| 使用 `public=True` 时的 `Cache-Control: private` | 否，并记录警告 |
| `Vary: *`，或者列出超过 16 个请求头的 `Vary` | 否 |
| 超过 64 行响应头 | 否 |
| 重复或无效的 `Content-Length`，或者对于 `GET`，与响应体长度不符的 `Content-Length` | 否 |
| 响应体和响应头大于 `max_response_bytes`（默认：256 KiB） | 否 |
| 异常，包括 `HTTPException` | 绝不 |

每个端点、每种原因只记录一次警告。只有响应带有 `Vary` 和 `Content-Length` 时才会检查它们；超过 18 位数字的 `Content-Length` 被视为无效。只重写了 `render` 的响应类会被共用。每个请求都会得到一个属于自己的 `Response`，具有相同的状态码、响应头和响应体，因此中间件会照常处理每个响应；`HEAD` 响应会保留它的 `Content-Length`。端点通过注入的 `BackgroundTasks` 添加的后台任务只运行一次，随端点的那次执行一起运行；每个请求自己的依赖项添加的后台任务，则为该请求运行。如果响应带有 `Vary` 响应头，其中列出了被排除在键之外的请求头（通过 `ignore_headers` 或 `public=True`），那么这些请求头的值与执行端点的请求不同的请求不会得到这个响应，而会自己执行端点。

异常绝不会被共用：每个等待过的请求都会自己执行端点，如果再次失败，会得到它自己的异常。为了避免出故障的上游服务被每个等待中的请求调用，请在端点中捕获它的错误，并自己返回错误响应：`503` 默认会被共用。

```python
@app.get('/rates')
@coalesce()
async def rates(request: Request) -> Response:
    try:
        return JSONResponse(await fetch_rates())
    except UpstreamUnavailable:
        return JSONResponse({'detail': 'Rates are unavailable'}, status_code=503)
```

### 等待、截止时间与取消

- **`wait_timeout`**（默认 `None`，即不限制）是每个请求等待另一个请求的响应的时长，从它加入键相同的请求时开始计算。每个请求都有自己的截止时间。截止时间已过的请求会自己执行端点，它的响应不会交给其他任何请求。等待超时本身不会产生任何错误，例如 `503`：请求会得到它自己那次执行返回的结果。截止时间只限制等待：它绝不会停止正在执行的端点。分发响应时会再次检查截止时间，因此截止时间恰好在此之前过去的请求会自己执行端点，而不会得到这个响应。
- **执行端点的请求可能被取消**，被服务器取消，或者被 anyio 取消作用域取消（超时中间件，或者放弃 `call_next` 的 `BaseHTTPMiddleware`）。这时 `async def` 端点会像没有这个装饰器时一样被中断，下一个等待中的请求会执行它，使用它自己的依赖项。端点开始之后，这种情况最多发生三次，因此对于一组请求，端点最多执行四次；在那之后，每个仍在等待的请求都会自己执行端点；使用 Redis `storage_backend` 时，这次执行会被释放，让有请求在等待它的进程重新认领它。在端点开始之前被取消的请求会把它的位置交出去，不计入次数。
- **普通 `def` 端点**无法在其工作线程中被中断：线程开始之后被取消的请求会等待端点返回，把它的响应分发给等待它的请求（在 5 秒内；超过这个时间，那些请求会自己执行端点），然后才结束。使用 Redis `storage_backend` 时，响应只会交给它所在工作进程中的请求：请参阅“Redis 发生故障或很慢时”。在端点开始之前、等待工作线程期间截止时间已过的请求不会启动端点：它把这次执行转交出去，并自己执行端点。
- **`max_in_flight`**（默认 `1024`，按端点和事件循环计算）是可以同时合并的不同键的数量，仍在分发其响应的请求组也计算在内。达到这个数量时，带有其他键的请求会独自执行端点；键已在合并中的请求则总是等待。它不限制为同一个键等待的请求数量。

### 配合 `@idempotent` 使用

要重放带有 `Idempotency-Key` 的重试，同时合并没有它的并发请求，请按以下顺序叠加这两个装饰器，而且只能按这个顺序：路由，然后是 `@idempotent(..., required=False)`，然后是 `@coalesce(...)`，最后是 `async def` 端点。

```python
async def tenant_scope(request: Request) -> str:
    return f'tenant-v1:{request.state.tenant_id}'


@app.get('/orders')
@idempotent(storage_backend=redis_backend, required=False, key_scope=tenant_scope)
@coalesce(key_scope=tenant_scope)
async def orders(request: Request) -> list[Order]:
    return await list_orders(request.state.tenant_id)
```

- 带有 `Idempotency-Key` 的请求只经过 `@idempotent`，与没有 `@coalesce` 时完全一样：锁、缓存、`key_scope`，以及 `409` 和 `422` 响应。没有它的请求只经过 `@coalesce`，不进行任何锁或缓存操作。对每个请求，两个 `key_scope` 函数中最多只会调用一个。
- 使用 `required=True` 时，每个没有键的请求都会得到 `400`，因此 `@coalesce` 不会合并任何请求：应用装饰器时会记录一条警告。
- 空的 `Idempotency-Key` 请求头对 `@idempotent` 来说算作没有键，对 `@coalesce` 来说则算作有键：使用 `required=True` 时，请求会得到 `400`；使用 `required=False` 时，它既不会被缓存，也不会被合并。
- `@coalesce` 位于 `@idempotent` 之上、两者之间还有其他装饰器，或者两者之下是普通 `def` 端点，都会在应用时抛出 `TypeError`。如果两者之间的装饰器产生的包装器像 `functools.wraps` 那样，用 `__wrapped__` 指向它包装的函数，就能被检测到；不这样做的装饰器无法被检测到，同样不受支持。用在方法上时，请在类中应用两个装饰器，或在方法绑定之后（`obj.method`）两个都应用：`@idempotent` 应用在由 `@coalesce` 绑定出的绑定方法上，同样会抛出 `TypeError`，因为它调用端点时不会传入该方法所绑定的对象。

### 新鲜度与适用范围

| 情况 | 请求得到的内容 |
|---|---|
| 在同一个事件循环内 | 绝不会是在请求到达之前就已分发出去的响应 |
| 跨进程，Redis 正常工作时 | 同上，除非 Redis 的数据回退到过去的状态（见下文） |
| 跨进程，Redis 发生故障时 | 在每个工作进程内同上；跨工作进程时，与没有 Redis 时相同 |
| 在不执行 Lua 脚本的 Redis 上 | 在每个工作进程内同上；跨工作进程时，与没有 Redis 时相同 |
| 在相同的读取执行期间发生写入 | 那次读取的响应，而那次读取可能发生在写入之前 |

一组请求在其执行的响应分发出去时关闭：从那时起到达的请求会开始一次新的执行。因此，一个响应最多只落后端点的一次执行。在一个相同的请求执行期间到达的请求，会得到那个请求的响应，即使两者之间发生了写入：这正是合并的含义。要读取客户端刚刚写入的内容，请发送一个不会被合并的请求，例如让 `key_func` 对它返回 `None`。

没有 Redis 的 `storage_backend`，或者它的服务器不执行 Lua 脚本时，请求按事件循环合并。有多个工作进程时，对于到达它的每一组并发请求，每个工作进程都会执行一次端点。

使用能执行 Lua 脚本的 Redis 时，分布在多个进程中的一组请求，会在其中任何一个请求得到响应之前，在 Redis 中以一个脚本关闭：从那时起到达的请求，无论在哪个进程，都会开始一次新的执行。这次执行要等到关闭之后、分发完响应，才把响应发布到 Redis，保留 2 秒，而且只在有其他进程的请求在它关闭之前加入时才发布：只有这些请求会得到它。如果关闭这次执行失败，或总共耗时超过 100 ms（包括它的每一次往返，Redis 丢失了脚本时还要再多两次），响应仍会照常分发，但不会发布任何内容：其他进程中等待这次执行的请求，以及在 Redis 得知它已关闭之前在 Redis 中加入它的请求，都会转而进行一次新的执行。这只在 Redis 保留着它的数据时成立：如果 Redis 的状态回退到过去，原因可能是它的时钟被往回调、同时又丢失了一组请求的执行计数器，或者它从较旧的快照恢复，或者故障转移丢失了它已确认的写入，那么已经分发过的一次执行可能在 Redis 中再次开始，而加入它的请求会得到那个响应。请不要让 Redis 服务器的时钟往回跳（让 NTP 以渐进方式调整，即 slew），也不要把合并所用的 Redis 从旧的快照恢复。Redis 发生故障期间，每个工作进程只合并它自己的请求，两个工作进程可能各自为同一组请求执行端点。

### 合并的限制

- **等待中的请求会保留它们的依赖项**。FastAPI 在装饰器运行之前就解析端点的依赖项，因此每个等待中的请求都会持有它的 `yield` 依赖项打开的东西（例如数据库连接），直到请求结束；如果它在截止时间过后自己执行端点，也仍然持有。许多等待中的请求可能耗尽连接池。如果端点除了它自己的依赖项持有的连接之外，还要从这个连接池中再取一个连接，它可能要等待那些等待中的请求所持有的连接，而那些请求又在等待它：在连接池超时或 `wait_timeout` 到来之前，一切都会卡住。请限制同时到达工作进程的请求数量、设置 `wait_timeout`，或者在端点中而不是在依赖项中获取连接。
- **修改响应的依赖项**。依赖项在 FastAPI 的临时 `Response` 上设置了状态码、响应头或 cookie 的请求不会被合并。
- **流式响应和文件响应**绝不会被共用。
- **`Range` 请求和条件请求**绝不会被合并。
- **请求体**。64 KiB 只决定请求能否被合并，并不限制内存。没有 `Content-Length` 的请求（例如通过 HTTP/2 发送的请求）的请求体，会在其大小确定之前就被 `request.body()` 整个读入内存。请在请求进入的地方，也就是你信任的代理上，限制请求体的大小。
- **多个工作进程**。没有 Redis 的 `storage_backend` 时，每个工作进程只合并它自己的请求：有 N 个工作进程时，对于一波相同的请求，端点可能执行 N 次。

### 跨工作进程与 pod

```python
import redis.asyncio as aioredis
from idemptx import coalesce
from idemptx.backend import AsyncRedisBackend

redis_backend = AsyncRedisBackend(aioredis.Redis(host='localhost', port=6379, socket_timeout=1))


@app.get('/reports/{report_id}')
@coalesce(storage_backend=redis_backend, namespace='reports/eu-west/prod/v3', ignore_headers=('traceparent',))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

以 `RedisBackend` 或 `AsyncRedisBackend` 作为 `storage_backend` 时，在使用同一个 Redis 数据库、后端的同一个 `prefix`、同一个 `namespace` 和同一个路由的工作进程与 pod 之间，请求也会被合并。执行端点的请求会先在 Redis 中关闭这次执行，使其他请求不再加入，接着分发它的响应，再把响应发布到 Redis；而在这次执行关闭之前有请求加入的每个进程，会先按照自己的设置检查这个响应，就像检查自己的响应一样，再分发给这些请求。无法共用的响应或异常，会以一个信号的形式到达其他进程，让它们自己执行端点。使用 `storage_backend` 时必须提供 `namespace`，并且只有使用 `storage_backend` 时才能提供。`InMemoryBackend` 只在每个事件循环内合并，与没有 `storage_backend` 时相同。

**Lua 脚本**。在 Redis 中的每个步骤都是一个 Lua 脚本，Redis 执行它时，中间不会穿插其他命令：跨进程合并没有其他访问 Redis 的方式。回复说不认识 `EVALSHA` 或 `SCRIPT` 的服务器（这些命令被重命名或禁用的服务器）不执行任何脚本：此时会为这个后端对象记录一次警告，从那时起，只要这个后端对象还在使用，它就只在每个工作进程内合并请求，与没有 Redis 时相同；新的后端对象，例如新启动的进程所创建的那一个，会再试一次。被 ACL 拒绝的权限（`NOPERM`）或任何其他错误，都和其他故障一样处理（见下文），绝不会被当作不执行脚本的服务器。`@idempotent` 的锁会自行判断同一个后端是否执行脚本，两者的判断互不影响。

**`namespace` 里放什么**。idemptx 通过路由声明时的路径（`/{x:int}` 和 `/{x:str}` 是两个路由）、端点的模块与限定名（qualified name），以及路由的响应模型（泛型模型，例如使用 Pydantic 2 时的 `Page[Item]`，按它的模型以及每个类型参数的模块与名称来区分）和设置来区分路由。它看不到其余让两个响应不同的因素：逻辑上的应用、它的数据源、部署所在的区域和环境、响应格式的版本。请把这些放进 `namespace`（UTF-8 编码最多 1,024 字节；它会先经过哈希才放进 Redis 的键），并在滚动部署的新旧进程不能共用响应时修改它。由同一个工厂创建、路由相同的两个应用，如果读取不同的数据，就各自需要一个命名空间（namespace）：

```python
def create_app(region: str) -> FastAPI:
    app = FastAPI()

    @app.get('/products')
    @coalesce(storage_backend=redis_backend, namespace=f'catalog/{region}/prod/v3')
    async def products(request: Request) -> list[Product]:
        return await list_products(region)

    return app
```

idemptx 只用它确知在每个进程中都相同的部分来编码响应模型：类按它的模块与限定名，前提是该模块以这个名称持有的正是同一个类（见下文）；`None`、`Any`、`Union` 和 `Literal`；`list[Item]` 或 `Item | None` 这类泛型别名（generic alias），以及 Pydantic 2 的泛型模型，按它们的组成部分；还有元数据（metadata）都能编码的 `Annotated`：`None`、布尔值、整数和字符串，以及由它们组成的列表、元组、集合和字典；值属于上述类型的 `annotated_types` 约束 `Gt`、`Ge`、`Lt`、`Le`、`Interval`、`MultipleOf`、`MinLen`、`MaxLen` 和 `Len`；以及参数都是这类值、且约束只在 `gt`、`ge`、`lt`、`le`、`multiple_of`、`min_length` 和 `max_length` 之中的 pydantic `Field`（在 Pydantic 2 中，其他约束，例如 `pattern` 或 `strict`，不会被编码，浮点数、函数或 `AliasPath` 也不会）。如果 idemptx 无法以这种方式编码某个路由的响应模型或设置，这个路由只会在每个事件循环内合并，并记录一次警告：例如响应模型是在函数中定义的类、类型别名（`TypeAliasType`，或 `type Items = ...`）、类型变量、按名称引用的类型（forward reference）或 Pydantic 1 的泛型模型，或者在 `Annotated` 中带有其他元数据（例如序列化器或验证器）的路由。

类是按它的模块持有什么来找到的，而不是按它是怎样创建的。定义在模块顶层的类能被找到；由 pydantic 的 `create_model` 创建、并且模块以创建时给出的名称持有它的类也能被找到：`Page = create_model('Page', ...)`，或 `Page = make()`，其中函数 `make` 返回 `create_model('Page', ...)`（在 Pydantic 1 中，请传入 `__module__=__name__`，否则它的类会把 `pydantic.main` 当作自己的模块）。以另一个名称持有的类，例如 `Rows = create_model('Page', ...)` 或 `Rows = make()`，则无法找到；由 `class` 语句在函数体中定义的类（它的限定名包含 `<locals>`）也无法找到，即使函数已经返回它、并且模块以它的名称持有它：它的路由只会在每个事件循环内合并。idemptx 会在每个请求时、以及在 Redis 中每次认领之前再检查一次：从模块改为以这个名称持有另一个类、或不再持有任何类的那一刻起，这个路由的请求只会在每个事件循环内合并，并且绝不会加入正在等待另一个进程的执行的请求组。它无法检查的是，同一个名称在每个进程中是否代表同一个类：参与一次执行的每个进程，从认领到分发最后一个响应为止，都必须以这个名称持有同一个类。如果要在其他进程仍运行旧类时更换某个名称背后的类（例如在滚动部署中），请同时更改 `namespace`（见上文）。

|  | `@idempotent` | 使用 Redis 的 `@coalesce` |
|---|---|---|
| 用途 | 每个键执行一次，并对其重试重放 | 并发的相同请求共用一次执行 |
| Redis 发生故障时 | 请求得到 `500` | 在每个工作进程内合并，不报错 |
| Redis 很慢时 | 请求会等待它 | 每个操作最多等待 100 ms，之后按故障处理 |
| Redis 存放的内容 | 响应（`key_ttl`）和一把锁 | 一个认领（3 秒，会续期）、一个计数器、响应（2 秒） |
| 保证 | Redis 正常工作时，同一个键不会执行第二次 | 尽力而为（请参阅“新鲜度与适用范围”） |

**Redis 发生故障或很慢时**。合并采用 fail-open：Redis 的错误，或耗时超过 100 ms 的操作，绝不会让请求失败，请求会改为在它的工作进程内合并。每个操作各有自己的 100 ms，涵盖它所有的往返：认领、轮询、在分发响应之前关闭执行的步骤，以及分发之后在后台进行的响应发布或执行的释放。这里有三件事要分开来看。100 ms 是请求等待这个操作的时间，超过之后请求就放弃它。请求放弃它之后，或者这个操作所属的工作停止之后，idemptx 不会再为它发送新的命令，例如在 `NOSCRIPT` 回复之后的 `SCRIPT LOAD` 和第二次 `EVALSHA`。idemptx 一旦得知请求已被取消，从那一刻起就不会再为它开始任何 Redis 命令，只会释放它所认领的执行，或发布它已发送关闭步骤的执行的响应；对于同一组中没有其他请求能接手的执行，它也会停止为其认领续期：它仍会在这 100 ms 之内等待它已发送的命令的回复，并应用这个回复，让它的认领所开始的执行交给同一组中的另一个请求，或被释放。如果取消在 idemptx 自己等待期间到达（等待 Redis、等待普通 `def` 端点的工作线程，或等待关闭或交出执行），idemptx 会在请求继续之前得知这个取消：从那时起，无论取消是否已传达给请求，都不会再开始任何认领、轮询或关闭步骤，也不会开始在 `NOSCRIPT` 回复之后的 `SCRIPT LOAD` 和第二次 `EVALSHA`。执行的认领则另外在它自己的 task 中续期，这个 task 要等 idemptx 得知取消时才会停止，而不是在请求被取消的那一刻就停止：它在这段期间开始的续期，或续期所需的 `SCRIPT LOAD`，仍可能到达 Redis 并为认领续期；之后请求会按原来的方式释放或关闭这次执行，而有请求在等待这次执行的进程会重新认领它，或获得它的响应。`async def` 端点在请求自己的 task 中运行：取消会进入端点的代码，idemptx 要等取消从端点抛出之后才会得知；在那之前，端点仍在执行（例如 `finally` 块中的清理工作），它的认领也照常续期。有两种情况保持现状：端点取消自己的 task 之后正常返回，此时它的执行仍可能被关闭并发布；以及端点捕获取消、改为抛出其他异常（例如 `HTTPException`），此时 idemptx 只看得到这个异常，并把它当作端点的任何异常处理（如果 anyio 取消作用域的取消仍待处理，会在关闭执行之前被取走）。被取消的请求正在执行的普通 `def` 端点会继续执行到结束，它的响应仍会交给它所在工作进程中同一组的请求，但不会交给其他进程：它的执行既不会被关闭，也不会被发布，它的认领不再续期，并在端点返回之后被释放（如果到那时还没有过期）。有请求在等待它的进程，会在它过期或被释放时（以先发生者为准）重新认领它：因此，在被取消的请求仍在执行端点时，另一个工作进程就可能同时执行这个端点。已经交给 redis-py 的命令则属于客户端：它通过客户端连接池中的一条连接发送，可能按照客户端的 `retry` 设置再发送一次，也可能在请求放弃它之后才到达 Redis，而脚本已经考虑到这种情况（迟到的认领会开始一次新的执行，绝不会重新打开已关闭的执行；执行已结束的所有者所做的写入不会改变任何内容）。失败或耗时过长的认领或轮询会打开熔断器（circuit breaker），熔断器会在 5 秒内不让新的认领和轮询发送到 Redis（打开时记录一条警告，再次关闭时记录一条 info 消息），之后再放行一个操作来探测 Redis。一次执行为了续期、关闭、发布或释放它的认领而发送的操作，绝不会打开熔断器，并且在熔断器打开期间仍会发送到 Redis，让等待这次执行的进程不再等待。执行端点期间终止的进程会停止为它的认领续期（认领每秒续期一次）：最后一次到达 Redis 的续期（可能是进程终止时仍在途中的那一次）的 3 秒后，认领会过期，然后由某个有请求在等待的进程认领这次执行，并执行端点。一组请求最多尝试在 Redis 中认领执行 3 次；之后，它会在自己的工作进程内执行端点。

**客户端**。请为同步 `RedisBackend` 的客户端设置 `socket_timeout`：对一个不再回复的 Redis 的调用，会一直占用每个事件循环 40 个工作线程中的一个，直到超时为止；把装饰器应用到没有设置它的客户端时，会记录一条警告。后端可以是 `@idempotent` 使用的那一个，这时合并会共用它的连接池；两者的键互相分开（`prefix` 之后接 `coalesce:`）。使用 `BlockingConnectionPool` 时，合并的轮询和 `@idempotent` 的锁续期会等待同一批连接：请让合并使用建立在它自己的客户端上的后端。

**什么时候划算**。没有其他请求加入的请求，需要两次 Redis 往返（一次认领，以及关闭执行的步骤，请求要等它完成才得到响应），端点执行期间每秒再多一次；有其他进程加入的执行还要多一次，也就是发布它的响应：它自己进程中的请求不等待这一次，但其他进程的请求会等待，它们在发布之后的第一次轮询得到响应；Redis 每需要重新加载一个脚本（在重启或 `SCRIPT FLUSH` 之后），还要再多两次。等待另一个进程中的执行的请求，在前半秒每 10 ms 轮询一次，之后到 5 秒为止每 50 ms 一次，再之后每 100 ms 一次。执行时间在 50 到 100 ms 以上的端点是开始测量的起点，而不是门槛：请比较使用和不使用时的延迟，以及 `DEBUG` 日志中得到共用响应的请求所占的比例。

**一个慢的 pod 会拖慢其他 pod**。加入另一个 pod 中的执行的请求，会等待那个 pod。请为端点所调用的东西设置它自己的截止时间，因为永不返回的端点会让它的认领一直有效、让其他进程一直等待；也请设置 `wait_timeout`。

**Redis**。合并需要 Redis 7 或 8，并且是能执行 Lua 脚本的 Redis：认领脚本在写入之前会读取 `TIME`，而 Redis 从 7 开始以脚本的效果来复制它。“Redis 兼容性”列出了它需要的权限。对于每一组请求，Redis 会存放几个短期的键：这次执行的认领（最多 3 秒，执行期间会续期）、执行的计数器（最后一次写入后保留 5 秒），以及在有其他进程加入的执行关闭之后，一个之后会被响应取代的标记（最多 3 秒），然后是响应，大小比它的响应体和响应头多约三分之一，保留 2 秒。请按照你的路由中可能同时进行的最大响应来规划内存，并像 `@idempotent` 一样在发生淘汰时告警。

如果在边缘（edge）合并更适合你，代理和 CDN 也提供这种功能，例如 nginx 的 `proxy_cache_lock`。

---

## 🔀 异步 Redis 后端

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis 兼容性

| 支持范围 | CI 中测试的版本 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、最新的 5.x、6.x 和 7.x，以及版本范围允许的最新版本 |
| Redis 服务器 7.x、8.x | `redis:7-alpine` 和 `redis:8-alpine`，单机模式 |
| 后端 | `RedisBackend`（同步）和 `AsyncRedisBackend`（`redis.asyncio`） |
| 客户端配置 | RESP2 和 RESP3（`protocol=2` / `3`），`decode_responses` 开启或关闭 |

idemptx 会原样使用你传入的客户端：绝不会修改它的协议、重试、超时或连接池。下面说明这些配置对 idemptx 意味着什么。

- **为什么是 4.5.5**：idemptx 在正常运行中就会取消进行中的 Redis 命令，例如请求结束时仍在等待回复的锁续期。在更早的 redis-py 版本中，取消异步命令可能导致同一连接上后续的命令读到它的回复，使某个请求拿到另一个请求的缓存响应（4.2.0 到 4.4.3 以及 4.5.0 到 4.5.3，[CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) 和 [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)），或者导致连接无法再使用（4.4.4 和 4.5.4，出现在下文所述、锁的 `WATCH`/`MULTI` 回退方案中）。
- **Lua 脚本**：锁操作以 Lua 脚本执行（`EVALSHA`，以及在服务器返回 `NOSCRIPT` 时使用 `SCRIPT LOAD`，例如在 `SCRIPT FLUSH` 或重启之后）。只有完全不认识这些命令的服务器才会使用回退方案，并且只限于锁：记录一次警告，并改为执行等效的 `WATCH`/`MULTI`/`EXEC` 事务。拒绝这些命令的 ACL（`NOPERM`）不会被绕过：该操作会抛出异常。下文的“ACL 权限”列出了 Redis 用户需要的权限。`@coalesce` 没有回退方案：请参阅下文它的条目。

  回退方案会在发送某个事务的 `WATCH` 的那个连接上发送该事务的读取和命令，否则就完全不发送。如果那个连接在此期间必须重新连接（例如应用对客户端的连接池调用了 `disconnect()`），idemptx 会拒绝，因此它拒绝的任何内容都不会在新连接上发送，并从 `WATCH` 开始重新执行该操作。如果连接在事务期间失败（连接错误或超时，redis-py 在监视期间会为此抛出 `WatchError`），idemptx 也会重新开始。这些连接问题合并计算，最多重新开始三次：第四次会让该操作抛出 `redis.ConnectionError`，这属于存储失败（参见“存储失败”）。被监视的键发生了变化，或应用的响应回调（response callback）抛出的 `WatchError`，都不计入：它们会让操作重新开始，发生多少次就重来多少次，和以前一样。这个 `redis.ConnectionError` 并不表示没有写入任何内容：之前发送的每一个 `MULTI` ... `EXEC`，都可能已经在它自己的 `WATCH` 之下、在那个 `WATCH` 的连接上执行，只是回复丢失了（每次回复都丢失时最多四个，每个 `WATCH` 一个），因此结果是未知的。

  在事务进行期间，idemptx 会在其连接对象上设置 `connect`、`connect_check_health` 和 `retry`：连接会拒绝重新连接，客户端的重试策略也不参与，因此 redis-py 不会自行再次发送事务的任何命令（从 redis-py 5.0.2 起，对 `WatchError` 或任何异常进行重试的客户端，会在 `EXEC` 发现被监视的键已变化之后，在没有 `WATCH` 的情况下再次发送 `MULTI` ... `EXEC`）。这也会改变事务期间 redis-py 把哪些错误转换成 `WatchError`：监视期间的连接错误或超时都会被转换，无论客户端的策略列出了哪些错误，因此例如即使客户端只对 `TimeoutError` 重试，此时丢失回复也算一次连接问题，会让操作重新开始。其他错误如何传出取决于 redis-py：在 `MULTI` ... `EXEC` 执行之后，应用的响应回调抛出的 `ValueError` 只会传出一次，而事务也只生效一次。其余部分交由 redis-py 处理：设置新连接的命令、应用的连接回调（connect callback）发送的命令、结束事务的 `UNWATCH`，以及连接回到连接池之后客户端的重试策略。你自己的 `connection_class` 必须像 redis-py 的连接一样，只通过 `connect` 和 `connect_check_health` 连接，并允许在其对象上设置这些方法和 `retry`。如果无法设置，该操作会在发送事务的任何内容之前抛出 `TypeError`；此时请求可能已经持有它的锁（通过不需要事务的 `SET NX` 获取），并在确认或释放锁时失败，这时锁会一直保留到其 `lock_ttl` 到期，和任何存储失败一样。

  不支持在事务进行期间更改客户端的重试策略：请在没有锁操作进行时，才对客户端调用 `set_retry()`。`set_retry()` 也会把策略设置到正在使用的连接上，因此在事务期间调用时，新策略会应用到事务剩下的步骤，并在事务结束后保留下来。每一次拒绝仍然会被计入，即使新策略把它转换成 `WatchError` 也一样，而这时被监视的键发生变化也可能被计入：新策略在把控制权交回之前，可能已经遇到好几次拒绝，每一次都会计入，因此操作可能更早放弃。不过，在策略变更的那个事务中，连接失败（连接错误或超时）可能不会被计入，因此操作可能重新开始超过三次：“最多重新开始三次”的上限，只在客户端设置保持不变期间成立。对任何异常都无限重试的新策略，可能让操作卡在客户端自己的重试中，idemptx 无法介入，这个设置对任何命令都是如此。
- **ACL 权限**：idemptx 只使用以其 `prefix`（默认为 `idempotency:`）开头的键。它会执行 `GET`、`SET`、`DEL`、`PEXPIRE` 和 `EXISTS`，其中一部分在它的 Lua 脚本内执行（Redis 也会按用户的权限检查脚本所执行的命令），并通过 `EVALSHA` 和 `SCRIPT LOAD` 执行这些脚本。供 idemptx 使用的 Redis 用户需要以下权限，不需要其他权限（请换成你自己的密码，并在键模式中使用你的 `prefix`）：

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  在不支持 Lua 脚本的服务器上，锁的回退方案会执行 `WATCH`、`MULTI`、`EXEC` 和 `UNWATCH`，而不是脚本，因此需要用 `+watch +multi +exec +unwatch` 代替 `+evalsha +script|load`。这些是 idemptx 自身的命令。redis-py 建立连接不需要其他权限（`AUTH` 和 `HELLO` 不需要任何权限）。redis-py 5 及更高版本还会发送 `CLIENT SETINFO`，被拒绝时会忽略；此时 Redis 会把这次拒绝记录在 `ACL LOG` 中，加上 `+client|setinfo` 即可避免。使用 0 以外的数据库、`client_name` 或 `health_check_interval` 创建的客户端，还分别需要 `+select`、`+client|setname` 或 `+ping`。你的应用通过同一个客户端执行的其他任何操作，都需要各自的权限。

  缺少权限不一定表现为错误响应。没有 `EVALSHA`（或者在服务器没有加载任何脚本时，例如重启之后，没有 `SCRIPT LOAD`）时，请求会获取锁，但既不能续期也不能释放它：请求会在端点执行之前以 `500` 失败，用同一个键重试会得到 `409`，直到 `lock_ttl` 到期，之后又会得到 `500`。没有 `DEL` 时，响应会照常存储和重放，但每次存储都会把一条错误记录到日志（`Could not confirm storing the response ...`），而它的锁会一直保留到 `lock_ttl` 到期。
- **不支持 `HELLO` 的服务器和代理**：redis-py 8 默认使用 RESP3，每个连接一开始都会发送 `HELLO`。Redis 6 之前的版本，以及部分代理和兼容 Redis 的服务不支持它：此时 redis-py 8.2 会发出警告并回退到 RESP2，但 8.0 和 8.1 会以 `unknown command 'HELLO'` 失败，而 8.1 正是 pip 在 Python 3.10 上安装的版本（8.2 需要 Python 3.11）。对于这类服务器，请使用 `protocol=2` 创建客户端：`redis.Redis(host='localhost', port=6379, protocol=2)`（redis-py 5 及以上）。
- **redis-py 8 的连接数上限**：redis-py 8 的客户端最多打开 100 个连接（`max_connections`；更早的版本没有上限），需要再多一个连接的命令会立即以 `MaxConnectionsError` 失败，对 idemptx 来说这属于存储失败（参见“存储失败”）。`AsyncRedisBackend` 不限制同时使用该客户端的请求数量（`RedisBackend` 在每个事件循环中最多用 40 个工作线程执行其调用）。如果一个客户端上可能同时有超过 100 个命令在执行（包括你的应用自己的命令），请调高 `max_connections`，或者使用 `BlockingConnectionPool`，让多出来的命令等待连接，并设置 `timeout`，以免它们无限期等待：

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

- **重试和超时**取决于 redis-py 的版本以及客户端的创建方式（同步和异步都一样；超时指的是 `socket_connect_timeout` 和 `socket_timeout`）：

  | redis-py | 重试次数，`Redis(...)` | 重试次数，`Redis.from_url(...)` | 连接和读取超时 |
  |---|---|---|---|
  | 4.5.5–5.x | 无（`retry_on_timeout=True` 时为 1 次） | 无 | 无（无限期等待） |
  | 6.x、7.x | 3 | 无 | 无（无限期等待） |
  | 8.x | 10 | 无 | 5 秒 |

  请求每 `lock_ttl / 3` 秒续期一次锁（默认 `lock_ttl=30` 时为 10 秒）。请选择合适的 `socket_timeout`，使一条命令连同所有重试都能远在这段时间内结束：否则卡住的连接可能拖住续期，直到锁过期，之后用同一个键重试就会第二次执行端点。重试还会让对无法连接的 Redis 的调用拖得更久才失败，而 `wait_timeout` 不会提前中止调用。与其依赖在不同版本之间会变化的默认值，不如自己在客户端上设置 `retry` 和 `socket_timeout`。

  Redis 重启或故障转移时，重试同样重要：此时客户端连接池中的连接都会被关闭，如果没有重试，每个连接上的第一条命令都可能以 `ConnectionError` 失败。对 idemptx 来说，这属于存储失败（参见“存储失败”）：请求会在端点执行之前得到 `500`，因此不会有任何操作执行两次，但在连接被替换之前，每个进程都会以 `500` 响应若干请求。在测试中，redis-py 4.5.5、4.6 和 5.3 的异步客户端（5.3 只在用 `Redis(...)` 创建时），以及 redis-py 8.1 的 `redis.asyncio.Redis.from_url(...)` 都出现了这种情况；同步客户端会自行重新连接。针对 `ConnectionError` 和 `TimeoutError` 进行重试，在测试过的每个 redis-py 版本上都避免了这个问题，例如重试两次，间隔 20 到 100 毫秒：

  ```python
  import redis
  import redis.asyncio as aioredis
  from redis.asyncio.retry import Retry as AsyncRetry
  from redis.backoff import ExponentialBackoff
  from redis.retry import Retry

  RETRY_ON: list[type[Exception]] = [redis.ConnectionError, redis.TimeoutError]

  client = redis.Redis(
      host='localhost',
      port=6379,
      socket_connect_timeout=1,
      socket_timeout=1,
      retry=Retry(ExponentialBackoff(cap=0.1, base=0.02), 2),
      retry_on_error=RETRY_ON,
  )
  async_client = aioredis.Redis(
      host='localhost',
      port=6379,
      socket_connect_timeout=1,
      socket_timeout=1,
      retry=AsyncRetry(ExponentialBackoff(cap=0.1, base=0.02), 2),
      retry_on_error=RETRY_ON,
  )
  ```

  异步客户端需要 `redis.asyncio.retry` 中的 `Retry`，同步客户端需要 `redis.retry` 中的 `Retry`，而 `Redis.from_url(...)` 接受相同的参数。请保留 `retry_on_error`：在 redis-py 4.x 上，只设置 `retry` 无法避免这个失败。也请设置 `socket_connect_timeout`：否则 redis-py 8 最多会等待 5 秒来建立连接。

  重试会让失败的命令耗时更长，而超时设置并不限制总时间：每个超时只作用于其中一个步骤。重试会重新连接，这最多需要 `socket_connect_timeout` 来连接，再加上 redis-py 为建立连接而发送的每条命令（例如 `HELLO`、`CLIENT SETINFO`、`CLIENT MAINT_NOTIFICATIONS` 或 `SELECT`，取决于 redis-py 版本和客户端设置）各最多 `socket_timeout`，之后命令本身还会再等待最多 `socket_timeout`。在使用上述设置、搭配一个从不回复该命令的服务器所做的测试中（同步和异步客户端的结果相同），如果服务器立即回复建立连接的命令，该命令在测试过的每个 redis-py 版本（4.5.5、4.6、5.3、6.4、7.4、8.1 和 8.2）上都在 3.1 秒后失败。如果服务器在 0.9 秒后才回复每条建立连接的命令，该命令在 redis-py 4.5.5 和 4.6 上于 3.1 秒后失败，在 5.3、6.4 和 7.4 上于 8.5 秒后失败，在 8.1 和 8.2 上于 14 秒后失败（使用 `db=1` 而非默认的 `db=0` 时为 16.7 秒）：这超过了默认 `lock_ttl=30` 时两次锁续期之间的 10 秒。redis-py 8.1 和 8.2 默认还会发送 `CLIENT MAINT_NOTIFICATIONS ON` 并等待其回复，尽管 Redis 7.4 和 8.12 对它回复的是错误；在客户端关闭维护通知（maintenance notifications），或服务器立即发送该错误时，该命令于 11.3 秒后失败（`db=1` 时为 14 秒）。请用你自己的客户端、网络和 Redis 测量失败的命令要花多长时间，并选择超时、重试次数和 `lock_ttl`，使它远在 `lock_ttl / 3` 之内结束，如上文所述。
- **内存上限与淘汰**：idemptx 存储的每个键都有 TTL（缓存的响应是 `key_ttl`，锁是 `lock_ttl`），因此一旦 Redis 达到 `maxmemory`，除 `noeviction` 以外的任何 `maxmemory-policy` 都可能淘汰它们，`volatile-*` 策略也不例外。响应被淘汰后，重试会再次执行端点。锁被淘汰后，重试会在第一个请求仍在执行端点时执行端点；如果第一个请求的端点在下一次续期时仍在执行，第一个请求会记录 `Lost idempotency lock ...`。在把 Redis 7.4 和 8.12 填充到超过 `maxmemory` 的测试中，每一种会淘汰键的策略都淘汰了已存储的响应，而且除 `allkeys-lfu` 和 `volatile-lfu` 之外，也都淘汰了端点正在执行的请求的锁，导致重试第二次执行了端点。

  使用 `noeviction` 时，Redis 会保留每个键，转而拒绝可能使用更多内存的命令。它会回复 `OOM command not allowed when used memory > 'maxmemory'`，redis-py 会将其作为 `OutOfMemoryError` 抛出，这是一种 `ResponseError`（redis-py 4.5.5 抛出的是普通的 `ResponseError`）：

  - 需要获取锁的请求会以 `500` 失败，不会执行端点。对仍持有锁的请求进行的重试也是如此：Redis 同样会拒绝它的 `SET NX`，因此它得到的是 `500` 而不是 `409`。
  - 已存储的响应仍会重放。
  - 端点已在执行的请求会保有它的锁（续期仍然有效），但存储它的响应会失败。这属于存储失败（参见上文“存储失败”）：客户端仍会收到响应，错误会被记录到日志（`Could not confirm storing the response ...`），并适用 `on_cache_error`，因此在锁过期且 Redis 重新有空间之后才到达的重试，会再次执行端点。

  因此，请在 idemptx 使用的 Redis 上使用 `maxmemory-policy noeviction`，最好是 idemptx 专用的 Redis：该策略作用于整个服务器，因此无法与依赖淘汰的缓存共用同一个服务器。设置 `maxmemory` 时，请在[如何选择 `key_ttl`](#如何选择-key_ttl) 的估算值之上留出充足的余量，并在 `used_memory`（见 `INFO memory`）达到它之前及早告警；`evicted_keys`（见 `INFO stats`）必须保持为 0。Redis 默认使用 `noeviction`，但配置为缓存用途的服务器可能不是，而 Amazon ElastiCache 的默认参数组使用 `volatile-lru`（[Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)）：请检查 `CONFIG GET maxmemory-policy`，或者你所用服务的设置。
- **使用 Redis `storage_backend` 的 `@coalesce`** 同样执行 Lua 脚本，并且只执行 Lua 脚本：没有事务，在不支持 Lua 脚本的服务器上也没有回退方案，此时它只在每个工作进程内合并（记录一次警告；请参阅“跨工作进程与 pod”）。它只使用后端 `prefix` 之下的键，执行 `EVALSHA`、`SCRIPT LOAD`（在服务器返回 `NOSCRIPT` 时），并在它的脚本中执行 `GET`、`SET`、`DEL`、`PEXPIRE`、`EXISTS`、`TYPE`、`STRLEN`、`PTTL` 和 `TIME`：供它使用的 Redis 用户，除了上述权限之外，还需要 `+type +strlen +pttl +time`。它不需要 `INCR`，也不需要 `WATCH`、`MULTI` 或 `EXEC`。被拒绝的命令会让操作失败，而合并会像处理任何 Redis 故障一样处理它，绝不会当作不执行脚本的服务器：例如缺少 `SCRIPT LOAD` 时，合并可以正常工作，直到服务器丢失它的脚本（重启、`SCRIPT FLUSH`），之后每个需要重新加载脚本的操作都会失败。
- **未经测试、不受支持**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis 解析器以及客户端缓存，对 `@coalesce` 和对 `@idempotent` 都是如此。特别是在 Redis Cluster 上，锁的 `WATCH`/`MULTI` 回退方案无法工作，而且锁脚本要求一个请求的缓存条目和锁位于同一个哈希槽（slot）：为此，键会把幂等键放在 `{...}` 哈希标签（hash tag）中，而包含 `{` 或 `}` 的 `prefix` 会破坏这一点。`prefix` 中请不要使用花括号。

---

## 🔖 内存后端（仅用于测试）

```python
from idemptx.backend import InMemoryBackend

backend = InMemoryBackend()

@app.post('/example')
@idempotent(storage_backend=backend)
async def create_something(request: Request):
    return {'ok': True}
```

> 注意：不适用于多进程或生产环境。

---

## 🔐 响应头

| 响应头 | 说明 |
|---|---|
| `Idempotency-Key` | 原样返回给客户端 |
| `X-Idempotency-Signature` | 用于检测冲突的请求哈希（`validate_signature=False` 时不添加） |
| `X-Idempotency-Status` | `"hit"`（从缓存重放）或 `"new"` |

重放的响应带有它存储时的响应头，因此如果它是在关闭 `validate_signature` 之前存储的，就可能带有 `X-Idempotency-Signature`。

---

## ❗️限制

- **Request 参数**：端点需要一个类型注解为 `Request` 的参数，名称无所谓。`async def` 和普通 `def` 端点都受支持（普通函数与在 FastAPI 中一样，在线程池中运行）。
- **返回值**：你返回的 `Response` 会原样缓存。其他任何值（dict、list、Pydantic 模型）都会由装饰器按 FastAPI 的方式序列化，使用路由的 `response_model`（及其 `response_model_include` / `exclude` / `by_alias` / `exclude_*` 选项）、`response_class` 和 `status_code`。由端点（`response: Response`）或其依赖项在 FastAPI 的临时 `Response` 上设置的状态码、响应头和 cookie，会完全按照 FastAPI 的方式应用，而且在那里设置的 5xx 不会被缓存。为了在端点没有声明那个响应时也能拿到它，装饰器会在 FastAPI 检查的函数签名中加入一个隐藏的仅限关键字参数（`_idemptx_response`，如果端点已经有同名参数，则加上数字后缀）；它不会出现在 OpenAPI schema 中。与 FastAPI 一样，当端点自己返回 `Response` 时，对那个临时响应所做的修改会被忽略。被装饰的函数始终是协程函数（coroutine function），端点是普通 `def` 时也一样，因此直接调用它会返回一个协程。await 这个协程会得到 `Response`；如果在被装饰的函数自身的路由之外调用它，端点返回的值如果不是 `Response`，会被渲染为普通 JSON。例外是 `required=False` 且请求没有 `Idempotency-Key` 的情况：此时端点会在不加锁、也不缓存的情况下执行（参见 `required`），而 await 得到的是端点自己的返回值，原样不变，例如一个 `dict`。
- **重放的内容**：完全相同的响应体字节、状态码和响应头，并保持原来的顺序（包括重复的响应头，例如多个 `Set-Cookie`）。只有 `Content-Length` 不会存储：它会根据响应体重新计算，并排在存储的响应头之后。`StreamingResponse` 和 `FileResponse` 绝不会被缓存：它们会被直接透传，每个端点记录一次警告，因此重试会再次执行端点。抛出的异常（例如 `HTTPException`）也不会被缓存。
- **状态码**：默认不缓存 5xx 响应，因此重试会再次执行。请用 `cache_status_codes` 选择要缓存哪些响应，例如 `cache_status_codes=range(200, 300)`，或者用 `range(100, 600)` 缓存全部。在响应没有被缓存、或端点抛出异常之后，重试会再次执行端点，因此会重复第一次尝试在失败前已经做过的事，例如一笔确认信息丢失的扣款：如果执行这类变更的服务支持幂等键，请把 `Idempotency-Key` 传给它，或者在记录这项变更的地方去重。使用 `key_scope` 时，只有当该服务按与范围相同的身份把键分开时，才把键原样传给它（参见“启用、更改或停用 `key_scope`”）。
- **请求签名**：HTTP 方法、路径、查询参数（按名称排序）、原始请求体，以及 `signature_headers` 中列出的请求头（默认：`('authorization', 'cookie')`）。其他请求头（`User-Agent`、追踪 ID 等）在重试之间可能会变化。设置 `validate_signature=False` 时不计算签名，新的响应也不会带有 `X-Idempotency-Signature`。
- **用户之间的隔离**：没有 `key_scope` 时，缓存键只由 HTTP 方法、路径和 `Idempotency-Key` 组成，并不包含用户。这时，两个用户发送相同的键时，防止一个用户拿到另一个用户的缓存响应（包括响应体和 `Set-Cookie`，均原样重放）的机制是签名检查，而它只有在凭据位于 `signature_headers` 中时才有效。使用 `key_scope` 时，范围不同的请求绝不会共用缓存的响应，下面的内容只适用于范围相同的请求（参见[用 `key_scope` 按用户或租户隔离键](#用-key_scope-按用户或租户隔离键)）：
  - `Cookie` 包含在默认值中，使基于 cookie 的会话和 `Authorization` 一样得到隔离：其他用户复用该键时会得到 `ConflictRequestException`（配合 `install_exception_handlers` 时为 422），而不是第一个用户的响应。
  - 代价是：`Cookie` 请求头发生变化的重试（例如第一个响应设置了新的 cookie，或者某个跟踪 cookie 变了）也会得到 `ConflictRequestException`（422）。你可以缩减这个列表，例如 `signature_headers=('authorization',)`，但这样你就必须确保 `Idempotency-Key` 绝不会在用户之间共用（例如由客户端生成随机的键，并且不复用），或者确保不同的用户通过 `key_scope` 总是具有不同的范围。
  - `Authorization` 也有同样的代价：如果客户端在同一个请求的两次尝试之间更新了访问令牌（access token），例如 OAuth 和 JWT 客户端在令牌过期时就会这样做，重试就会带着另一个 `Authorization` 请求头发送，这个重试同样会得到 `ConflictRequestException`（422），即使它来自同一个用户。要避免这种情况，请在令牌仍然有效时，用同一个令牌发送同一个请求的每一次尝试，例如在第一次尝试之前就更新即将过期的令牌，而不是在两次尝试之间更新。把 `authorization` 从 `signature_headers` 中去掉也能避免，但这样就和 `Cookie` 的情况一样，你必须确保 `Idempotency-Key` 绝不会在用户之间共用。把 `key_scope` 设为已认证的用户时，不同的用户绝不会共用键；如果已存储的响应可以交给同一个用户的每一个令牌和会话，你可以去掉 `authorization`：重试收到的响应与存储时完全相同，包括 `Set-Cookie`，无论它自己的令牌或会话有哪些权限（参见“配合 `key_scope` 使用 `signature_headers`”）。
  - 如果客户端通过其他请求头进行身份验证（API 密钥、租户请求头等），请把它加入 `signature_headers`。没有 `key_scope` 时，空列表或 `validate_signature=False` 完全不提供任何隔离。
  - 客户端应当为每个操作生成一个随机、不可预测的键，例如 UUID v4。可以预测的键（例如订单号）也可能被另一个客户端以相同的 HTTP 方法和路径使用。使用默认的 `wait_timeout=0` 时，在两个使用相同键的请求中，第二个请求在第一个请求执行期间会得到 `409`。第一个请求的响应存储之后，在它过期（`key_ttl`）之前，如果两者的签名不同且启用了签名验证（`validate_signature`，默认启用），第二个请求就会得到 `422`；否则会向它重放第一个请求已存储的响应。无论哪种情况，第二个请求都不会执行。因此，抢先使用这个键的另一个客户端会让原本要使用这个键的请求无法执行，而较晚使用这个键的客户端，如果签名相同，则可能收到该请求的响应，就和键在用户之间共用时一样。使用 `key_scope` 时，只有范围相同的客户端能这样做：范围不同的客户端使用这个键时，会执行它自己的请求。
  - 如果需要不依赖签名的隔离，请把 `key_scope` 设为你的应用认证过的身份，例如用户或租户：这样范围不同的请求绝不会共用锁或缓存的响应，即使 `signature_headers` 为空或 `validate_signature=False` 也是如此。
- **从 0.2.x 升级**：0.3.0 不会读取 0.2.x 存储的响应和锁，因此两者绝不能同时处理相同的请求。请按照[更新日志中的升级步骤](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)操作。

### 锁的已知限制

锁是一种租约：除非持有它的请求及时续期，否则它只存活 `lock_ttl`。idemptx 只在请求的租约有效时才启动端点，但租约无法让端点的副作用恰好只发生一次。如果某件事绝不能发生两次（从银行卡扣款、发货），请同时在存储该副作用的系统中强制保证，例如在同一个数据库事务中对幂等键设置唯一约束（使用 `key_scope` 时，则是对键加上范围中的身份，例如租户 ID，一起设置），或者使用由该系统检查的 fencing token。

- **锁丢失时，第二个请求就会执行**。如果锁在端点执行期间消失，用同一个键重试会在同一时间再次执行端点。以下情况会导致这种结果：Redis 丢失了锁（未开启持久化时重启、故障转移到尚未收到该锁的副本、在 `maxmemory` 下被淘汰）、Redis 无法连接的时间超过锁的剩余存活时间、有其他程序删除了锁，或者进程卡住（长时间暂停、事件循环被阻塞、Redis 连接卡住）太久而来不及续期租约。idemptx 会记录丢失的锁（`Lost idempotency lock ...`），而丢失锁的请求，在另一个请求持有锁或已存储响应时，不会存储自己的响应。要防止 Redis 淘汰锁，参见 [Redis 兼容性](#-redis-兼容性)中的“内存上限与淘汰”。
- **端点开始前的最后一次检查只在本地进行**。请求在启动端点之前，会向后端确认它的锁。普通 `def` 端点如果之后还要等待工作线程，在获得线程时会再检查一次，但只依据请求自己掌握的信息：它最后一次续期成功的时间，以及是否有某次续期发现锁已不存在。在此期间从 Redis 删除的锁，在那里不会被发现。
- **`wait_timeout=0`（默认）绝不会第二次获取同一个键**。如果租约在端点开始之前就丢失，请求会重放已存储的响应，或者返回 `409`。`wait_timeout` 只限定一个请求等待另一个请求的时间上限；它不会提前中止后端调用（参见 [Redis 兼容性](#-redis-兼容性)中的“重试和超时”）。
- **回复丢失时，结果无法确定**。抛出异常、或者报告没有做任何修改的缓存写入或释放，并不能证明什么都没有改变：回复丢失的那条命令，可能已经存储了响应，或者释放了锁。请求结束时释放或保留锁是尽力而为，请求最多等待 5 秒。
- **`key_ttl` 从最后一次成功写入开始计算**。如果 Redis 客户端重试一次回复丢失的缓存写入，而这次重试在第一次尝试所存储的响应过期之后才到达 Redis，它会再次存储响应，并保留完整的 `key_ttl`，除非届时另一个请求持有这个键或已存储响应。只要有一次重试因为客户端的重试和退避或者进程卡住，延迟超过了 `key_ttl` 的剩余时间，就会发生这种情况，因此任何 `key_ttl` 都可能出现，包括默认的 3600 秒：idemptx 不限制缓存写入的耗时。
- **自定义后端**必须遵守 `idemptx.backend.base`（[源代码](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)）中的锁契约：以原子方式比较所有者令牌，并且在同一个令牌已持有锁时，让 `acquire_lock` 返回 `True`，且不延长锁的有效期。否则，`acquire_lock` 命令因回复丢失而被重试的请求，会因为自己的锁而得到 `409`。

---

## 📄 许可证

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
