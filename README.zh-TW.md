<!-- source: README.md sha256:5e4debba6082d9b5e2dd802f4b2a965d42be51085bf15c03d2839937fff5612a -->

[English](README.md) | **繁體中文** | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文件譯自英文版 [README.md](README.md)，兩者如有出入，以英文版為準。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Python versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> 精簡、後端可抽換的 FastAPI 冪等性（idempotency）裝飾器，專為支付及需要安全重試的 API 設計。

支援以 Redis 作為後端，提供去重、分散式鎖與回應快取。

---

## ✨ 功能特色

- ✅ 內建支援 `Idempotency-Key` 標頭
- 🔒 以 Redis 實作的鎖，防止重複執行
- ⚡️ 同步與非同步後端，自動偵測
- 🧠 請求簽章驗證（HTTP 方法 + 路徑 + 排序後的查詢參數 + 主體，預設再加上 `Authorization` 與 `Cookie` 標頭）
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

需要 Python 3.10 以上版本，並會安裝 redis-py `>=4.5.5,<9`。支援哪些 Redis 伺服器、哪些用戶端設定需要注意，請參閱 [Redis 相容性](#-redis-相容性)。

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

用戶端為每個操作在 `Idempotency-Key` 標頭中送出一個新的隨機值，例如 UUID v4，並在每次重試該操作時，以同一個鍵送出同一個請求。鍵為什麼不能是可預測的，請參閱「限制」中的「使用者之間的隔離」。

---

## 💡 範例

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) 是一個在 Docker Compose 中搭配 Redis 執行的付款 API，使用本文件為付款建議的設定。用 `docker compose up --build` 啟動它，再執行它的示範程式 `python3 client.py`：示範程式會重試一筆付款、把這筆付款的冪等鍵用於另一筆不同的付款、在一筆付款仍在處理時重試，並送出一筆沒有冪等鍵的付款，最後印出每個回應，以及每筆付款被扣款的次數。範例的 README 說明了每個回應與每項設定。

---

## 🚦 錯誤回應

`@idempotent` 以拋出例外的方式回報問題。`install_exception_handlers(app)` 會註冊一個處理器，以 IETF 草案 [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) 建議的狀態碼回應這些例外。如果沒有註冊，FastAPI 會把它們當成未處理的錯誤，用戶端會收到 `500 Internal Server Error`。

| 情況 | 例外 | 狀態碼 | 額外標頭 |
|---|---|---|---|
| 缺少 `Idempotency-Key` 標頭（且 `required=True`） | `MissingKeyException` | `400` | |
| 以不同的請求重複使用同一個鍵 | `ConflictRequestException` | `422` | |
| 這個鍵仍在由另一個請求處理中 | `RequestInProgressException` | `409` | `Retry-After: 1` |

