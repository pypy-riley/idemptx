<!-- source: README.md sha256:c45a7d0b7d49583acb9ea4fe5dc7b3f3a062fed1e5a1dbd0d9127a66229d0af6 -->

[English](README.md) | **繁體中文** | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文件譯自英文版 [README.md](README.md)，兩者如有出入，以英文版為準。深入說明的文件（`docs/`）只有英文版。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> FastAPI 的冪等鍵（idempotency key）與請求合併（request coalescing）：`@idempotent` 把寫入（例如付款）已儲存的回應，重播給帶有相同 `Idempotency-Key` 的重試；`@coalesce` 則讓並行且相同的 `GET` 請求共用端點的同一次執行。

兩者都能以 Redis 作為後端，伺服器須能執行 Lua 腳本：`@idempotent` 把它的鎖與快取的回應存放在 Redis，`@coalesce` 則透過 Redis 跨工作行程與 pod 合併請求。沒有 Redis，或 Redis 失敗時，`@coalesce` 會在每個工作行程之內合併。

---

## ✨ 功能特色

- ✅ 內建支援 `Idempotency-Key` 標頭
- 🤝 可選的 `@coalesce`，讓沒有 `Idempotency-Key`、並行且相同的 `GET` 請求共用端點的同一次執行，在每個工作行程之內，或透過能執行 Lua 腳本的 Redis 跨工作行程與 pod
- 🔒 以 Redis 實作的鎖，防止重複執行
- ⚡️ 同步與非同步後端，自動偵測
- 🧠 請求簽章驗證（HTTP 方法 + 路徑 + 排序後的查詢參數 + 主體，預設再加上 `Authorization` 與 `Cookie` 標頭）
- 👥 可選的 `key_scope`，讓不同使用者或租戶的鍵彼此分開
- ⏳ 可設定的 `wait_timeout` 行為
- 🔁 從快取精確重播回應（主體位元組、狀態碼與標頭），適用於 dict、list、Pydantic 模型、`response_model` 路由，以及任何非串流的 `Response`
- 🚫 預設不快取 5xx 回應，因此發生暫時性錯誤後，重試仍可能成功
- 🧵 支援 `async def` 與一般 `def` 端點
- 🔢 記憶體後端，供測試或本機使用

---

## 📦 安裝

```bash
pip install idemptx
```

