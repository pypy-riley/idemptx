<!-- source: README.md sha256:99a3327da256cacaf1d00981b993e1ff63156f43c1f6f01b82809d2416695571 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | **简体中文** | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文档译自英文版 [README.md](README.md)，两者如有出入，以英文版为准。深入说明的文档（`docs/`）只有英文版。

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

请参阅 [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英文）。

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

### 如何选择 `key_ttl`

请参阅 [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英文）。

只有在响应仍在缓存中时，也就是第一个请求存储响应后的 `key_ttl` 秒内，重试才能拿到已存储的响应。之后再用同一个 `Idempotency-Key` 发送的请求会作为新请求，再次执行端点。请选择比客户端可能再次发送请求的时间更长的 `key_ttl`：

- 默认的 1 小时覆盖客户端的自动重试，以及短暂中断后再次发送的请求，例如断线了几分钟的客户端发送的请求。
- 对于绝不能执行两次的操作，例如支付和订单，请使用 24 小时，并按下文所示为它预留 Redis 内存。作为对比，Stripe 的 API v1 会在幂等键存在至少 24 小时后将其删除（[Idempotent requests](https://docs.stripe.com/api/idempotent_requests)），而 Powertools for AWS Lambda 的幂等性工具默认将记录保留 1 小时（[Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)）。

**内存用量**：Redis 会保存最近 `key_ttl` 秒内缓存的每个响应，因此它们大约占用：

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

### 用 `key_scope` 按用户或租户隔离键

请参阅 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）。

需要注意的事项：

- **重放时不会执行端点**，所以端点函数体中的检查也不会执行。请在依赖项或中间件中对每个请求进行认证和授权，它们在重放时也会运行。否则，权限在此之后被缩减的请求，例如带着已经不能再付款的令牌、并且 `signature_headers=()` 的请求，仍会收到为它的范围存储的响应。
- **使用经过认证且稳定的身份**。范围决定了请求能收到谁的响应。请从你的认证验证过的信息推导范围，绝不要使用客户端可以随意设置的请求头或参数（在你的应用确认用户属于某个租户之后，就可以使用该租户请求头）。不要使用令牌、电子邮件地址或显示名称，它们会改变或可能被复用：请使用稳定、绝不会分配给其他人的 ID。
- **宁可失败，也不要共用**。请求没有身份时，请抛出异常。不要把 `None` 或空的 ID 格式化进字符串（`f'user-v1:{None}'` 是有效的范围，而且每个这样的请求都相同），也不要退回到共用的值，例如 `'anonymous'`。

**配合 `key_scope` 使用 `signature_headers`**：在同一个范围内，签名检查仍然适用，所以除非你有理由更改，请保留默认值 `('authorization', 'cookie')`。使用默认值时，用更新后的访问令牌发送的重试会得到 `422`，和没有 `key_scope` 时一样。如果范围是已认证的用户，你可以去掉 `authorization`，即 `signature_headers=('cookie',)`，让这样的重试改为拿到已存储的响应，但前提是响应可以交给该用户的每一个令牌和会话：重试收到的响应与存储时完全相同，包括响应体和 `Set-Cookie` 响应头，因此权限较少的会话，或者另一台设备上的会话，会收到第一个会话拿到的内容。只有在相同的条件下才去掉 `cookie`，并保留你的响应所依赖的其他任何请求头。

**启用、更改或停用 `key_scope`**：从 0.3.x 或 0.4.0 升级到 0.4.1，且不设置 `key_scope`、也不更改其他选项时，请求头名称全为小写的请求会保留它们的存储用键和签名：已升级和未升级的进程对这类请求共用锁和已存储的响应，所以你可以逐个升级它们。在 0.4.1 之前，idemptx 只按小写名称查找 `Idempotency-Key` 和 `signature_headers` 中的请求头：如果服务器或中间件交给你的应用的名称有其他大小写形式，请在升级之前先阅读[更新日志中从 0.4.0 升级的说明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)。从 0.2.x 升级则不同：0.3.0 及之后的版本不会读取 0.2.x 存储的响应和锁，所以请在部署之前按照[更新日志中的升级步骤](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)操作。在端点上设置 `key_scope`、更改它的返回值或移除它，都会改变该端点请求的键：在更改之前发送的尝试和在更改之后发送的重试不再共用锁或已存储的响应，所以重试会再次执行端点，即使第一次尝试仍在执行也是如此。idemptx 绝不会用两个键查找同一个请求（不做双重读取）：它无法原子地同时检查两者，而且没有范围的已存储响应并没有记录它属于谁。等待 `lock_ttl` 或 `key_ttl` 过去，也不能让这个更改变得安全：请求在执行期间会一直持有它的锁，而客户端可能在超过 `key_ttl` 之后才重试。因此：

- 同时更改为该端点提供服务的每一个进程，或者对请求进行路由，让同一个操作的所有尝试都到达设置相同的进程：设置不同的进程看不到彼此的锁。
- 在该端点没有请求正在处理时进行更改，或者在客户端可能重试的期间内，持续把更改之前开始的操作的请求发送到使用旧设置的进程。
- 如[锁的已知限制](#锁的已知限制)所述，在记录该副作用的系统中也要防止不能发生两次的事情，让再次执行端点的重试无法重复它的副作用：在同一个数据库事务中记录该操作的唯一 ID，或者把该操作的 ID 交给支持幂等键的支付服务商。只有当服务商按与你的范围相同的身份把键分开时，例如每个租户都有自己的服务商账户，才把 `Idempotency-Key` 原样传给它：通过多个租户共用的账户，发送相同键的两个租户会得到同一个操作的结果。否则，请传递一个在租户之间、操作之间都不同，并且每次尝试都相同的 ID，例如 `json.dumps([tenant_id, idempotency_key])`，或者客户端每次尝试都会发送的订单 ID。
- 变更之前开始的操作沿用它们原来的下游 ID：如果你传给服务商的值会随设置改变，那么无论是启用 `key_scope` 还是再次停用它，这些操作的重试都要继续使用之前的 ID。

### 锁与并发

请参阅 [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)（英文）。

### 存储失败

请参阅 [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures)（英文）。

### 日志记录

请参阅 [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging)（英文）。

---

## 🤝 合并没有 Idempotency-Key 的并发请求

请参阅 [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英文）。

### 它做什么，不做什么

请参阅 [What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)（英文）。

`@coalesce()` 让没有 `Idempotency-Key` 的并发相同 `GET` 和 `HEAD` 请求共用端点的一次执行：其中一个请求执行端点时，键相同的其他请求会等待，并各自得到那个请求的响应的一份副本，而不是再次执行端点。当许多客户端同时请求同一样东西时，它对执行起来缓慢或代价高昂的端点有帮助，例如报表或对另一个服务的调用。它需要按路由显式启用。

- **它不是幂等性**。它不缓存任何东西：在响应分发出去之后才到达的请求会再次执行端点。它无法防止写操作（例如支付）发生两次；要做到这一点，请使用 `@idempotent`。
- **它是尽力而为的**。当响应无法共用、端点抛出异常、请求的 `wait_timeout` 用完，或者已经有 `max_in_flight` 个键正在合并时，请求会自己执行端点。`@coalesce` 绝不会用它自己的错误来响应。
- **请求在每个事件循环内合并**，通常也就是在每个工作进程内：到达另一个工作进程的请求会在那里执行端点。使用 Redis 的 `storage_backend`、并且它的服务器能执行 Lua 脚本时，请求也会跨工作进程和 pod 合并：请参阅[跨工作进程与 pod](#跨工作进程与-pod)。

- <a name="示例"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)（英文）

### 哪些请求算作相同

请参阅 [Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)（英文）。

**`ignore_headers`** 把请求头排除在键之外，例如每个请求都不同、会让任意两个请求彼此分开的追踪请求头：`traceparent`、`tracestate`、`baggage`、`x-request-id`、`x-amzn-trace-id`、`cf-ray`、`x-cloud-trace-context`、`sentry-trace`。请只排除你的响应不依赖的请求头。`authorization`、`proxy-authorization`、`cookie`、`host` 和 `x-api-key` 不能排除（应用装饰器时会抛出 `ValueError`）。

**`key_scope`** 接收一个函数，其契约与 `@idempotent(key_scope=...)` 相同，如[用 `key_scope` 按用户或租户隔离键](#用-key_scope-按用户或租户隔离键)中所述：范围不同的请求绝不会共用响应。范围只是把请求分开，并不对它们进行授权。请在依赖项中进行认证和授权，并让 `key_scope` 读取该依赖项验证过的身份。对于每个可以合并的请求，它会在 `key_func` 之后被调用一次；它抛出的 `HTTPException` 会原样到达客户端，而它抛出的其他任何异常，或者它返回的任何不是有效范围的值，都会让请求以 `500` 失败，与 `@idempotent` 一样。有范围时，请求头仍然保留在键中：同一个租户中凭据不同的用户，仍然不会共用响应。

**`key_func`** 接收一个以 `Request` 为参数的函数，它和 `key_scope` 一样可以是同步或异步的，其结果在键中代替原始查询字符串，例如排好序、并去掉了 `utm_source` 这类跟踪参数的查询参数。它只替换查询字符串，不替换其他任何部分：HTTP 方法、路径、请求头、范围和请求体都保留在键中。如果它返回 `None`，请求会自己执行端点。它必须返回一个不是空白、以 UTF-8 编码最多 4,096 字节的字符串，或者 `None`；它的错误与 `key_scope` 的错误一样处理。如果凭据通过查询字符串传递（`?api_key=...`），结果必须保留它们。

**`public=True`** 声明响应与请求者是谁无关：键中只包含 `Host`、`Accept`、`Accept-Encoding` 和 `Accept-Language` 请求头，因此来自不同用户、带有不同凭据的请求也会共用这个响应。它附带两项保护：`3xx` 响应（它的 `Location` 可能因用户而异）和带有 `Cache-Control: private` 的响应（每个端点记录一次警告）绝不会被共用。它不能与 `key_scope` 一起使用，也不能与非空的 `ignore_headers` 一起使用（`TypeError`）。请只对每个人都相同的响应使用它，例如公开的目录。

**不在请求头中的身份**。客户端证书（mTLS）、客户端的地址、由代理添加而你用 `ignore_headers` 排除了的身份请求头，或者查询字符串中被 `key_func` 丢弃的令牌：只在这些地方不同的请求具有相同的键，并会共用响应。请用 `key_scope` 把这类身份放进范围。idemptx 无法得知应用识别其客户端的每一种方式。在各方面都相同的匿名请求会被合并，这正是预期的行为。

- <a name="哪些响应会被共用"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)（英文）
- <a name="等待截止时间与取消"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)（英文）
- <a name="配合-idempotent-使用"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)（英文）

### 新鲜度与适用范围

请参阅 [Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)（英文）。

一组请求在其执行的响应分发出去时关闭：从那时起到达的请求会开始一次新的执行。因此，一个响应最多只落后端点的一次执行。在一个相同的请求执行期间到达的请求，会得到那个请求的响应，即使两者之间发生了写入：这正是合并的含义。要读取客户端刚刚写入的内容，请发送一个不会被合并的请求，例如让 `key_func` 对它返回 `None`。

没有 Redis 的 `storage_backend`，或者它的服务器不执行 Lua 脚本时，请求按事件循环合并。有多个工作进程时，对于到达它的每一组并发请求，每个工作进程都会执行一次端点。

使用能执行 Lua 脚本的 Redis 时，分布在多个进程中的一组请求，会在其中任何一个请求得到响应之前，在 Redis 中以一个脚本关闭：从那时起到达的请求，无论在哪个进程，都会开始一次新的执行。这次执行要等到关闭之后、分发完响应，才把响应发布到 Redis，保留 2 秒，而且只在有其他进程的请求在它关闭之前加入时才发布：只有这些请求会得到它。如果关闭这次执行失败，或总共耗时超过 100 ms（包括它的每一次往返，Redis 丢失了脚本时还要再多两次），响应仍会照常分发，但不会发布任何内容：其他进程中等待这次执行的请求，以及在 Redis 得知它已关闭之前在 Redis 中加入它的请求，都会转而进行一次新的执行。这只在 Redis 保留着它的数据时成立：如果 Redis 的状态回退到过去，原因可能是它的时钟被往回调、同时又丢失了一组请求的执行计数器，或者它从较旧的快照恢复，或者故障转移丢失了它已确认的写入，那么已经分发过的一次执行可能在 Redis 中再次开始，而加入它的请求会得到那个响应。请不要让 Redis 服务器的时钟往回跳（让 NTP 以渐进方式调整，即 slew），也不要把合并所用的 Redis 从旧的快照恢复。Redis 发生故障期间，每个工作进程只合并它自己的请求，两个工作进程可能各自为同一组请求执行端点。

- <a name="合并的限制"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)（英文）

### 跨工作进程与 pod

请参阅 [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英文）。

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

请参阅 [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英文）。

| 支持范围 | CI 中测试的版本 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、最新的 5.x、6.x 和 7.x，以及版本范围允许的最新版本 |
| Redis 服务器 7.x、8.x | `redis:7-alpine` 和 `redis:8-alpine`，单机模式 |
| 后端 | `RedisBackend`（同步）和 `AsyncRedisBackend`（`redis.asyncio`） |
| 客户端配置 | RESP2 和 RESP3（`protocol=2` / `3`），`decode_responses` 开启或关闭 |

idemptx 会原样使用你传入的客户端：绝不会修改它的协议、重试、超时或连接池。下面说明这些配置对 idemptx 意味着什么。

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

- **内存上限与淘汰**：idemptx 存储的每个键都有 TTL（缓存的响应是 `key_ttl`，锁是 `lock_ttl`），因此一旦 Redis 达到 `maxmemory`，除 `noeviction` 以外的任何 `maxmemory-policy` 都可能淘汰它们，`volatile-*` 策略也不例外。响应被淘汰后，重试会再次执行端点。锁被淘汰后，重试会在第一个请求仍在执行端点时执行端点；如果第一个请求的端点在下一次续期时仍在执行，第一个请求会记录 `Lost idempotency lock ...`。在把 Redis 7.4 和 8.12 填充到超过 `maxmemory` 的测试中，每一种会淘汰键的策略都淘汰了已存储的响应，而且除 `allkeys-lfu` 和 `volatile-lfu` 之外，也都淘汰了端点正在执行的请求的锁，导致重试第二次执行了端点。

  因此，请在 idemptx 使用的 Redis 上使用 `maxmemory-policy noeviction`，最好是 idemptx 专用的 Redis：该策略作用于整个服务器，因此无法与依赖淘汰的缓存共用同一个服务器。设置 `maxmemory` 时，请在[如何选择 `key_ttl`](#如何选择-key_ttl) 的估算值之上留出充足的余量，并在 `used_memory`（见 `INFO memory`）达到它之前及早告警；`evicted_keys`（见 `INFO stats`）必须保持为 0。Redis 默认使用 `noeviction`，但配置为缓存用途的服务器可能不是，而 Amazon ElastiCache 的默认参数组使用 `volatile-lru`（[Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)）：请检查 `CONFIG GET maxmemory-policy`，或者你所用服务的设置。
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

请参阅 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文）。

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

请参阅 [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英文）。

锁是一种租约：除非持有它的请求及时续期，否则它只存活 `lock_ttl`。idemptx 只在请求的租约有效时才启动端点，但租约无法让端点的副作用恰好只发生一次。如果某件事绝不能发生两次（从银行卡扣款、发货），请同时在存储该副作用的系统中强制保证，例如在同一个数据库事务中对幂等键设置唯一约束（使用 `key_scope` 时，则是对键加上范围中的身份，例如租户 ID，一起设置），或者使用由该系统检查的 fencing token。

---

## 📄 许可证

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