回應主體採用 FastAPI 一貫的錯誤格式，例如 `{"detail": "Missing Idempotency-Key"}`。每個例外也都提供 `status_code`、`detail` 與 `headers`，你可以用它們自行組出回應。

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
)
```

這個範例依照 `idempotent()` 參數的順序列出所有選項。

- `key_ttl`（預設 `3600`，即 1 小時）：已完成的回應保留在快取中供重播的秒數。必須大於 0。請參閱[如何選擇 `key_ttl`](#如何選擇-key_ttl)。
- `wait_timeout`（預設 `0`）：當另一個請求持有同一個鍵的鎖時，最多等待這麼多秒（每 0.1 秒檢查一次）：該請求的快取回應一出現就立即重播；如果那個請求釋放了鍵卻沒有快取任何回應（它失敗了，或它的回應不會被快取），這個請求會接手這個鍵並執行端點。`0` 會立即以 `RequestInProgressException`（409）回應；等待結束時另一個請求仍持有鎖的話，也是如此。
- `validate_signature`（預設 `True`）：將請求的雜湊與該鍵所儲存的雜湊比對，兩者不同時拋出 `ConflictRequestException`（422）。雜湊涵蓋 HTTP 方法、路徑、依名稱排序的查詢參數、原始主體位元組，以及 `signature_headers` 列出的標頭。設為 `False` 時不計算雜湊，任何重複使用某個鍵的請求都會拿到快取的回應，不論是誰送出的。
- `signature_headers`（預設 `('authorization', 'cookie')`）：納入簽章的請求標頭（不分大小寫）。使用預設值時，其他使用者重複使用某個鍵，會得到 422，而不是第一個使用者的回應。縮減這個清單之前，請先閱讀下方「限制」中的「使用者之間的隔離」，並加入你的用戶端用來驗證身分的其他任何標頭。它必須是由名稱組成的序列，不能是單一字串。
- `cache_status_codes`（預設 `range(100, 500)`，也就是 5xx 以外的全部）：回應會被快取並重播的狀態碼。其他狀態碼的回應仍會回傳，但不會被快取，因此以同一個鍵重試時會再次執行端點。例如 `range(200, 300)` 只快取成功的回應，`range(100, 600)` 則全部快取。
- `lock_ttl`（預設 `30`）：端點執行期間，請求對其鍵所持有的鎖的存活時間，單位為秒（須大於 0）。只要請求仍在處理，鎖就會每 `lock_ttl / 3` 秒續期一次，所以端點的執行時間可以超過 `lock_ttl`；`lock_ttl` 只限制當掉或停滯的行程最多會讓這個鍵被封鎖多久。在那之後，以同一個鍵重試會再次執行端點。
- `on_cache_error`（預設 `'hold_lock'`）：端點回傳了要快取的回應，但無法確認回應已經儲存時（因為後端拋出例外，或請求在此期間被取消，請參閱下方「儲存失敗」），鎖要如何處理。`'hold_lock'` 會嘗試保留鎖直到 `lock_ttl` 到期，因此在這段期間內的重試會得到 `RequestInProgressException`（409），而不是再次執行端點。`'release_lock'` 會嘗試立即釋放鎖（fail-open：除非回應其實已經儲存，否則重試會再次執行端點）。兩者都只作用於這個請求仍持有的鎖。
- `required`（預設 `True`）：設為 `False` 時，沒有 `Idempotency-Key` 標頭的請求會照常執行端點，不加鎖也不快取，而不是拋出 `MissingKeyException`（400）。

### 如何選擇 `key_ttl`

重試只有在回應仍在快取中時，也就是第一個請求儲存回應後的 `key_ttl` 秒內，才會拿到已儲存的回應。之後才以同一個 `Idempotency-Key` 送出的請求，會被當成新請求，再次執行端點。請選擇比用戶端可能再次送出請求的時間更長的 `key_ttl`：

- 預設的 1 小時涵蓋用戶端的自動重試，以及短暫中斷後再次送出的請求，例如連線中斷了幾分鐘的用戶端所送出的請求。
- 對於絕不能執行兩次的操作，例如付款與訂單，請使用 24 小時，並依下方所示為它預留 Redis 記憶體。作為比較，Stripe 的 API v1 會在冪等鍵存在至少 24 小時後將其移除（[Idempotent requests](https://docs.stripe.com/api/idempotent_requests)），而 Powertools for AWS Lambda 的冪等性工具預設將記錄保留 1 小時（[Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)）。

`key_ttl` 是針對每個端點設定的，因此只有需要較長 `key_ttl` 的端點，才會為此多佔用記憶體：

```python
@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60)  # 24 hours
async def create_payment(request: Request):
    return {'status': 'paid'}