需要 Python 3.11 以上版本和 FastAPI 0.130.0 以上版本（因此也需要 Pydantic 2），並會安裝 redis-py `>=4.5.5,<9` 和 AnyIO `>=4.10.0,<5`。支援哪些 Redis 伺服器、哪些用戶端設定需要注意，請參閱 [Redis 相容性](#-redis-相容性)。

---

## 🚀 快速入門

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

> ⚠️ 端點需要一個型別註記為 `Request` 的參數，名稱不拘（例如 `req: Request`）。

用戶端為每個操作在 `Idempotency-Key` 標頭中送出一個新的隨機值，例如 UUID v4，並在每次重試該操作時，以同一個鍵送出同一個請求。鍵為什麼不能是可預測的，請參閱 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文）中的「Isolation between users」。

上面的用戶端是以 redis-py 的預設值建立的。在正式環境中，請自行設定它的連線逾時、讀取逾時與重試次數的上限：請參閱 [Redis 相容性](#-redis-相容性)。

---

## 💡 範例

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) 是一個在 Docker Compose 中搭配 Redis 執行的付款 API，使用說明文件為付款建議的設定。用 `docker compose up --build` 啟動它，再執行它的示範程式 `python3 client.py`：示範程式會重試一筆付款、把這筆付款的冪等鍵用於另一筆不同的付款、在一筆付款仍在處理時重試，並送出一筆沒有冪等鍵的付款，最後印出每個回應，以及每筆付款被扣款的次數。範例的 README 說明了每個回應與每項設定。

---

## 📚 文件

本 README 是概覽。詳細說明在 [`docs/`](https://github.com/pypy-riley/idemptx/blob/main/docs/README.md)（英文）的各頁，這些頁面只有英文版：

| 頁面 | 內容 |
|---|---|
| [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英文） | `@idempotent` 的每個選項、如何選擇 `key_ttl`、鎖、儲存失敗、日誌記錄 |
| [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文） | 把不同使用者或租戶的鍵分開 |
| [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英文） | `@coalesce`：讓並行的相同請求共用端點的一次執行 |
| [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英文） | 支援的版本、ACL 權限、用戶端的逾時與重試、記憶體與逐出 |
| [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文） | 哪些內容會被快取與重播、使用者之間的隔離、鎖不保證什麼 |

---

## 🚦 錯誤回應

`@idempotent` 以拋出例外的方式回報問題。`install_exception_handlers(app)` 會註冊一個處理器，以 IETF 草案 [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) 建議的狀態碼回應這些例外。如果沒有註冊，FastAPI 會把它們當成未處理的錯誤，用戶端會收到 `500 Internal Server Error`。

| 情況 | 例外 | 狀態碼 | 額外標頭 |
|---|---|---|---|
| 缺少 `Idempotency-Key` 標頭（且 `required=True`） | `MissingKeyException` | `400` | |
| 以簽章不同的請求重複使用同一個鍵（且 `validate_signature=True`） | `ConflictRequestException` | `422` | |
| 這個鍵仍在由另一個請求處理中 | `RequestInProgressException` | `409` | `Retry-After: 1` |

回應主體採用 FastAPI 一貫的錯誤格式，例如 `{"detail": "Missing Idempotency-Key"}`。每個例外也都提供 `status_code`、`detail` 與 `headers`，你可以用它們自行組出回應。

`key_scope` 拋出的 `HTTPException` 會原樣送達用戶端。它拋出的其他任何例外，或它回傳的值不是有效的範圍（不是空白、且能以 UTF-8 編碼的字串）時，請求會以 `RuntimeError` 失敗；無論是否安裝了處理器，結果都是 `500`：請參閱[以 `key_scope` 依使用者或租戶隔離鍵](#以-key_scope-依使用者或租戶隔離鍵)。

請求比對的對象是其鍵所儲存的回應，因此帶有該鍵的第一個請求仍在執行時，送來的另一個不同請求會得到 `409`（若設定了 `wait_timeout` 則會等待），而不是 `422`。第一個回應儲存之後，它才會得到 `422`；如果那個回應不會被快取（請參閱 `cache_status_codes`），它則會被當成新的請求執行。

> ⚠️ 0.3.0 的行為變更：以不同的請求重複使用鍵，會得到 **422**。0.2.x 沒有提供處理器，而本專案自己的測試把這種情況對應為 409。若要維持 409，請為 `ConflictRequestException` 註冊你自己的處理器。

你自己為其中某個例外註冊的處理器，優先於 `install_exception_handlers` 註冊的處理器。為它們的基底類別 `IdempotencyException` 註冊的處理器，只有在呼叫 `install_exception_handlers(app)` 之後註冊時才會優先：若在之前註冊，它會被取代。若要更改 `Retry-After` 的值，請設定 `RequestInProgressException.default_retry_after`（單位為秒）。

---

## 🔧 進階用法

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

這個範例依照 `idempotent()` 參數的順序列出所有選項。最後一個選項 `key_scope` 只能以名稱傳入；`user_scope` 代表一個函式，例如 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）中的那個。

`storage_backend` 為必填。其他選項與各自的預設值如下（上面的範例把其中幾個設成了別的值）：

| 選項 | 預設值 | 控制什麼 |
|---|---|---|
| `key_ttl` | `3600` | 快取回應的存活時間，單位為秒。 |
| `required` | `True` | 請求是否必須帶有 `Idempotency-Key`。設為 `False` 時，對於沒有它的請求，`@idempotent` 不會取得鎖，也不會快取回應。 |
| `wait_timeout` | `0` | 當另一個請求持有同一個鍵的鎖時，請求最多等待它多久，單位為秒。`0` 表示不等待。 |
| `validate_signature` | `True` | 是否把請求的雜湊（方法、路徑、查詢參數、主體與 `signature_headers`）與為該鍵儲存的雜湊做比對。 |
| `signature_headers` | `('authorization', 'cookie')` | 雜湊所包含的請求標頭。 |
| `cache_status_codes` | `range(100, 500)` | 哪些狀態碼的回應有資格被快取。預設值不包含 5xx。 |
| `lock_ttl` | `30` | 請求在它的鍵上持有的鎖的存活時間，單位為秒。請求會嘗試為鎖續期，因此端點可以執行得比 `lock_ttl` 久。 |
| `on_cache_error` | `'hold_lock'` | 回應的儲存未獲確認時，請求如何處理它的鎖：`'hold_lock'` 會嘗試把鎖保留到 `lock_ttl` 過期，`'release_lock'` 會嘗試立即釋放它。 |
| `key_scope` | `None` | 回傳請求範圍的函式，範圍例如已驗證身分的使用者或租戶的 ID。為 `None` 時，請求沒有範圍。 |

每個選項的完整說明請參閱 [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英文）。

### 如何選擇 `key_ttl`

`key_ttl` 是快取回應的存活時間。回應不在快取中之後，再以同一個 `Idempotency-Key` 送出的請求可能會再次執行端點，因此請選擇比用戶端可能再次送出請求的時間更長的 `key_ttl`。預設為 1 小時；對於絕不能執行兩次的操作，例如付款與訂單，建議使用 24 小時。[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英文）說明了理由，並估算某個 `key_ttl` 所需的 Redis 記憶體。

### 以 `key_scope` 依使用者或租戶隔離鍵

沒有 `key_scope` 時，HTTP 方法、路徑與 `Idempotency-Key` 都相同的請求，不論由誰送出，都共用一個鎖與一份快取的回應。`key_scope` 接受一個函式，它回傳請求的範圍（scope），也就是一個字串，例如代表已驗證身分的使用者的 `user-v1:<id>`：範圍不同的請求絕不會共用鎖或快取的回應。

- **回傳已驗證且穩定的身分**。請從你的身分驗證所驗證過的資訊推導出範圍，絕不要用用戶端可以任意設定的內容；並使用每次重試都相同、絕不會分配給其他人的 ID。請求沒有身分時，請拋出例外，不要退回到共用的值。
- **請在相依項目或中介軟體中對每個請求進行身分驗證與授權**，而不是在端點主體中：拿到重播回應的請求，以及拿到 `@coalesce` 共用回應的請求，都不會執行端點。範圍只把請求分組，並不為請求授權。

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）有範例、這個函式的每一條規則，以及啟用、變更或停用 `key_scope` 之前該做的事。

### 鎖與並行

請求在執行端點之前，會先取得它的鍵的鎖，並在端點執行期間定期嘗試為鎖續期，因此端點可以執行得比 `lock_ttl` 久。[Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)（英文）說明了鎖過期、請求被取消、用戶端中斷連線時會發生什麼。鎖是一種租約，並不保證端點的副作用恰好只發生一次：請參閱[鎖的已知限制](#鎖的已知限制)。

### 儲存失敗

對儲存後端的呼叫拋出例外時，idemptx 把它的結果視為未知，而不是失敗：指令可能已經執行，只是回覆遺失了。回應的儲存未獲確認時，用戶端仍然可能收到回應，而 `on_cache_error` 只控制在請求仍持有鎖的情況下，它嘗試如何處理那個鎖。[Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures)（英文）說明了每一種情況。

### 日誌記錄

idemptx 會把需要注意的狀況，例如已發現遺失的鎖、無法確認的快取寫入或無效的範圍（scope），以警告與錯誤的形式，透過 `idemptx` logger 及其下層的 logger 回報：[Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging)（英文）提供了一份最小的設定，供沒有設定 logging 的應用程式使用。

---

## 🤝 合併沒有 Idempotency-Key 的並行請求

使用 `@coalesce()` 時，沒有 `Idempotency-Key`、並行且相同的 `GET` 與 `HEAD` 請求可以共用端點的同一次執行：其中一個請求執行端點時，鍵相同的其他請求可以等待它，並拿到它的回應的副本，而不是再次執行端點。它適用於執行起來緩慢或昂貴、又有許多用戶端同時要求同樣東西的端點，例如報表，或對另一個服務的呼叫。它需要主動啟用，並以路由為單位。

- **它既不是快取，也不是替寫入去重的方法**。它無法防止寫入（例如付款）發生兩次：寫入的重試請使用 `@idempotent`。
- **它是盡力而為**。如果回應無法共用、所等待的那次執行拋出例外，或自己的 `wait_timeout` 用完，等待中的請求可能會自己執行端點。在這些情況下，`@coalesce` 都不會產生它自己的錯誤。
- **它在每個事件迴圈之內運作**，通常也就是在每個工作行程之內。使用 Redis 的 `storage_backend`、而且它的伺服器能執行 Lua 腳本時，合併（coalesce）的範圍可以擴及多個工作行程與 pod：請參閱 [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英文）。
- **讀取可能看不到與它重疊的寫入**。要讀到用戶端剛寫入的資料，請送出不會被合併的請求。
- **所有會改變回應的東西都要留在鍵裡**。預設情況下，鍵包含每個請求標頭與查詢字串。不要排除回應所依賴的標頭（`ignore_headers`）或查詢參數（`key_func`），查詢中的憑證也一樣；不在標頭中的身分，請用 `key_scope` 放進鍵裡；`public=True` 只用於對所有人都相同的回應，錯誤回應也包括在內。
- **跨行程合併時，`namespace` 必須區分 idemptx 看不到的差異**：應用程式、它的資料來源、部署的區域與環境，以及回應格式的版本。

其餘內容在 [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英文），各小節如下：

- <a name="它做什麼不做什麼"></a>[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)（英文）
- <a name="範例"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)（英文）
- <a name="哪些請求算是相同的"></a>[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)（英文）
- <a name="哪些回應會被共用"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)（英文）
- <a name="等待截止時間與取消"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)（英文）
- <a name="搭配-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)（英文）
- <a name="新鮮度與適用範圍"></a>[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)（英文）
- <a name="合併的限制"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)（英文）
- <a name="跨工作行程與-pod"></a>[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英文）

---

## 🔀 非同步 Redis 後端

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

這個用戶端同樣是以 redis-py 的預設值建立的：正式環境中該設定什麼，請參閱 [Redis 相容性](#-redis-相容性)。

---

## 🧩 Redis 相容性

| 支援範圍 | CI 測試項目 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、最新的 5.x、6.x 與 7.x，以及版本範圍允許的最新版本 |
| 能執行 Lua 腳本的 Redis 伺服器 7.x、8.x | `redis:7-alpine` 與 `redis:8-alpine`，單機模式 |
| 後端 | `RedisBackend`（同步）與 `AsyncRedisBackend`（`redis.asyncio`） |
| 用戶端設定 | RESP2 與 RESP3（`protocol=2` / `3`），`decode_responses` 開啟或關閉 |

idemptx 不會設定你傳入的用戶端：它的協定、重試、逾時與連線池都由你決定。因此，以下幾項要由你自行設定：

- **逾時與重試**。請自行在用戶端上設定 `socket_connect_timeout`、`socket_timeout`，以及重試次數有上限的 `retry`，並選擇適當的值，讓失敗的指令連同所有重試都能遠在 `lock_ttl / 3`（以預設的 `lock_ttl` 計算是 10 秒）之內結束：redis-py 的預設值在不同版本間並不相同，使用其中某些預設值時，指令可能會無限期等待。「快速入門」與「非同步 Redis 後端」中的用戶端用的就是這些預設值。
- **記憶體**。請在 idemptx 使用的 Redis 上使用 `maxmemory-policy noeviction`：其他策略在 Redis 達到 `maxmemory` 之後，都可能逐出鎖與快取的回應。設定 `maxmemory` 時請保留充裕的空間，並在記憶體用完之前及早發出警示：使用 `noeviction` 時，滿了的 Redis 會改為拒絕新的鎖與回應。
- **未經測試、不支援**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis 剖析器以及用戶端快取。後端的 `prefix` 中請勿使用 `{` 與 `}`。

Redis 會儲存回應的主體與標頭，其中可能包含 `Set-Cookie`，因此請限制對 Redis 的存取。[Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英文）有每一項的細節、這類用戶端的設定範例，以及 idemptx 需要的 ACL 權限；[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英文）估算需要預留的記憶體；[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英文）則有自訂儲存後端必須遵守的契約。

---

## 🔖 記憶體後端（僅供測試）

```python
from idemptx.backend import InMemoryBackend

backend = InMemoryBackend()

@app.post('/example')
@idempotent(storage_backend=backend)
async def create_something(request: Request):
    return {'ok': True}
```

> 注意：不適用於多行程或正式環境。

---

## 🔐 回應標頭

| 標頭 | 說明 |
|---|---|
| `Idempotency-Key` | 原樣回傳給用戶端 |
| `X-Idempotency-Signature` | 用於偵測衝突的請求雜湊（`validate_signature=False` 時不會加上） |
| `X-Idempotency-Status` | `"hit"`（從快取重播）或 `"new"` |

重播的回應帶有它儲存時的標頭，因此如果它是在關閉 `validate_signature` 之前儲存的，就可能帶有 `X-Idempotency-Signature`。

---

## ❗️限制

- **不是每次重試都會拿到第一次的回應**。預設不快取 5xx 回應；拋出的例外、`StreamingResponse` 與 `FileResponse` 則不論 `cache_status_codes` 怎麼設定，都絕不會被快取。如果沒有回應被快取，你必須為重試會重複該操作及其副作用做好準備。
- **沒有 `key_scope` 時，HTTP 方法、路徑與 `Idempotency-Key` 都相同的請求，不論由誰送出，都共用一個鎖與一份快取的回應**。請保持簽章檢查開啟（`validate_signature=True`，即預設值），並把每個表明請求者身分、或回應會隨之不同的標頭都列入 `signature_headers`：預設只有 `authorization` 與 `cookie`。
- **升級，或變更 `key_scope`，都可能改變儲存用鍵或簽章**。0.2.x 絕不能與之後的版本同時處理相同的請求：請依照[變更記錄中的升級步驟](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)進行。如果伺服器或中介軟體交給你的應用程式的標頭名稱不是全部小寫，從 0.4.1 之前的版本升級之前，請先閱讀[變更記錄中從 0.4.0 升級的說明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)。在端點上設定 `key_scope`、變更它回傳的內容或移除它之前，請先閱讀 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）。

其餘內容在 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文）。

### 鎖的已知限制

`Idempotency-Key` 並不會讓端點的副作用恰好只發生一次。鎖是一種租約：除非持有它的請求及時續期，否則它只存活 `lock_ttl`，而且在端點執行期間可能遺失（Redis 重新啟動、容錯移轉或逐出了它，或是行程或它的連線停滯）。這時，重試可能會再次執行端點，即使第一個請求仍在執行。如果某件事絕不能發生兩次（向信用卡請款、出貨），請同時在記錄這件事的系統中強制保證，例如在同一個資料庫交易中，對該操作的 ID 加上唯一限制。[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英文）列出了各種情況。

---

## 📄 授權條款

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
