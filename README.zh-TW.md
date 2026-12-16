<!-- source: README.md sha256:99a3327da256cacaf1d00981b993e1ff63156f43c1f6f01b82809d2416695571 -->

[English](README.md) | **繁體中文** | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文件譯自英文版 [README.md](README.md)，兩者如有出入，以英文版為準。深入說明的文件（`docs/`）只有英文版。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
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
- 👥 可選的 `key_scope`，讓不同使用者或租戶的鍵彼此分開
- 🤝 可選的 `@coalesce`，讓沒有 `Idempotency-Key`、並行且相同的 `GET` 請求共用端點的同一次執行，在每個工作行程之內，或透過能執行 Lua 腳本的 Redis 跨工作行程與 pod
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
| 以簽章不同的請求重複使用同一個鍵（且 `validate_signature=True`） | `ConflictRequestException` | `422` | |
| 這個鍵仍在由另一個請求處理中 | `RequestInProgressException` | `409` | `Retry-After: 1` |

回應主體採用 FastAPI 一貫的錯誤格式，例如 `{"detail": "Missing Idempotency-Key"}`。每個例外也都提供 `status_code`、`detail` 與 `headers`，你可以用它們自行組出回應。

`key_scope` 拋出的 `HTTPException` 會原樣送達用戶端。它拋出的其他任何例外，或它回傳的值不是有效的範圍（不是空白、且能以 UTF-8 編碼的字串）時，請求會以 `RuntimeError` 失敗；無論是否安裝了處理器，結果都是 `500`：請參閱[以 `key_scope` 依使用者或租戶隔離鍵](#以-key_scope-依使用者或租戶隔離鍵)。

請求比對的對象是其鍵所儲存的回應，因此帶有該鍵的第一個請求仍在執行時，送來的另一個不同請求會得到 `409`（若設定了 `wait_timeout` 則會等待），而不是 `422`。第一個回應儲存之後，它才會得到 `422`；如果那個回應不會被快取（請參閱 `cache_status_codes`），它則會被當成新的請求執行。

> ⚠️ 0.3.0 的行為變更：以不同的請求重複使用鍵，會得到 **422**。0.2.x 沒有提供處理器，而本專案自己的測試把這種情況對應為 409。若要維持 409，請為 `ConflictRequestException` 註冊你自己的處理器。

你自己為其中某個例外註冊的處理器，優先於 `install_exception_handlers` 註冊的處理器。為它們的基底類別 `IdempotencyException` 註冊的處理器，只有在呼叫 `install_exception_handlers(app)` 之後註冊時才會優先：若在之前註冊，它會被取代。若要更改 `Retry-After` 的值，請設定 `RequestInProgressException.default_retry_after`（單位為秒）。

---

## 🔧 進階用法

請參閱 [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英文）。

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

這個範例依照 `idempotent()` 參數的順序列出所有選項。最後一個選項 `key_scope` 只能以名稱傳入；`user_scope` 代表一個函式，例如[以 `key_scope` 依使用者或租戶隔離鍵](#以-key_scope-依使用者或租戶隔離鍵)中的那個。

### 如何選擇 `key_ttl`

請參閱 [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英文）。

重試只有在回應仍在快取中時，也就是第一個請求儲存回應後的 `key_ttl` 秒內，才會拿到已儲存的回應。之後才以同一個 `Idempotency-Key` 送出的請求，會被當成新請求，再次執行端點。請選擇比用戶端可能再次送出請求的時間更長的 `key_ttl`：

- 預設的 1 小時涵蓋用戶端的自動重試，以及短暫中斷後再次送出的請求，例如連線中斷了幾分鐘的用戶端所送出的請求。
- 對於絕不能執行兩次的操作，例如付款與訂單，請使用 24 小時，並依下方所示為它預留 Redis 記憶體。作為比較，Stripe 的 API v1 會在冪等鍵存在至少 24 小時後將其移除（[Idempotent requests](https://docs.stripe.com/api/idempotent_requests)），而 Powertools for AWS Lambda 的冪等性工具預設將記錄保留 1 小時（[Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)）。

**記憶體用量**：Redis 會保存最近 `key_ttl` 秒內快取的每個回應，因此它們大約佔用：

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

### 以 `key_scope` 依使用者或租戶隔離鍵

請參閱 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英文）。

需要注意的事項：

- **重播時不會執行端點**，所以端點主體中的檢查也不會執行。請在相依項目或中介軟體中對每個請求進行身分驗證與授權，它們在重播時也會執行。否則，權限在此之後被縮減的請求，例如帶著已不能再付款的權杖、且 `signature_headers=()` 的請求，仍會收到為它的範圍儲存的回應。
- **使用已驗證且穩定的身分**。範圍決定了請求能收到誰的回應。請從你的身分驗證所驗證過的資訊推導出範圍，絕不要用用戶端可以任意設定的標頭或參數（租戶標頭在你的應用程式確認使用者屬於該租戶之後就可以使用）。不要使用權杖、電子郵件地址或顯示名稱，它們會改變或可能被重複使用：請使用穩定、絕不會分配給其他人的 ID。
- **寧可失敗，也不要共用**。請求沒有身分時，請拋出例外。不要把 `None` 或空的 ID 格式化進字串（`f'user-v1:{None}'` 是有效的範圍，而且每個這樣的請求都相同），也不要退回到共用的值，例如 `'anonymous'`。

**搭配 `key_scope` 的 `signature_headers`**：在同一個範圍內，簽章檢查仍然適用，所以除非你有理由更改，請保留預設值 `('authorization', 'cookie')`。使用預設值時，以更新後的存取權杖送出的重試會得到 `422`，和沒有 `key_scope` 時一樣。如果範圍是已驗證身分的使用者，你可以把 `authorization` 拿掉，即 `signature_headers=('cookie',)`，讓這樣的重試改為拿到已儲存的回應，但前提是回應可以交給該使用者的每一個權杖與工作階段：重試收到的回應與儲存時完全相同，包括主體與 `Set-Cookie` 標頭，因此權限較少的工作階段，或另一台裝置上的工作階段，會收到第一個工作階段拿到的內容。只有在相同的條件下才把 `cookie` 拿掉，並保留你的回應所依賴的其他任何標頭。

**啟用、變更或停用 `key_scope`**：從 0.3.x 或 0.4.0 升級到 0.4.1，且不設定 `key_scope`、也不變更其他選項時，標頭名稱全為小寫的請求會保留它們的儲存用鍵與簽章：已升級與未升級的行程對這類請求共用鎖與已儲存的回應，所以你可以逐一升級它們。在 0.4.1 之前，idemptx 只以小寫名稱尋找 `Idempotency-Key` 與 `signature_headers` 中的標頭：如果伺服器或中介軟體交給你的應用程式的名稱有其他大小寫，請在升級之前先閱讀[變更記錄中從 0.4.0 升級的說明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)。從 0.2.x 升級則不同：0.3.0 及之後的版本不會讀取 0.2.x 儲存的回應與鎖，所以請在部署之前依照[變更記錄中的升級步驟](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)進行。在端點上設定 `key_scope`、變更它的回傳值或移除它，都會改變該端點請求的鍵：在變更之前送出的嘗試，與在變更之後送出的重試，不再共用鎖或已儲存的回應，所以重試會再次執行端點，即使第一次嘗試仍在執行也一樣。idemptx 絕不會以兩個鍵查找同一個請求（不做雙重讀取）：它無法以原子方式同時檢查兩者，而且沒有範圍的已儲存回應並沒有記錄它屬於誰。等待 `lock_ttl` 或 `key_ttl` 過去，也無法讓這個變更變得安全：請求在執行期間會一直持有它的鎖，而用戶端可能在超過 `key_ttl` 之後才重試。因此：

- 同時變更服務該端點的每一個行程，或安排請求的路由，讓同一個操作的所有嘗試都到達設定相同的行程：設定不同的行程看不到彼此的鎖。
- 在該端點沒有請求正在處理時進行變更，或在用戶端可能重試的期間內，持續把變更之前開始的操作的請求送往使用舊設定的行程。
- 如[鎖的已知限制](#鎖的已知限制)所述，在記錄該副作用的系統中也要防止不能發生兩次的事，讓再次執行端點的重試無法重複它的副作用：在同一個資料庫交易中記錄該操作的唯一 ID，或把該操作的 ID 交給支援冪等鍵的支付服務供應商。只有在服務供應商以和你的範圍相同的身分把鍵分開時，例如每個租戶都有自己的服務供應商帳戶，才把 `Idempotency-Key` 原樣傳給它：透過多個租戶共用的帳戶，送出相同鍵的兩個租戶會拿到同一個操作的結果。否則，請傳遞一個在租戶之間、操作之間都不同，且每次嘗試都相同的 ID，例如 `json.dumps([tenant_id, idempotency_key])`，或用戶端每次嘗試都會送出的訂單 ID。
- 變更之前開始的操作沿用它們原本的下游 ID：如果你傳給服務供應商的值會隨設定改變，那麼不論是啟用 `key_scope` 還是再次停用它，這些操作的重試都要繼續使用先前的 ID。

### 鎖與並行

請參閱 [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)（英文）。

### 儲存失敗

請參閱 [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures)（英文）。

### 日誌記錄

請參閱 [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging)（英文）。

---

## 🤝 合併沒有 Idempotency-Key 的並行請求

請參閱 [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英文）。

### 它做什麼、不做什麼

請參閱 [What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)（英文）。

`@coalesce()` 讓沒有 `Idempotency-Key`、並行且相同的 `GET` 與 `HEAD` 請求共用端點的同一次執行：其中一個請求執行端點時，鍵相同的其他請求會等待，並各自拿到那個請求的回應的副本，而不是再次執行端點。當許多用戶端同時要求同樣的東西時，它對執行起來緩慢或昂貴的端點有幫助，例如報表，或對另一個服務的呼叫。它需要主動啟用，並以路由為單位。

- **它不是冪等性**。不會快取任何東西：在回應分發出去之後才到達的請求，會再次執行端點。它無法防止寫入（例如付款）發生兩次；這種情況請使用 `@idempotent`。
- **它是盡力而為**。當回應無法共用、端點拋出例外、請求的 `wait_timeout` 用完，或已經有 `max_in_flight` 個鍵正在合併（coalesce）時，請求會自己執行端點。`@coalesce` 絕不會以它自己的錯誤回應。
- **請求在每個事件迴圈之內合併**，通常也就是在每個工作行程之內：到達另一個工作行程的請求，會在那裡執行端點。使用 Redis 的 `storage_backend`、而且它的伺服器能執行 Lua 腳本時，請求也會跨工作行程與 pod 合併：請參閱[跨工作行程與 pod](#跨工作行程與-pod)。

- <a name="範例"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)（英文）

### 哪些請求算是相同的

請參閱 [Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)（英文）。

**`ignore_headers`** 把標頭排除在鍵之外，例如每個請求都不同、會讓任何兩個請求都無法合併的追蹤標頭：`traceparent`、`tracestate`、`baggage`、`x-request-id`、`x-amzn-trace-id`、`cf-ray`、`x-cloud-trace-context`、`sentry-trace`。只排除你的回應不依賴的標頭。`authorization`、`proxy-authorization`、`cookie`、`host` 與 `x-api-key` 無法排除（套用裝飾器時拋出 `ValueError`）。

**`key_scope`** 接收一個函式，它的契約與 `@idempotent(key_scope=...)` 相同，說明見[以 `key_scope` 依使用者或租戶隔離鍵](#以-key_scope-依使用者或租戶隔離鍵)：範圍不同的請求絕不會共用回應。範圍只劃分請求，並不授權請求。請在相依項目中驗證身分與授權，並讓 `key_scope` 讀取該相依項目驗證過的身分。每個可以被合併的請求都會在 `key_func` 之後呼叫它一次；它拋出的 `HTTPException` 會原樣送達用戶端，而它拋出的其他任何例外，或它回傳的任何不是有效範圍的值，都會讓請求以 `500` 失敗，和 `@idempotent` 一樣。使用範圍時，標頭仍然留在鍵中：同一個租戶中憑證不同的使用者，仍然不會共用回應。

**`key_func`** 接收一個以 `Request` 為參數的函式，和 `key_scope` 一樣可以是同步或非同步的，它的結果在鍵中代替原始查詢字串，例如排序過、並去掉 `utm_source` 這類追蹤參數的查詢參數。它只取代查詢字串，不取代其他任何東西：HTTP 方法、路徑、標頭、範圍與主體都留在鍵中。如果它回傳 `None`，請求會自己執行端點。它必須回傳一個不是空白、以 UTF-8 編碼後最多 4,096 位元組的字串，或回傳 `None`；它的錯誤和 `key_scope` 的錯誤以相同方式處理。如果憑證透過查詢字串傳遞（`?api_key=...`），結果必須保留它們。

**`public=True`** 宣告回應不取決於請求者是誰：鍵只包含 `Host`、`Accept`、`Accept-Encoding` 與 `Accept-Language` 標頭，因此來自不同使用者、憑證不同的請求也會共用回應。它附帶兩項保護：`3xx` 回應（它的 `Location` 可能因使用者而異）與帶有 `Cache-Control: private` 的回應（每個端點記錄一次警告）絕不會被共用。它不能與 `key_scope` 同時使用，也不能與非空的 `ignore_headers` 同時使用（`TypeError`）。只把它用於對每個人都相同的回應，例如公開的目錄。

**不在標頭中的身分**。用戶端憑證（client certificate，mTLS）、用戶端的位址、由代理加入而你以 `ignore_headers` 排除的身分標頭，或是查詢字串中被 `key_func` 去掉的權杖：只在這些地方不同的請求，鍵是相同的，並會共用回應。請以 `key_scope` 把這類身分放進範圍。idemptx 無法得知應用程式識別其用戶端的每一種方式。在各方面都相同的匿名請求會被合併，這是預期中的行為。

- <a name="哪些回應會被共用"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)（英文）
- <a name="等待截止時間與取消"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)（英文）
- <a name="搭配-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)（英文）

### 新鮮度與適用範圍

請參閱 [Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)（英文）。

一組請求會在它那次執行的回應分發出去時關閉：從那時起到達的請求會開始一次新的執行。因此，回應最多只落後一次端點執行。在相同的請求執行期間到達的請求，會拿到那個請求的回應，即使在這之間發生了寫入：這正是合併的意義。若要讀取用戶端剛寫入的內容，請送出不會被合併的請求，例如讓 `key_func` 對它回傳 `None`。

沒有 Redis 的 `storage_backend`，或它的伺服器不執行 Lua 腳本時，請求以事件迴圈為單位合併。有多個工作行程時，每個工作行程會為到達它的每一組並行請求各執行一次端點。

使用能執行 Lua 腳本的 Redis 時，分散在多個行程中的一組請求，會在其中任何一個請求拿到回應之前，在 Redis 中以單一腳本關閉：從那時起到達的請求，不論在哪個行程，都會開始一次新的執行。這次執行要等到關閉之後、分發完回應，才把回應發布到 Redis，保留 2 秒，而且只在有其他行程的請求於它關閉之前加入時才發布：只有這些請求會拿到它。如果關閉這次執行失敗，或總共花費超過 100 ms（包含它的每一次往返，Redis 遺失了腳本時還要再多兩次），回應仍會照常分發，但不會發布任何東西：其他行程中等待這次執行的請求，以及在 Redis 得知它已關閉之前於 Redis 中加入它的請求，都會改為進行一次新的執行。這只在 Redis 保有它的資料時成立：如果 Redis 的狀態倒退回過去，原因可能是它的時鐘被往回調、同時又遺失了一組請求的執行計數器，或是它從較舊的快照還原，或是容錯移轉遺失了它已確認的寫入，那麼已經分發過的一次執行可能在 Redis 中再次開始，而加入它的請求會拿到那個回應。請不要讓 Redis 伺服器的時鐘往回跳（讓 NTP 以漸進方式調整，即 slew），也不要把合併所用的 Redis 從舊的快照還原。Redis 故障期間，每個工作行程只合併它自己的請求，兩個工作行程可能各自為同一組請求執行端點。

- <a name="合併的限制"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)（英文）

### 跨工作行程與 pod

請參閱 [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英文）。

**`namespace` 要放什麼**。idemptx 以路由宣告時的路徑（`/{x:int}` 與 `/{x:str}` 是兩個路由）、端點的模組與限定名稱（qualified name），以及路由的回應模型（泛型模型，例如使用 Pydantic 2 時的 `Page[Item]`，以它的模型及每個型別參數的模組與名稱來區分）與設定來區分路由。它看不到其餘讓兩個回應不同的因素：邏輯上的應用程式、它的資料來源、部署所在的區域與環境、回應格式的版本。請把這些放進 `namespace`（UTF-8 編碼最多 1,024 位元組；它會先經過雜湊才放進 Redis 的鍵），並在滾動部署的新舊行程不能共用回應時變更它。用同一個工廠建立、路由相同的兩個應用程式，如果讀取不同的資料，就各自需要一個命名空間（namespace）：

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

## 🔀 非同步 Redis 後端

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis 相容性

請參閱 [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英文）。

| 支援範圍 | CI 測試項目 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、最新的 5.x、6.x 與 7.x，以及版本範圍允許的最新版本 |
| Redis 伺服器 7.x、8.x | `redis:7-alpine` 與 `redis:8-alpine`，單機模式 |
| 後端 | `RedisBackend`（同步）與 `AsyncRedisBackend`（`redis.asyncio`） |
| 用戶端設定 | RESP2 與 RESP3（`protocol=2` / `3`），`decode_responses` 開啟或關閉 |

idemptx 會原封不動地使用你傳入的用戶端：絕不會變更它的協定、重試、逾時或連線池。以下說明這些設定對 idemptx 的意義。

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

- **記憶體上限與逐出**：idemptx 儲存的每個鍵都有 TTL（快取的回應是 `key_ttl`，鎖是 `lock_ttl`），因此一旦 Redis 達到 `maxmemory`，除了 `noeviction` 以外的任何 `maxmemory-policy` 都可能逐出它們，`volatile-*` 策略也不例外。回應被逐出後，重試會再次執行端點。鎖被逐出後，重試會在第一個請求仍在執行端點時執行端點；如果第一個請求的端點在下一次續期時仍在執行，第一個請求會記錄 `Lost idempotency lock ...`。在將 Redis 7.4 與 8.12 填滿超過 `maxmemory` 的測試中，每一種會逐出鍵的策略都逐出了已儲存的回應，而除了 `allkeys-lfu` 與 `volatile-lfu` 之外，也都逐出了端點正在執行的請求的鎖，使得重試第二次執行了端點。

  因此，請在 idemptx 使用的 Redis 上使用 `maxmemory-policy noeviction`，最好是 idemptx 專用的 Redis：這個策略套用於整個伺服器，因此無法與依賴逐出的快取共用同一個伺服器。設定 `maxmemory` 時，請在[如何選擇 `key_ttl`](#如何選擇-key_ttl) 的估算值之上保留充裕的空間，並在 `used_memory`（見 `INFO memory`）達到它之前及早發出警示；`evicted_keys`（見 `INFO stats`）必須維持為 0。Redis 預設使用 `noeviction`，但設定為快取用途的伺服器可能不是，而 Amazon ElastiCache 的預設參數群組使用 `volatile-lru`（[Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)）：請檢查 `CONFIG GET maxmemory-policy`，或你所用服務的設定。
- **未經測試、不支援**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis 剖析器以及用戶端快取，對 `@coalesce` 和對 `@idempotent` 都一樣。特別是在 Redis Cluster 上，鎖的 `WATCH`/`MULTI` 備援方案無法運作，而且鎖的腳本需要一個請求的快取項目與鎖位於同一個雜湊槽（slot）：為此，鍵會把冪等鍵放在 `{...}` 雜湊標籤（hash tag）中，而包含 `{` 或 `}` 的 `prefix` 會破壞這一點。`prefix` 中請勿使用大括號。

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

請參閱 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英文）。

- **重播的內容**：完全相同的主體位元組、狀態碼與標頭，並保持原本的順序（包括重複的標頭，例如多個 `Set-Cookie`）。只有 `Content-Length` 不會儲存：它會根據主體重新計算，並排在儲存的標頭之後。`StreamingResponse` 與 `FileResponse` 絕不會被快取：它們會直接傳遞，每個端點會記錄一次警告，因此重試會再次執行端點。拋出的例外（例如 `HTTPException`）也不會被快取。
- **狀態碼**：預設不快取 5xx 回應，因此重試會再次執行。請用 `cache_status_codes` 選擇要快取哪些回應，例如 `cache_status_codes=range(200, 300)`，或用 `range(100, 600)` 快取全部。在回應沒有被快取、或端點拋出例外之後，重試會再次執行端點，因此會重複第一次嘗試在失敗前已經做過的事，例如一筆確認訊息遺失的扣款：若執行這類變更的服務支援冪等鍵，請把 `Idempotency-Key` 傳給它，或在記錄這項變更的地方去除重複。使用 `key_scope` 時，只有在該服務以和範圍相同的身分把鍵分開時，才把鍵原樣傳給它（請參閱「啟用、變更或停用 `key_scope`」）。
- **請求簽章**：HTTP 方法、路徑、查詢參數（依名稱排序）、原始主體，以及 `signature_headers` 列出的標頭（預設：`('authorization', 'cookie')`）。其他標頭（`User-Agent`、追蹤 ID 等）在重試之間可能改變。設定 `validate_signature=False` 時不計算簽章，新的回應也不會帶有 `X-Idempotency-Signature`。
- **使用者之間的隔離**：沒有 `key_scope` 時，快取鍵只由 HTTP 方法、路徑與 `Idempotency-Key` 組成，並不包含使用者。這時，兩個使用者送出相同的鍵時，防止某個使用者拿到另一個使用者的快取回應（包括主體與 `Set-Cookie`，皆原樣重播）的機制是簽章檢查，而它只有在憑證位於 `signature_headers` 中時才有效。使用 `key_scope` 時，範圍不同的請求絕不會共用快取的回應，以下內容只適用於範圍相同的請求（請參閱[以 `key_scope` 依使用者或租戶隔離鍵](#以-key_scope-依使用者或租戶隔離鍵)）：
  - `Cookie` 列在預設值中，讓基於 cookie 的工作階段（session）和 `Authorization` 一樣受到隔離：其他使用者重複使用該鍵時，會得到 `ConflictRequestException`（搭配 `install_exception_handlers` 時為 422），而不是第一個使用者的回應。
  - 代價是：`Cookie` 標頭有變動的重試（例如第一個回應設定了新的 cookie，或某個追蹤 cookie 改變了）也會得到 `ConflictRequestException`（422）。你可以縮減這個清單，例如 `signature_headers=('authorization',)`，但這樣你就必須確保 `Idempotency-Key` 絕不會在使用者之間共用（例如由用戶端產生隨機的鍵，且不重複使用），或確保不同的使用者透過 `key_scope` 總是有不同的範圍。
  - `Authorization` 也有同樣的代價：用戶端若在同一個請求的兩次嘗試之間更新了存取權杖（access token），例如 OAuth 與 JWT 用戶端在權杖過期時就會這麼做，重試就會帶著另一個 `Authorization` 標頭送出，這個重試同樣會得到 `ConflictRequestException`（422），即使它來自同一個使用者。要避免這種情況，請在權杖仍有效時，以同一個權杖送出同一個請求的每一次嘗試，例如在第一次嘗試之前就更新即將過期的權杖，而不是在兩次嘗試之間更新。把 `authorization` 從 `signature_headers` 中拿掉也能避免，但這樣就和 `Cookie` 的情況一樣，你必須確保 `Idempotency-Key` 絕不會在使用者之間共用。使用設定為已驗證使用者的 `key_scope` 時，不同的使用者絕不會共用鍵；如果已儲存的回應可以交給同一個使用者的每一個權杖與工作階段，你可以把 `authorization` 拿掉：重試收到的回應與儲存時完全相同，包括 `Set-Cookie`，不論它自己的權杖或工作階段有哪些權限（請參閱「搭配 `key_scope` 的 `signature_headers`」）。
  - 如果用戶端以其他標頭驗證身分（API 金鑰、租戶標頭等），請把它加入 `signature_headers`。沒有 `key_scope` 時，空的清單或 `validate_signature=False` 完全不提供任何隔離。
  - 用戶端應為每個操作產生一個隨機、無法預測的鍵，例如 UUID v4。可以預測的鍵（例如訂單編號）也可能被另一個用戶端以相同的 HTTP 方法與路徑使用。使用預設的 `wait_timeout=0` 時，在兩個使用相同鍵的請求中，第二個請求在第一個請求執行期間會得到 `409`。第一個請求的回應儲存後，在它過期（`key_ttl`）之前，若兩者的簽章不同且啟用了簽章驗證（`validate_signature`，預設啟用），第二個請求便會得到 `422`；否則會向它重播第一個請求已儲存的回應。無論哪種情況，第二個請求都不會執行。因此，搶先使用這個鍵的另一個用戶端會讓原本要使用這個鍵的請求無法執行，而較晚使用這個鍵的用戶端，若簽章相同，則可能收到該請求的回應，就和鍵在使用者之間共用時一樣。使用 `key_scope` 時，只有範圍相同的用戶端能這麼做：範圍不同的用戶端使用這個鍵時，會執行它自己的請求。
  - 若要不依賴簽章的隔離，請把 `key_scope` 設為你的應用程式驗證過的身分，例如使用者或租戶：這樣範圍不同的請求絕不會共用鎖或快取的回應，即使 `signature_headers` 為空或 `validate_signature=False` 也一樣。
- **從 0.2.x 升級**：0.3.0 不會讀取 0.2.x 儲存的回應與鎖，因此兩者絕不能同時處理相同的請求。請依照[變更記錄中的升級步驟](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)進行。

### 鎖的已知限制

請參閱 [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英文）。

鎖是一種租約：除非持有它的請求及時續期，否則它只存活 `lock_ttl`。idemptx 只在請求的租約有效時才啟動端點，但租約無法讓端點的副作用恰好只發生一次。如果某件事絕不能發生兩次（向信用卡請款、出貨），請同時在儲存該副作用的系統中強制保證，例如在同一個資料庫交易中對冪等鍵設定唯一約束（使用 `key_scope` 時，則是對鍵加上範圍中的身分，例如租戶 ID，一起設定），或使用由該系統檢查的 fencing token。

---

## 📄 授權條款

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
