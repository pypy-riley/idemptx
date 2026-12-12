<!-- source: README.md sha256:5e4debba6082d9b5e2dd802f4b2a965d42be51085bf15c03d2839937fff5612a -->

[English](README.md) | [繁體中文](README.zh-TW.md) | **简体中文** | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文档译自英文版 [README.md](README.md)，两者如有出入，以英文版为准。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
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
| 同一个键被用于不同的请求 | `ConflictRequestException` | `422` | |
| 该键仍在被另一个请求处理 | `RequestInProgressException` | `409` | `Retry-After: 1` |

响应体采用 FastAPI 惯用的错误格式，例如 `{"detail": "Missing Idempotency-Key"}`。每个异常还提供 `status_code`、`detail` 和 `headers`，你可以用它们自行构造响应。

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
)
```

这个示例按照 `idempotent()` 参数的顺序列出了所有选项。

- `key_ttl`（默认 `3600`，即 1 小时）：已完成的响应保留在缓存中以供重放的秒数。必须大于 0。参见[如何选择 `key_ttl`](#如何选择-key_ttl)。
- `wait_timeout`（默认 `0`）：当另一个请求持有同一个键的锁时，最多等待这么多秒（每 0.1 秒检查一次）：该请求的缓存响应一出现就立即重放；如果那个请求释放了键却没有缓存任何响应（它失败了，或者它的响应不会被缓存），本请求会接管这个键并执行端点。`0` 会立即以 `RequestInProgressException`（409）响应；等待结束时另一个请求仍持有锁的，也是如此。
- `validate_signature`（默认 `True`）：将请求的哈希与该键存储的哈希进行比较，两者不同时抛出 `ConflictRequestException`（422）。哈希涵盖 HTTP 方法、路径、按名称排序的查询参数、原始请求体字节，以及 `signature_headers` 中列出的请求头。设为 `False` 时不计算哈希，任何复用某个键的请求都会拿到缓存的响应，无论是谁发送的。
- `signature_headers`（默认 `('authorization', 'cookie')`）：纳入签名的请求头（不区分大小写）。使用默认值时，其他用户复用某个键会得到 422，而不是第一个用户的响应。缩减这个列表之前，请先阅读下文“限制”中的“用户之间的隔离”，并加入你的客户端用于身份验证的其他任何请求头。它必须是由名称组成的序列，不能是单个字符串。
- `cache_status_codes`（默认 `range(100, 500)`，即 5xx 以外的全部）：其响应会被缓存并重放的状态码。其他状态码的响应仍会返回，但不会被缓存，因此用同一个键重试时会再次执行端点。例如 `range(200, 300)` 只缓存成功的响应，`range(100, 600)` 则缓存全部。
- `lock_ttl`（默认 `30`）：端点执行期间，请求对其键所持有的锁的存活时间，单位为秒（须大于 0）。只要请求仍在处理，锁就会每 `lock_ttl / 3` 秒续期一次，因此端点的执行时间可以超过 `lock_ttl`；`lock_ttl` 只限定崩溃或卡住的进程最多让这个键保持锁定多久。在那之后，用同一个键重试会再次执行端点。
- `on_cache_error`（默认 `'hold_lock'`）：端点返回了要缓存的响应，但无法确认响应已存储时（因为后端抛出了异常，或者请求在此期间被取消，参见下文“存储失败”），锁如何处理。`'hold_lock'` 会尝试保留锁直到 `lock_ttl` 到期，因此在这段时间内的重试会得到 `RequestInProgressException`（409），而不是再次执行端点。`'release_lock'` 会尝试立即释放锁（fail-open：除非响应实际上已经存储，否则重试会再次执行端点）。两者都只作用于本请求仍持有的锁。
- `required`（默认 `True`）：设为 `False` 时，没有 `Idempotency-Key` 请求头的请求会照常执行端点，不加锁也不缓存，而不是抛出 `MissingKeyException`（400）。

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

### 锁与并发

- 请求在执行端点之前，先获取其键（HTTP 方法、路径和 `Idempotency-Key`）的锁，获取之后再检查一次缓存，因此如果在此期间已经存储了响应，就会改为重放该响应。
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

idemptx 通过 `idemptx` logger 及其下级 logger（`idemptx.decorator`、...）的警告和错误，报告需要注意的情况，例如 `Lost idempotency lock ...`，或者无法存储的响应。如果你的应用没有配置 logging，Python 会通过它的最后兜底处理器（last-resort handler）输出这些消息：只有消息本身，没有时间、级别或 logger 名称。uvicorn 默认的 logging 配置只覆盖 uvicorn 自己的 logger。下面是最简单的配置，请在应用启动时执行：

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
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

| 支持范围 | CI 中测试的版本 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、最新的 5.x、6.x 和 7.x，以及版本范围允许的最新版本 |
| Redis 服务器 7.x、8.x | `redis:7-alpine` 和 `redis:8-alpine`，单机模式 |
| 后端 | `RedisBackend`（同步）和 `AsyncRedisBackend`（`redis.asyncio`） |
| 客户端配置 | RESP2 和 RESP3（`protocol=2` / `3`），`decode_responses` 开启或关闭 |

idemptx 会原样使用你传入的客户端：绝不会修改它的协议、重试、超时或连接池。下面说明这些配置对 idemptx 意味着什么。

- **为什么是 4.5.5**：idemptx 在正常运行中就会取消进行中的 Redis 命令，例如请求结束时仍在等待回复的锁续期。在更早的 redis-py 版本中，取消异步命令可能导致同一连接上后续的命令读到它的回复，使某个请求拿到另一个请求的缓存响应（4.2.0 到 4.4.3 以及 4.5.0 到 4.5.3，[CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) 和 [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)），或者导致连接无法再使用（4.4.4 和 4.5.4，出现在下文所述的 `WATCH`/`MULTI` 回退方案中）。
- **Lua 脚本**：锁操作以 Lua 脚本执行（`EVALSHA`，以及在服务器返回 `NOSCRIPT` 时使用 `SCRIPT LOAD`，例如在 `SCRIPT FLUSH` 或重启之后）。只有完全不认识这些命令的服务器才会使用回退方案：记录一次警告，并改为执行等效的 `WATCH`/`MULTI`/`EXEC` 事务。拒绝这些命令的 ACL（`NOPERM`）不会被绕过：该操作会抛出异常。下文的“ACL 权限”列出了 Redis 用户需要的权限。
- **ACL 权限**：idemptx 只使用以其 `prefix`（默认为 `idempotency:`）开头的键。它会执行 `GET`、`SET`、`DEL`、`PEXPIRE` 和 `EXISTS`，其中一部分在它的 Lua 脚本内执行（Redis 也会按用户的权限检查脚本所执行的命令），并通过 `EVALSHA` 和 `SCRIPT LOAD` 执行这些脚本。供 idemptx 使用的 Redis 用户需要以下权限，不需要其他权限（请换成你自己的密码，并在键模式中使用你的 `prefix`）：

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  在不支持 Lua 脚本的服务器上，回退方案会执行 `WATCH`、`MULTI`、`EXEC` 和 `UNWATCH`，而不是脚本，因此需要用 `+watch +multi +exec +unwatch` 代替 `+evalsha +script|load`。这些是 idemptx 自身的命令。redis-py 建立连接不需要其他权限（`AUTH` 和 `HELLO` 不需要任何权限）。redis-py 5 及更高版本还会发送 `CLIENT SETINFO`，被拒绝时会忽略；此时 Redis 会把这次拒绝记录在 `ACL LOG` 中，加上 `+client|setinfo` 即可避免。使用 0 以外的数据库、`client_name` 或 `health_check_interval` 创建的客户端，还分别需要 `+select`、`+client|setname` 或 `+ping`。你的应用通过同一个客户端执行的其他任何操作，都需要各自的权限。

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
- **未经测试、不受支持**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis 解析器以及客户端缓存。特别是在 Redis Cluster 上，`WATCH`/`MULTI` 回退方案无法工作，而且锁脚本要求一个请求的缓存条目和锁位于同一个哈希槽（slot）：为此，键会把幂等键放在 `{...}` 哈希标签（hash tag）中，而包含 `{` 或 `}` 的 `prefix` 会破坏这一点。`prefix` 中请不要使用花括号。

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
- **状态码**：默认不缓存 5xx 响应，因此重试会再次执行。请用 `cache_status_codes` 选择要缓存哪些响应，例如 `cache_status_codes=range(200, 300)`，或者用 `range(100, 600)` 缓存全部。在响应没有被缓存、或端点抛出异常之后，重试会再次执行端点，因此会重复第一次尝试在失败前已经做过的事，例如一笔确认信息丢失的扣款：如果执行这类变更的服务支持幂等键，请把 `Idempotency-Key` 传给它，或者在记录这项变更的地方去重。
- **请求签名**：HTTP 方法、路径、查询参数（按名称排序）、原始请求体，以及 `signature_headers` 中列出的请求头（默认：`('authorization', 'cookie')`）。其他请求头（`User-Agent`、追踪 ID 等）在重试之间可能会变化。设置 `validate_signature=False` 时不计算签名，新的响应也不会带有 `X-Idempotency-Signature`。
- **用户之间的隔离**：缓存键只由 HTTP 方法、路径和 `Idempotency-Key` 组成，并不包含用户。两个用户发送相同的键时，防止一个用户拿到另一个用户的缓存响应（包括响应体和 `Set-Cookie`，均原样重放）的机制是签名检查，而它只有在凭据位于 `signature_headers` 中时才有效：
  - `Cookie` 包含在默认值中，使基于 cookie 的会话和 `Authorization` 一样得到隔离：其他用户复用该键时会得到 `ConflictRequestException`（配合 `install_exception_handlers` 时为 422），而不是第一个用户的响应。
  - 代价是：`Cookie` 请求头发生变化的重试（例如第一个响应设置了新的 cookie，或者某个跟踪 cookie 变了）也会得到 `ConflictRequestException`（422）。你可以缩减这个列表，例如 `signature_headers=('authorization',)`，但这样你就必须确保 `Idempotency-Key` 绝不会在用户之间共用（例如由客户端生成随机的键，并且不复用）。
  - `Authorization` 也有同样的代价：如果客户端在同一个请求的两次尝试之间更新了访问令牌（access token），例如 OAuth 和 JWT 客户端在令牌过期时就会这样做，重试就会带着另一个 `Authorization` 请求头发送，这个重试同样会得到 `ConflictRequestException`（422），即使它来自同一个用户。要避免这种情况，请在令牌仍然有效时，用同一个令牌发送同一个请求的每一次尝试，例如在第一次尝试之前就更新即将过期的令牌，而不是在两次尝试之间更新。把 `authorization` 从 `signature_headers` 中去掉也能避免，但这样就和 `Cookie` 的情况一样，你必须确保 `Idempotency-Key` 绝不会在用户之间共用。
  - 如果客户端通过其他请求头进行身份验证（API 密钥、租户请求头等），请把它加入 `signature_headers`。空列表或 `validate_signature=False` 完全不提供任何隔离。
  - 客户端应当为每个操作生成一个随机、不可预测的键，例如 UUID v4。可以预测的键（例如订单号）也可能被另一个客户端以相同的 HTTP 方法和路径使用。使用默认的 `wait_timeout=0` 时，在两个使用相同键的请求中，第二个请求在第一个请求执行期间会得到 `409`。第一个请求的响应存储之后，在它过期（`key_ttl`）之前，如果两者的签名不同且启用了签名验证（`validate_signature`，默认启用），第二个请求就会得到 `422`；否则会向它重放第一个请求已存储的响应。无论哪种情况，第二个请求都不会执行。因此，抢先使用这个键的另一个客户端会让原本要使用这个键的请求无法执行，而较晚使用这个键的客户端，如果签名相同，则可能收到该请求的响应，就和键在用户之间共用时一样。
  - 不依赖签名的完全隔离，需要让缓存键按用户或租户划分范围，这已计划作为一项单独的功能实现。
- **从 0.2.x 升级**：0.3.0 不会读取 0.2.x 存储的响应和锁，因此两者绝不能同时处理相同的请求。请按照[更新日志中的升级步骤](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)操作。

### 锁的已知限制

锁是一种租约：除非持有它的请求及时续期，否则它只存活 `lock_ttl`。idemptx 只在请求的租约有效时才启动端点，但租约无法让端点的副作用恰好只发生一次。如果某件事绝不能发生两次（从银行卡扣款、发货），请同时在存储该副作用的系统中强制保证，例如在同一个数据库事务中对幂等键设置唯一约束，或者使用由该系统检查的 fencing token。

- **锁丢失时，第二个请求就会执行**。如果锁在端点执行期间消失，用同一个键重试会在同一时间再次执行端点。以下情况会导致这种结果：Redis 丢失了锁（未开启持久化时重启、故障转移到尚未收到该锁的副本、在 `maxmemory` 下被淘汰）、Redis 无法连接的时间超过锁的剩余存活时间、有其他程序删除了锁，或者进程卡住（长时间暂停、事件循环被阻塞、Redis 连接卡住）太久而来不及续期租约。idemptx 会记录丢失的锁（`Lost idempotency lock ...`），而丢失锁的请求，在另一个请求持有锁或已存储响应时，不会存储自己的响应。要防止 Redis 淘汰锁，参见 [Redis 兼容性](#-redis-兼容性)中的“内存上限与淘汰”。
- **端点开始前的最后一次检查只在本地进行**。请求在启动端点之前，会向后端确认它的锁。普通 `def` 端点如果之后还要等待工作线程，在获得线程时会再检查一次，但只依据请求自己掌握的信息：它最后一次续期成功的时间，以及是否有某次续期发现锁已不存在。在此期间从 Redis 删除的锁，在那里不会被发现。
- **`wait_timeout=0`（默认）绝不会第二次获取同一个键**。如果租约在端点开始之前就丢失，请求会重放已存储的响应，或者返回 `409`。`wait_timeout` 只限定一个请求等待另一个请求的时间上限；它不会提前中止后端调用（参见 [Redis 兼容性](#-redis-兼容性)中的“重试和超时”）。
- **回复丢失时，结果无法确定**。抛出异常、或者报告没有做任何修改的缓存写入或释放，并不能证明什么都没有改变：回复丢失的那条命令，可能已经存储了响应，或者释放了锁。请求结束时释放或保留锁是尽力而为，请求最多等待 5 秒。
- **`key_ttl` 从最后一次成功写入开始计算**。如果 Redis 客户端重试一次回复丢失的缓存写入，而这次重试在第一次尝试所存储的响应过期之后才到达 Redis，它会再次存储响应，并保留完整的 `key_ttl`，除非届时另一个请求持有这个键或已存储响应。只要有一次重试因为客户端的重试和退避或者进程卡住，延迟超过了 `key_ttl` 的剩余时间，就会发生这种情况，因此任何 `key_ttl` 都可能出现，包括默认的 3600 秒：idemptx 不限制缓存写入的耗时。
- **自定义后端**必须遵守 `idemptx.backend.base`（[源代码](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)）中的锁契约：以原子方式比较所有者令牌，并且在同一个令牌已持有锁时，让 `acquire_lock` 返回 `True`，且不延长锁的有效期。否则，`acquire_lock` 命令因回复丢失而被重试的请求，会因为自己的锁而得到 `409`。

---

## 📄 许可证

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
