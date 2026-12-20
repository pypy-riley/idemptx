<!-- source: README.md sha256:c45a7d0b7d49583acb9ea4fe5dc7b3f3a062fed1e5a1dbd0d9127a66229d0af6 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | **简体中文** | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文档译自英文版 [README.md](README.md)，两者如有出入，以英文版为准。深入说明的文档（`docs/`）只有英文版。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> FastAPI 的幂等键（idempotency key）与请求合并（request coalescing）：`@idempotent` 把写操作（例如支付）已存储的响应，重放给带有相同 `Idempotency-Key` 的重试；`@coalesce` 则让并发的相同 `GET` 请求共用端点的一次执行。

两者都可以使用 Redis 作为后端，服务器须能执行 Lua 脚本：`@idempotent` 把它的锁和缓存的响应存放在 Redis 中，`@coalesce` 则通过 Redis 跨工作进程和 pod 合并请求。没有 Redis，或 Redis 失败时，`@coalesce` 会在每个工作进程内合并。

---

## ✨ 功能特性

- ✅ 开箱即用地支持 `Idempotency-Key` 请求头
- 🤝 可选的 `@coalesce`，让没有 `Idempotency-Key` 的并发相同 `GET` 请求共用端点的一次执行，可以在每个工作进程内，也可以通过能执行 Lua 脚本的 Redis 跨工作进程和 pod
- 🔒 基于 Redis 的锁，防止重复执行
- ⚡️ 同步和异步后端，自动识别
- 🧠 请求签名校验（HTTP 方法 + 路径 + 排序后的查询参数 + 请求体，默认还包括 `Authorization` 和 `Cookie` 请求头）
- 👥 可选的 `key_scope`，让不同用户或租户的键彼此分开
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