```

**記憶體用量**：Redis 會保存最近 `key_ttl` 秒內快取的每個回應，因此它們大約佔用：

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

只計算會儲存回應的請求：重播，以及不會被快取的回應（請參閱 `cache_status_codes`），都不佔用記憶體。如果流量有起伏，請計算最繁忙的一段長度為 `key_ttl` 的期間內快取的回應數，而不是把速率乘以 `key_ttl`。快取的回應所佔用的記憶體比它的主體多：idemptx 以 base64 編碼儲存主體，使主體變成原本的 4/3 倍大，並將它放在一筆包含狀態碼、標頭與請求簽章的 JSON 記錄中，而 Redis 還會為每個鍵加上自己的額外開銷。以 Redis 7.4 與 8.12 實測，主體在 4 KB 以內的回應佔用主體的 4/3 再加上最多約 1 KB，例如 2 KB 的 JSON 主體佔用 3.6 到 3.8 KB。更大的回應在此之外還會佔用更多記憶體，因為 Redis 的記憶體配置器（allocator）會把每個值向上取整到它的某個大小級別（size class）：6 KB 的主體佔用主體的 4/3 再加上 2.1 KB，64 KB 的主體則是再加上 10.8 KB。要查看你的回應佔用多少記憶體，請對 idemptx 儲存的幾個鍵（使用預設前綴時為 `idempotency:cache:{...}`）執行 `MEMORY USAGE`。

主體為 2 KB、每筆以 4 KB 計算時（1 KB = 1024 位元組，1 MB = 1024 KB，1 GB = 1024 MB）：

| 每秒快取的回應數 | `key_ttl=300`（5 分鐘） | `key_ttl=3600`（1 小時，預設） | `key_ttl=86400`（24 小時） |
|---|---|---|---|
| 1 | 1.2 MB | 14 MB | 338 MB |
| 10 | 12 MB | 141 MB | 3.3 GB |
| 100 | 117 MB | 1.4 GB | 33 GB |

鎖佔用的記憶體很少：每個處理中的請求一個小鍵。請在估算值之上為 Redis 保留充裕的空間，並避免它逐出 idemptx 的鍵：請參閱 [Redis 相容性](#-redis-相容性)中的「記憶體上限與逐出」。

> ⚠️ 0.3.0 的行為變更：0.2.x 預設將回應保留 300 秒，第一個候選版本 0.3.0rc1 也是如此。採用新的預設值後，在升級後一小時內，Redis 保存的快取回應最多會變成原本的 12 倍。請確保它有足夠的空間，或傳入 `key_ttl=300` 以維持舊的預設值。

### 鎖與並行

- 請求在執行端點之前，會先取得其鍵（HTTP 方法、路徑與 `Idempotency-Key`）的鎖，取得之後再檢查一次快取，因此若在此期間已有回應儲存，就會改為重播該回應。
- 鎖屬於取得它的那個請求：鎖已過期的請求，無法釋放或續期接手這個鍵的請求所持有的鎖，也絕不會覆寫那個請求儲存的回應。
- 如果發現鎖在端點開始之前就已過期，端點不會執行：請求會重播已儲存的回應，或在其 `wait_timeout` 結束之前重新取得這個鍵，否則以 `RequestInProgressException`（409）回應。一般 `def` 端點在取得工作執行緒時會再檢查一次，因為它可能等待過工作執行緒。
- 如果請求在端點回傳之後、回應儲存之前被取消，`on_cache_error` 會和儲存錯誤時一樣適用。執行中被取消的 `async def` 端點會被中斷，鎖也會被釋放，因此重試會再次執行它。一般 `def` 端點無法在其工作執行緒中被中斷：請求會持有鎖，直到端點回傳，接著在時限內嘗試儲存其回應（請參閱下方「儲存失敗」），之後才讓取消生效。只有回應確實儲存了，重試才會重播它；如果無法確認是否儲存，即適用 `on_cache_error`。
- 除了伺服器會取消請求一次（例如在它關閉時），包住請求的 anyio 取消範圍（cancel scope）也可能取消請求：以取消範圍實作的請求逾時中介軟體（middleware），或是 Starlette 的 `BaseHTTPMiddleware` 在其 `dispatch` 放棄 `call_next` 時（例如 `asyncio.wait_for(call_next(request), timeout)` 拋出 `TimeoutError`）。anyio 不會中斷在工作執行緒中執行的工作，`run_in_threadpool` 也不例外，但這項工作結束之後，`async def` 端點會在下一個會檢查取消的 `await` 被中斷。只有回傳了值的端點，其回應才會如上所述被儲存。等待整個應用程式結束的逾時中介軟體（以取消範圍實作的就是如此），要等請求處理完畢才會回應：對 `def` 端點而言，就是端點回傳、且請求已儲存其回應或放棄儲存之後。其他中介軟體何時回應，取決於它的實作方式。
- 在 uvicorn 下，用戶端斷線不會取消請求：端點會執行到結束，其回應也會被儲存，因此用戶端的重試在端點執行期間會得到 `409`，之後則會得到重播的回應。
- 鎖是一種租約（lease），並不保證端點的副作用恰好只發生一次：請參閱[鎖的已知限制](#鎖的已知限制)。

### 儲存失敗

以下說明儲存後端拋出例外時（例如無法連線到 Redis）會發生什麼事。拋出例外的呼叫仍可能已經生效：連線可能在 Redis 執行了指令之後、回覆送達之前中斷。因此 idemptx 把這類呼叫的結果視為未知，而不是失敗：

- 如果讀取快取或取得鎖失敗，例外會向上拋出（造成 `500`），端點不會執行。取得鎖失敗時，請求也會嘗試用自己的權杖釋放鎖，以防後端在錯誤發生前其實已經取得了鎖；這樣做無法釋放其他請求持有的鎖。
- 如果儲存回應失敗，錯誤會連同 traceback 記錄到日誌，用戶端仍會收到回應，並帶有 `X-Idempotency-Status: new`。回應是否已儲存無法確認：它可能已經儲存，那麼重試就會重播它。如果沒有儲存，在 `on_cache_error='hold_lock'`（預設）下，請求會嘗試保留鎖直到 `lock_ttl` 到期，因此在這段期間內的重試會得到 `RequestInProgressException`（409）；在那之後，以同一個鍵重試就會再次執行端點；若使用 `'release_lock'`（改為嘗試釋放鎖），則立即就會如此。保留或釋放都只作用於這個請求仍持有的鎖。
- 本來就不會被快取的回應（其狀態碼不在 `cache_status_codes` 內，或是串流或檔案回應）絕不會寫入後端，鎖也會照常釋放。無法序列化的回傳值（例如未通過 `response_model` 驗證）也一樣，它的錯誤會像端點本身的錯誤一樣向上拋出。
- 如果續期鎖失敗，錯誤會記錄到日誌，並重試續期。如果釋放鎖失敗，錯誤會記錄到日誌，回應照常回傳；仍被持有的鎖會在 `lock_ttl` 之後過期。
- 請求結束時，最多等待 5 秒處置鎖（釋放或保留）。如果請求在端點執行時被取消，它會先最多等待 5 秒序列化並儲存端點的回應，因此端點回傳之後總共最多等待 10 秒，不包括端點本身執行的時間。之後請求就不再等待，即使後端沒有因取消而停下也一樣，並視同儲存或處置失敗繼續進行；仍被持有的鎖會在 `lock_ttl` 之後過期。這些時限只在事件迴圈還能執行其他工作時成立。阻塞事件迴圈的程式碼，例如 `render` 執行很久的回應類別，會延後它們：在那段程式碼返回之前，請求無法停止等待，因此時間到了之後回應仍可能被儲存，鎖的處置也會延後同樣久。放棄等待並不會撤回已送出的寫入：它仍可能稍後完成，但絕不會覆寫其他請求儲存的回應。像 `RedisBackend` 這類同步後端的呼叫，如果到那時還沒開始，就不會再開始；已經開始的呼叫則會佔用它的工作執行緒直到回傳，仍計入每個事件迴圈 40 個工作執行緒的上限，因此在這麼多呼叫卡住的期間，其他後端呼叫（包括鎖的續期）都要等待工作執行緒。

### 日誌記錄

idemptx 以 `idemptx` logger 及其下層 logger（`idemptx.decorator`、...）的警告與錯誤，回報需要注意的情況，例如 `Lost idempotency lock ...`，或無法儲存的回應。如果你的應用程式沒有設定 logging，Python 會透過它的最後備用處理器（last-resort handler）輸出這些訊息：只有訊息本身，沒有時間、等級或 logger 名稱。uvicorn 預設的 logging 設定只涵蓋 uvicorn 自己的 logger。以下是最簡單的設定，請在應用程式啟動時執行：

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🔀 非同步 Redis 後端

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis 相容性

| 支援範圍 | CI 測試項目 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、最新的 5.x、6.x 與 7.x，以及版本範圍允許的最新版本 |
| Redis 伺服器 7.x、8.x | `redis:7-alpine` 與 `redis:8-alpine`，單機模式 |
| 後端 | `RedisBackend`（同步）與 `AsyncRedisBackend`（`redis.asyncio`） |
| 用戶端設定 | RESP2 與 RESP3（`protocol=2` / `3`），`decode_responses` 開啟或關閉 |

idemptx 會原封不動地使用你傳入的用戶端：絕不會變更它的協定、重試、逾時或連線池。以下說明這些設定對 idemptx 的意義。

- **為什麼是 4.5.5**：idemptx 在正常運作時就會取消執行中的 Redis 指令，例如請求結束時仍在等待回覆的鎖續期。在更早的 redis-py 版本中，取消非同步指令可能讓同一條連線上後續的指令讀到它的回覆，使某個請求拿到另一個請求的快取回應（4.2.0 到 4.4.3 以及 4.5.0 到 4.5.3，[CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) 與 [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)），或讓連線無法再使用（4.4.4 與 4.5.4，發生在下文所述的 `WATCH`/`MULTI` 備援方案上）。
- **Lua 腳本**：鎖的操作以 Lua 腳本執行（`EVALSHA`，以及在伺服器回應 `NOSCRIPT` 時使用 `SCRIPT LOAD`，例如在 `SCRIPT FLUSH` 或重新啟動之後）。只有完全不認得這些指令的伺服器才會改用備援方案：記錄一次警告，並改為執行等效的 `WATCH`/`MULTI`/`EXEC` 交易。拒絕這些指令的 ACL（`NOPERM`）不會被繞過：該操作會拋出例外。下方的「ACL 權限」列出 Redis 使用者需要的權限。
- **ACL 權限**：idemptx 只使用以其 `prefix`（預設為 `idempotency:`）開頭的鍵。它會執行 `GET`、`SET`、`DEL`、`PEXPIRE` 與 `EXISTS`，其中部分在它的 Lua 腳本內執行（Redis 也會依使用者的權限檢查腳本所執行的指令），並以 `EVALSHA` 與 `SCRIPT LOAD` 執行這些腳本。給 idemptx 使用的 Redis 使用者需要以下權限，不需要其他權限（請換成你自己的密碼，並在鍵模式中使用你的 `prefix`）：

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  在不支援 Lua 腳本的伺服器上，備援方案會執行 `WATCH`、`MULTI`、`EXEC` 與 `UNWATCH`，而不是腳本，因此需要以 `+watch +multi +exec +unwatch` 取代 `+evalsha +script|load`。這些是 idemptx 本身的指令。redis-py 建立連線不需要其他權限（`AUTH` 與 `HELLO` 不需要任何權限）。redis-py 5 以後的版本還會送出 `CLIENT SETINFO`，被拒絕時會忽略；此時 Redis 會把這次拒絕記錄在 `ACL LOG` 中，加上 `+client|setinfo` 即可避免。以 0 以外的資料庫、`client_name` 或 `health_check_interval` 建立的用戶端，還分別需要 `+select`、`+client|setname` 或 `+ping`。你的應用程式以同一個用戶端所做的其他任何操作，都需要各自的權限。

  缺少權限不一定會以錯誤回應的形式出現。沒有 `EVALSHA`（或在伺服器沒有載入任何腳本時，例如重新啟動之後，沒有 `SCRIPT LOAD`）時，請求會取得鎖，但既無法續期也無法釋放它：請求會在端點執行之前以 `500` 失敗，以同一個鍵重試會得到 `409`，直到 `lock_ttl` 到期，之後又會得到 `500`。沒有 `DEL` 時，回應會照常儲存與重播，但每次儲存都會將一筆錯誤記錄到日誌（`Could not confirm storing the response ...`），而它的鎖會一直留到 `lock_ttl` 到期。
- **不支援 `HELLO` 的伺服器與代理**：redis-py 8 預設使用 RESP3，每條連線一開始都會送出 `HELLO`。Redis 6 以前的版本，以及部分代理和與 Redis 相容的服務不支援它：這時 redis-py 8.2 會發出警告並退回使用 RESP2，但 8.0 與 8.1 會以 `unknown command 'HELLO'` 失敗，而 8.1 正是 pip 在 Python 3.10 上會安裝的版本（8.2 需要 Python 3.11）。面對這類伺服器，請以 `protocol=2` 建立用戶端：`redis.Redis(host='localhost', port=6379, protocol=2)`（redis-py 5 以上）。
- **redis-py 8 的連線數上限**：redis-py 8 的用戶端最多開啟 100 條連線（`max_connections`；更早的版本沒有上限），需要再多一條連線的指令會立即以 `MaxConnectionsError` 失敗，這對 idemptx 來說是儲存失敗（請參閱「儲存失敗」）。`AsyncRedisBackend` 不限制同時使用該用戶端的請求數量（`RedisBackend` 在每個事件迴圈中最多以 40 個工作執行緒執行其呼叫）。如果單一用戶端上可能同時有超過 100 個指令在執行（包括你的應用程式自己的指令），請調高 `max_connections`，或使用 `BlockingConnectionPool`，讓多出來的指令等待連線，並設定 `timeout`，以免它們無限期等待：

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

- **重試與逾時**取決於 redis-py 的版本以及用戶端的建立方式（同步與非同步皆然；逾時指的是 `socket_connect_timeout` 與 `socket_timeout`）：

  | redis-py | 重試次數，`Redis(...)` | 重試次數，`Redis.from_url(...)` | 連線與讀取逾時 |
  |---|---|---|---|
  | 4.5.5–5.x | 無（`retry_on_timeout=True` 時為 1 次） | 無 | 無（無限期等待） |
  | 6.x、7.x | 3 | 無 | 無（無限期等待） |
  | 8.x | 10 | 無 | 5 秒 |

  請求每 `lock_ttl / 3` 秒續期一次鎖（預設 `lock_ttl=30` 時為 10 秒）。請選擇適當的 `socket_timeout`，讓一個指令連同所有重試都能遠在這段時間內結束：否則停滯的連線可能拖住續期，直到鎖過期，之後以同一個鍵重試就會第二次執行端點。重試也會讓對無法連線的 Redis 的呼叫拖得更久才失敗，而 `wait_timeout` 不會提前中止呼叫。與其依賴在不同版本間會改變的預設值，不如自行在用戶端上設定 `retry` 與 `socket_timeout`。

  Redis 重新啟動或容錯移轉時，重試同樣重要：此時用戶端連線池中的連線都會被關閉，若沒有重試，每條連線上的第一個指令都可能以 `ConnectionError` 失敗。對 idemptx 而言，這屬於儲存失敗（請參閱「儲存失敗」）：請求會在端點執行之前得到 `500`，因此不會有任何東西執行兩次，但在連線被替換之前，每個行程都會以 `500` 回應幾個請求。在測試中，redis-py 4.5.5、4.6 與 5.3 的非同步用戶端（5.3 只在以 `Redis(...)` 建立時），以及 redis-py 8.1 的 `redis.asyncio.Redis.from_url(...)` 都發生了這種情況；同步用戶端則會自行重新連線。針對 `ConnectionError` 與 `TimeoutError` 進行重試，在測試過的每個 redis-py 版本上都避免了這個問題，例如重試兩次，間隔 20 到 100 毫秒：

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

  非同步用戶端需要 `redis.asyncio.retry` 的 `Retry`，同步用戶端則需要 `redis.retry` 的 `Retry`，而 `Redis.from_url(...)` 接受相同的參數。請保留 `retry_on_error`：在 redis-py 4.x 上，只設定 `retry` 無法避免這個失敗。也請設定 `socket_connect_timeout`：否則 redis-py 8 最多會等待 5 秒來建立連線。

  重試會讓失敗的指令花更久的時間，而逾時設定並不限制總時間：每個逾時只作用於其中一個步驟。重試會重新連線，這最多需要 `socket_connect_timeout` 來連線，再加上 redis-py 為建立連線而送出的每個指令（例如 `HELLO`、`CLIENT SETINFO`、`CLIENT MAINT_NOTIFICATIONS` 或 `SELECT`，視 redis-py 版本與用戶端設定而定）各最多 `socket_timeout`，之後指令本身又會再等待最多 `socket_timeout`。在以上述設定、搭配一個永遠不回覆該指令的伺服器所做的測試中（同步與非同步用戶端的結果相同），若伺服器立即回覆建立連線的指令，該指令在測試過的每個 redis-py 版本（4.5.5、4.6、5.3、6.4、7.4、8.1 與 8.2）上都在 3.1 秒後失敗。若伺服器在 0.9 秒後才回覆每個建立連線的指令，該指令在 redis-py 4.5.5 與 4.6 上於 3.1 秒後失敗，在 5.3、6.4 與 7.4 上於 8.5 秒後失敗，在 8.1 與 8.2 上於 14 秒後失敗（使用 `db=1` 而非預設的 `db=0` 時為 16.7 秒）：這比預設 `lock_ttl=30` 時兩次鎖續期之間的 10 秒還長。redis-py 8.1 與 8.2 預設還會送出 `CLIENT MAINT_NOTIFICATIONS ON`，並等待它的回覆，即使 Redis 7.4 與 8.12 對它回覆的是錯誤；在用戶端關閉維護通知（maintenance notifications），或伺服器立即送出該錯誤時，該指令於 11.3 秒後失敗（`db=1` 時為 14 秒）。請以你自己的用戶端、網路與 Redis 量測失敗的指令要花多久，並選擇逾時、重試次數與 `lock_ttl`，讓它遠在 `lock_ttl / 3` 之內結束，如上方所述。
- **記憶體上限與逐出**：idemptx 儲存的每個鍵都有 TTL（快取的回應是 `key_ttl`，鎖是 `lock_ttl`），因此一旦 Redis 達到 `maxmemory`，除了 `noeviction` 以外的任何 `maxmemory-policy` 都可能逐出它們，`volatile-*` 策略也不例外。回應被逐出後，重試會再次執行端點。鎖被逐出後，重試會在第一個請求仍在執行端點時執行端點；如果第一個請求的端點在下一次續期時仍在執行，第一個請求會記錄 `Lost idempotency lock ...`。在將 Redis 7.4 與 8.12 填滿超過 `maxmemory` 的測試中，每一種會逐出鍵的策略都逐出了已儲存的回應，而除了 `allkeys-lfu` 與 `volatile-lfu` 之外，也都逐出了端點正在執行的請求的鎖，使得重試第二次執行了端點。

  使用 `noeviction` 時，Redis 會保留每個鍵，改為拒絕可能使用更多記憶體的指令。它會回覆 `OOM command not allowed when used memory > 'maxmemory'`，redis-py 會將其拋出為 `OutOfMemoryError`，也就是一種 `ResponseError`（redis-py 4.5.5 拋出的是一般的 `ResponseError`）：

  - 需要取得鎖的請求會以 `500` 失敗，不會執行端點。對仍持有鎖的請求所做的重試也是如此：Redis 同樣會拒絕它的 `SET NX`，因此它得到的是 `500` 而不是 `409`。
  - 已儲存的回應仍會重播。
  - 端點已在執行的請求會保有它的鎖（續期仍然有效），但儲存它的回應會失敗。這屬於儲存失敗（請參閱上方「儲存失敗」）：用戶端仍會收到回應，錯誤會被記錄到日誌（`Could not confirm storing the response ...`），並套用 `on_cache_error`，因此在鎖過期、且 Redis 再次有空間之後才到達的重試，會再次執行端點。

  因此，請在 idemptx 使用的 Redis 上使用 `maxmemory-policy noeviction`，最好是 idemptx 專用的 Redis：這個策略套用於整個伺服器，因此無法與依賴逐出的快取共用同一個伺服器。設定 `maxmemory` 時，請在[如何選擇 `key_ttl`](#如何選擇-key_ttl) 的估算值之上保留充裕的空間，並在 `used_memory`（見 `INFO memory`）達到它之前及早發出警示；`evicted_keys`（見 `INFO stats`）必須維持為 0。Redis 預設使用 `noeviction`，但設定為快取用途的伺服器可能不是，而 Amazon ElastiCache 的預設參數群組使用 `volatile-lru`（[Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)）：請檢查 `CONFIG GET maxmemory-policy`，或你所用服務的設定。
- **未經測試、不支援**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis 剖析器以及用戶端快取。特別是在 Redis Cluster 上，`WATCH`/`MULTI` 備援方案無法運作，而且鎖的腳本需要一個請求的快取項目與鎖位於同一個雜湊槽（slot）：為此，鍵會把冪等鍵放在 `{...}` 雜湊標籤（hash tag）中，而包含 `{` 或 `}` 的 `prefix` 會破壞這一點。`prefix` 中請勿使用大括號。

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

- **Request 參數**：端點需要一個型別註記為 `Request` 的參數，名稱不拘。`async def` 與一般 `def` 端點都支援（一般函式和在 FastAPI 中一樣，在執行緒池中執行）。
- **回傳值**：你回傳的 `Response` 會原樣快取。其他任何值（dict、list、Pydantic 模型）會由裝飾器以 FastAPI 的方式序列化，使用路由的 `response_model`（及其 `response_model_include` / `exclude` / `by_alias` / `exclude_*` 選項）、`response_class` 與 `status_code`。由端點（`response: Response`）或其相依項目在 FastAPI 的暫時 `Response` 上設定的狀態碼、標頭與 cookie，會完全依照 FastAPI 的方式套用，而且在那裡設定的 5xx 不會被快取。為了在端點沒有宣告那個回應時也能取得它，裝飾器會在 FastAPI 檢查的函式簽章中加入一個隱藏的僅限關鍵字參數（`_idemptx_response`，如果端點已經有同名的參數，則加上數字後綴）；它不會出現在 OpenAPI schema 中。和 FastAPI 一樣，當端點自己回傳 `Response` 時，對那個暫時回應所做的變更會被忽略。被裝飾的函式一律是協程函式（coroutine function），端點是一般 `def` 時也一樣，因此直接呼叫它會回傳一個協程。await 這個協程會得到 `Response`；如果在被裝飾的函式自己的路由之外呼叫它，端點回傳的值若不是 `Response`，會以一般 JSON 輸出。例外是 `required=False` 且請求沒有 `Idempotency-Key` 的情況：此時端點會在不加鎖也不快取的情況下執行（請參閱 `required`），而 await 得到的是端點自己的回傳值，原封不動，例如一個 `dict`。
- **重播的內容**：完全相同的主體位元組、狀態碼與標頭，並保持原本的順序（包括重複的標頭，例如多個 `Set-Cookie`）。只有 `Content-Length` 不會儲存：它會根據主體重新計算，並排在儲存的標頭之後。`StreamingResponse` 與 `FileResponse` 絕不會被快取：它們會直接傳遞，每個端點會記錄一次警告，因此重試會再次執行端點。拋出的例外（例如 `HTTPException`）也不會被快取。
- **狀態碼**：預設不快取 5xx 回應，因此重試會再次執行。請用 `cache_status_codes` 選擇要快取哪些回應，例如 `cache_status_codes=range(200, 300)`，或用 `range(100, 600)` 快取全部。在回應沒有被快取、或端點拋出例外之後，重試會再次執行端點，因此會重複第一次嘗試在失敗前已經做過的事，例如一筆確認訊息遺失的扣款：若執行這類變更的服務支援冪等鍵，請把 `Idempotency-Key` 傳給它，或在記錄這項變更的地方去除重複。
- **請求簽章**：HTTP 方法、路徑、查詢參數（依名稱排序）、原始主體，以及 `signature_headers` 列出的標頭（預設：`('authorization', 'cookie')`）。其他標頭（`User-Agent`、追蹤 ID 等）在重試之間可能改變。設定 `validate_signature=False` 時不計算簽章，新的回應也不會帶有 `X-Idempotency-Signature`。
- **使用者之間的隔離**：快取鍵只由 HTTP 方法、路徑與 `Idempotency-Key` 組成，並不包含使用者。兩個使用者送出相同的鍵時，防止某個使用者拿到另一個使用者的快取回應（包括主體與 `Set-Cookie`，皆原樣重播）的機制是簽章檢查，而它只有在憑證位於 `signature_headers` 中時才有效：
  - `Cookie` 列在預設值中，讓基於 cookie 的工作階段（session）和 `Authorization` 一樣受到隔離：其他使用者重複使用該鍵時，會得到 `ConflictRequestException`（搭配 `install_exception_handlers` 時為 422），而不是第一個使用者的回應。
  - 代價是：`Cookie` 標頭有變動的重試（例如第一個回應設定了新的 cookie，或某個追蹤 cookie 改變了）也會得到 `ConflictRequestException`（422）。你可以縮減這個清單，例如 `signature_headers=('authorization',)`，但這樣你就必須確保 `Idempotency-Key` 絕不會在使用者之間共用（例如由用戶端產生隨機的鍵，且不重複使用）。
  - `Authorization` 也有同樣的代價：用戶端若在同一個請求的兩次嘗試之間更新了存取權杖（access token），例如 OAuth 與 JWT 用戶端在權杖過期時就會這麼做，重試就會帶著另一個 `Authorization` 標頭送出，這個重試同樣會得到 `ConflictRequestException`（422），即使它來自同一個使用者。要避免這種情況，請在權杖仍有效時，以同一個權杖送出同一個請求的每一次嘗試，例如在第一次嘗試之前就更新即將過期的權杖，而不是在兩次嘗試之間更新。把 `authorization` 從 `signature_headers` 中拿掉也能避免，但這樣就和 `Cookie` 的情況一樣，你必須確保 `Idempotency-Key` 絕不會在使用者之間共用。
  - 如果用戶端以其他標頭驗證身分（API 金鑰、租戶標頭等），請把它加入 `signature_headers`。空的清單或 `validate_signature=False` 完全不提供任何隔離。
  - 用戶端應為每個操作產生一個隨機、無法預測的鍵，例如 UUID v4。可以預測的鍵（例如訂單編號）也可能被另一個用戶端以相同的 HTTP 方法與路徑使用。使用預設的 `wait_timeout=0` 時，在兩個使用相同鍵的請求中，第二個請求在第一個請求執行期間會得到 `409`。第一個請求的回應儲存後，在它過期（`key_ttl`）之前，若兩者的簽章不同且啟用了簽章驗證（`validate_signature`，預設啟用），第二個請求便會得到 `422`；否則會向它重播第一個請求已儲存的回應。無論哪種情況，第二個請求都不會執行。因此，搶先使用這個鍵的另一個用戶端會讓原本要使用這個鍵的請求無法執行，而較晚使用這個鍵的用戶端，若簽章相同，則可能收到該請求的回應，就和鍵在使用者之間共用時一樣。
  - 不依賴簽章的完整隔離，需要讓快取鍵以使用者或租戶為範圍，這已規劃為另一項獨立的功能。
- **從 0.2.x 升級**：0.3.0 不會讀取 0.2.x 儲存的回應與鎖，因此兩者絕不能同時處理相同的請求。請依照[變更記錄中的升級步驟](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)進行。

### 鎖的已知限制

鎖是一種租約：除非持有它的請求及時續期，否則它只存活 `lock_ttl`。idemptx 只在請求的租約有效時才啟動端點，但租約無法讓端點的副作用恰好只發生一次。如果某件事絕不能發生兩次（向信用卡請款、出貨），請同時在儲存該副作用的系統中強制保證，例如在同一個資料庫交易中對冪等鍵設定唯一約束，或使用由該系統檢查的 fencing token。

- **鎖遺失時，第二個請求就能執行**。如果鎖在端點執行期間消失，以同一個鍵重試會在同一時間再次執行端點。以下情況會發生這種事：Redis 遺失了鎖（未啟用持久化而重新啟動、容錯移轉到尚未收到該鎖的副本、在 `maxmemory` 下被逐出）、Redis 無法連線的時間超過鎖的剩餘存活時間、有其他東西刪除了鎖，或行程停滯（長時間暫停、事件迴圈被阻塞、Redis 連線停滯）過久而來不及續期租約。idemptx 會記錄遺失的鎖（`Lost idempotency lock ...`），而遺失鎖的請求，在另一個請求持有鎖或已儲存回應時，不會儲存自己的回應。若要避免 Redis 逐出鎖，請參閱 [Redis 相容性](#-redis-相容性)中的「記憶體上限與逐出」。
- **端點開始前的最後一次檢查只在本地進行**。請求在啟動端點之前，會向後端確認它的鎖。一般 `def` 端點若之後還要等待工作執行緒，在取得執行緒時會再檢查一次，但只依據請求自己所知道的資訊：它最後一次續期成功的時間，以及是否有某次續期發現鎖已不存在。在這之間從 Redis 刪除的鎖，在那裡不會被察覺。
- **`wait_timeout=0`（預設）絕不會第二次取得同一個鍵**。如果租約在端點開始前就遺失，請求會重播已儲存的回應，或回應 `409`。`wait_timeout` 只限制一個請求等待另一個請求的時間上限；它不會提前中止後端呼叫（請參閱 [Redis 相容性](#-redis-相容性)中的「重試與逾時」）。
- **回覆遺失時，結果無法得知**。拋出例外、或回報沒有做任何變更的快取寫入或釋放，並不能證明什麼都沒有改變：回覆遺失的那個指令，可能已經儲存了回應，或釋放了鎖。請求結束時釋放或保留鎖是盡力而為，請求最多等待 5 秒。
- **`key_ttl` 從最後一次成功寫入起算**。如果 Redis 用戶端重試一個回覆遺失的快取寫入，而這次重試在第一次嘗試所儲存的回應過期之後才到達 Redis，它會再次儲存回應，並維持完整的 `key_ttl`，除非屆時有另一個請求持有這個鍵或已儲存回應。只要有一次重試因為用戶端的重試與退避或行程停滯，延遲超過 `key_ttl` 的剩餘時間，就會發生這種情況，因此任何 `key_ttl` 都可能發生，包括預設的 3600 秒：idemptx 不限制快取寫入所花的時間。
- **自訂後端**必須遵守 `idemptx.backend.base`（[原始碼](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)）中的鎖契約：以原子操作比對擁有者權杖，並且在同一個權杖已持有鎖時，讓 `acquire_lock` 回傳 `True`，且不延長鎖的期限。否則，`acquire_lock` 指令因回覆遺失而被重試的請求，會因為自己的鎖而得到 `409`。

---

## 📄 授權條款

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