需要 Python 3.11 及以上版本和 FastAPI 0.130.0 及以上版本（因此也需要 Pydantic 2），并会安装 redis-py `>=4.5.5,<9` 和 AnyIO `>=4.10.0,<5`。支持哪些 Redis 服务器、哪些客户端配置需要注意，请参阅 [Redis 兼容性](#-redis-兼容性)。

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

客户端为每个操作在 `Idempotency-Key` 请求头中发送一个新的随机值，例如 UUID v4，并在每次重试该操作时，用同一个键发送同一个请求。键为什么不能是可预测的，请参阅 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文）中的“Isolation between users”。

上面的客户端是用 redis-py 的默认值创建的。在生产环境中，请自行设置它的连接超时、读取超时和重试次数的上限：请参阅 [Redis 兼容性](#-redis-兼容性)。

---

## 💡 示例

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) 是一个在 Docker Compose 中与 Redis 一起运行的支付 API，使用说明文档为支付推荐的设置。用 `docker compose up --build` 启动它，再运行它的演示程序 `python3 client.py`：演示程序会重试一笔支付、把这笔支付的幂等键用于另一笔不同的支付、在一笔支付仍在处理时重试，并发送一笔不带幂等键的支付，最后打印每个响应，以及每笔支付被扣款的次数。示例的 README 解释了每个响应和每项设置。

---

## 📚 文档

本 README 是概览。详细说明在 [`docs/`](https://github.com/pypy-riley/idemptx/blob/main/docs/README.md)（英文）的各页，这些页面只有英文版：

| 页面 | 内容 |
|---|---|
| [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英文） | `@idempotent` 的每个选项、如何选择 `key_ttl`、锁、存储失败、日志记录 |
| [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文） | 把不同用户或租户的键分开 |
| [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英文） | `@coalesce`：让并发的相同请求共用端点的一次执行 |
| [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英文） | 支持的版本、ACL 权限、客户端的超时与重试、内存与淘汰 |
| [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文） | 哪些内容会被缓存和重放、用户之间的隔离、锁不保证什么 |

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

这个示例按照 `idempotent()` 参数的顺序列出了所有选项。最后一个选项 `key_scope` 只能按名称传入；`user_scope` 代表一个函数，例如 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）中的那个。

`storage_backend` 为必填。其他选项及各自的默认值如下（上面的示例把其中几个设成了别的值）：

| 选项 | 默认值 | 控制什么 |
|---|---|---|
| `key_ttl` | `3600` | 缓存响应的存活时间，单位为秒。 |
| `required` | `True` | 请求是否必须带有 `Idempotency-Key`。设为 `False` 时，对于没有它的请求，`@idempotent` 不会获取锁，也不会缓存响应。 |
| `wait_timeout` | `0` | 当另一个请求持有同一个键的锁时，请求最多等待它多久，单位为秒。`0` 表示不等待。 |
| `validate_signature` | `True` | 是否把请求的哈希（方法、路径、查询参数、请求体和 `signature_headers`）与为该键存储的哈希进行比对。 |
| `signature_headers` | `('authorization', 'cookie')` | 哈希所包含的请求头。 |
| `cache_status_codes` | `range(100, 500)` | 哪些状态码的响应有资格被缓存。默认值不包含 5xx。 |
| `lock_ttl` | `30` | 请求在它的键上持有的锁的存活时间，单位为秒。请求会尝试为锁续期，因此端点可以运行得比 `lock_ttl` 更久。 |
| `on_cache_error` | `'hold_lock'` | 响应的存储未得到确认时，请求如何处理它的锁：`'hold_lock'` 会尝试把锁保留到 `lock_ttl` 过期，`'release_lock'` 会尝试立即释放它。 |
| `key_scope` | `None` | 返回请求范围的函数，范围例如已认证的用户或租户的 ID。为 `None` 时，请求没有范围。 |

每个选项的完整说明请参阅 [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英文）。

### 如何选择 `key_ttl`

`key_ttl` 是缓存响应的存活时间。响应不在缓存中之后，再用同一个 `Idempotency-Key` 发送的请求可能会再次执行端点，因此请选择比客户端可能再次发送请求的时间更长的 `key_ttl`。默认为 1 小时；对于绝不能执行两次的操作，例如支付和订单，建议使用 24 小时。[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英文）说明了理由，并估算某个 `key_ttl` 所需的 Redis 内存。

### 用 `key_scope` 按用户或租户隔离键

没有 `key_scope` 时，HTTP 方法、路径和 `Idempotency-Key` 都相同的请求，无论由谁发送，都共用一个锁和一份缓存的响应。`key_scope` 接受一个函数，它返回请求的范围（scope），也就是一个字符串，例如代表已认证用户的 `user-v1:<id>`：范围不同的请求绝不会共用锁或缓存的响应。

- **返回经过认证且稳定的身份**。请从你的认证验证过的信息推导范围，绝不要使用客户端可以随意设置的内容；并使用每次重试都相同、绝不会分配给其他人的 ID。请求没有身份时，请抛出异常，不要退回到共用的值。
- **请在依赖项或中间件中对每个请求进行认证和授权**，而不是在端点函数体中：拿到重放响应的请求，以及拿到 `@coalesce` 共用响应的请求，都不会执行端点。范围只把请求分组，并不为请求授权。

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）有示例、这个函数的每一条规则，以及启用、更改或停用 `key_scope` 之前该做的事。

### 锁与并发

请求在执行端点之前，会先获取它的键的锁，并在端点执行期间定期尝试为锁续期，因此端点可以运行得比 `lock_ttl` 更久。[Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)（英文）说明了锁过期、请求被取消、客户端断开连接时会发生什么。锁是一种租约，并不保证端点的副作用恰好只发生一次：请参阅[锁的已知限制](#锁的已知限制)。

### 存储失败

对存储后端的调用抛出异常时，idemptx 把它的结果视为未知，而不是失败：命令可能已经执行，只是回复丢失了。响应的存储未得到确认时，客户端仍然可能收到响应，而 `on_cache_error` 只控制在请求仍持有锁的情况下，它尝试如何处理那个锁。[Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures)（英文）说明了每一种情况。

### 日志记录

idemptx 会把需要注意的情况，例如已发现丢失的锁、无法确认的缓存写入或无效的范围（scope），以警告和错误的形式，通过 `idemptx` logger 及其下层的 logger 报告：[Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging)（英文）提供了一份最小的配置，供没有配置 logging 的应用使用。

---

## 🤝 合并没有 Idempotency-Key 的并发请求

使用 `@coalesce()` 时，没有 `Idempotency-Key` 的并发相同 `GET` 和 `HEAD` 请求可以共用端点的一次执行：其中一个请求执行端点时，键相同的其他请求可以等待它，并得到它的响应的一份副本，而不是再次执行端点。它适用于执行起来缓慢或代价高昂、又有许多客户端同时请求同一样东西的端点，例如报表或对另一个服务的调用。它需要按路由显式启用。

- **它既不是缓存，也不是为写操作去重的方法**。它无法防止写操作（例如支付）发生两次：写操作的重试请使用 `@idempotent`。
- **它是尽力而为的**。如果响应无法共用、所等待的那次执行抛出异常，或自己的 `wait_timeout` 用完，等待中的请求可能会自己执行端点。在这些情况下，`@coalesce` 都不会产生它自己的错误。
- **它在每个事件循环内工作**，通常也就是在每个工作进程内。使用 Redis 的 `storage_backend`、并且它的服务器能执行 Lua 脚本时，合并的范围可以扩展到多个工作进程和 pod：请参阅 [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英文）。
- **读取可能看不到与它重叠的写入**。要读到客户端刚写入的数据，请发送不会被合并的请求。
- **所有会改变响应的东西都要留在键里**。默认情况下，键包含每个请求头和查询字符串。不要排除响应所依赖的请求头（`ignore_headers`）或查询参数（`key_func`），查询中的凭据也一样；不在请求头中的身份，请用 `key_scope` 放进键里；`public=True` 只用于对所有人都相同的响应，错误响应也包括在内。
- **跨进程合并时，`namespace` 必须区分 idemptx 看不到的差异**：应用、它的数据源、部署的区域和环境，以及响应格式的版本。

其余内容在 [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英文），各小节如下：

- <a name="它做什么不做什么"></a>[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)（英文）
- <a name="示例"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)（英文）
- <a name="哪些请求算作相同"></a>[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)（英文）
- <a name="哪些响应会被共用"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)（英文）
- <a name="等待截止时间与取消"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)（英文）
- <a name="配合-idempotent-使用"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)（英文）
- <a name="新鲜度与适用范围"></a>[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)（英文）
- <a name="合并的限制"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)（英文）
- <a name="跨工作进程与-pod"></a>[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英文）

---

## 🔀 异步 Redis 后端

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

这个客户端同样是用 redis-py 的默认值创建的：生产环境中该设置什么，请参阅 [Redis 兼容性](#-redis-兼容性)。

---

## 🧩 Redis 兼容性

| 支持范围 | CI 中测试的版本 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、最新的 5.x、6.x 和 7.x，以及版本范围允许的最新版本 |
| 能执行 Lua 脚本的 Redis 服务器 7.x、8.x | `redis:7-alpine` 和 `redis:8-alpine`，单机模式 |
| 后端 | `RedisBackend`（同步）和 `AsyncRedisBackend`（`redis.asyncio`） |
| 客户端配置 | RESP2 和 RESP3（`protocol=2` / `3`），`decode_responses` 开启或关闭 |

idemptx 不会配置你传入的客户端：它的协议、重试、超时和连接池都由你决定。因此，以下几项要由你自行设置：

- **超时与重试**。请自行在客户端上设置 `socket_connect_timeout`、`socket_timeout`，以及重试次数有上限的 `retry`，并选择合适的值，使失败的命令连同所有重试都能远在 `lock_ttl / 3`（按默认的 `lock_ttl` 计算是 10 秒）之内结束：redis-py 的默认值在不同版本之间并不相同，使用其中某些默认值时，命令可能会无限期等待。“快速开始”和“异步 Redis 后端”中的客户端用的就是这些默认值。
- **内存**。请在 idemptx 使用的 Redis 上使用 `maxmemory-policy noeviction`：其他策略在 Redis 达到 `maxmemory` 之后，都可能淘汰锁和缓存的响应。设置 `maxmemory` 时请留出充足的余量，并在内存用完之前及早告警：使用 `noeviction` 时，写满的 Redis 会转而拒绝新的锁和响应。
- **未经测试、不受支持**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis 解析器以及客户端缓存。后端的 `prefix` 中请不要使用 `{` 和 `}`。

Redis 会存储响应体和响应头，其中可能包含 `Set-Cookie`，因此请限制对 Redis 的访问。[Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英文）有每一项的细节、这类客户端的配置示例，以及 idemptx 需要的 ACL 权限；[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英文）估算需要预留的内存；[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英文）则有自定义存储后端必须遵守的契约。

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

- **不是每次重试都能拿到第一次的响应**。默认不缓存 5xx 响应；抛出的异常、`StreamingResponse` 和 `FileResponse` 则无论 `cache_status_codes` 怎么设置，都绝不会被缓存。如果没有响应被缓存，你必须为重试会重复该操作及其副作用做好准备。
- **没有 `key_scope` 时，HTTP 方法、路径和 `Idempotency-Key` 都相同的请求，无论由谁发送，都共用一个锁和一份缓存的响应**。请保持签名检查开启（`validate_signature=True`，即默认值），并把每个表明请求者身份、或响应会随之不同的请求头都列入 `signature_headers`：默认只有 `authorization` 和 `cookie`。
- **升级，或更改 `key_scope`，都可能改变存储用键或签名**。0.2.x 绝不能与之后的版本同时处理相同的请求：请按照[更新日志中的升级步骤](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)操作。如果服务器或中间件交给你的应用的请求头名称不是全部小写，从 0.4.1 之前的版本升级之前，请先阅读[更新日志中从 0.4.0 升级的说明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)。在端点上设置 `key_scope`、更改它返回的内容或移除它之前，请先阅读 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）。

其余内容在 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文）。

### 锁的已知限制

`Idempotency-Key` 并不会让端点的副作用恰好只发生一次。锁是一种租约：除非持有它的请求及时续期，否则它只存活 `lock_ttl`，而且在端点执行期间可能丢失（Redis 重启、故障转移或淘汰了它，或者进程或它的连接卡住）。这时，重试可能会再次执行端点，即使第一个请求仍在执行。如果某件事绝不能发生两次（从银行卡扣款、发货），请同时在记录这件事的系统中强制保证，例如在同一个数据库事务中，对该操作的 ID 加上唯一约束。[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英文）列出了各种情况。

---

## 📄 许可证

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
