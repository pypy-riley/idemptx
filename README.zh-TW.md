<!-- source: README.md sha256:5465f5690550df8d84a6c557c3691a1e6659c1ebbb741ebf20f1da2fb8f16d2b -->

[English](README.md) | **繁體中文** | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> 本文件譯自英文版 [README.md](README.md)，兩者如有出入，以英文版為準。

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

- `key_ttl`（預設 `3600`，即 1 小時）：已完成的回應保留在快取中供重播的秒數。必須大於 0。請參閱[如何選擇 `key_ttl`](#如何選擇-key_ttl)。
- `wait_timeout`（預設 `0`）：當另一個請求持有同一個鍵的鎖時，最多等待這麼多秒（每 0.1 秒檢查一次）：該請求的快取回應一出現就立即重播；如果那個請求釋放了鍵卻沒有快取任何回應（它失敗了，或它的回應不會被快取），這個請求會接手這個鍵並執行端點。`0` 會立即以 `RequestInProgressException`（409）回應；等待結束時另一個請求仍持有鎖的話，也是如此。
- `validate_signature`（預設 `True`）：將請求的雜湊與該鍵所儲存的雜湊比對，兩者不同時拋出 `ConflictRequestException`（422）。雜湊涵蓋 HTTP 方法、路徑、依名稱排序的查詢參數、原始主體位元組，以及 `signature_headers` 列出的標頭。設為 `False` 時不計算雜湊，任何重複使用某個鍵的請求都會拿到快取的回應，不論是誰送出的（使用 `key_scope` 時，則是任何範圍相同的請求）。
- `signature_headers`（預設 `('authorization', 'cookie')`）：納入簽章的請求標頭（不分大小寫）。使用預設值時，以其他憑證（另一個使用者的權杖或工作階段 cookie）重複使用某個鍵的請求，會得到 422，而不是第一個回應；除非 `key_scope` 讓這兩個請求的範圍不同，這時第二個請求會作為新的請求執行。送出相同憑證的使用者，例如共用同一個 API 金鑰的團隊成員，簽章也相同。縮減這個清單之前，請先閱讀下方「限制」中的「使用者之間的隔離」，並加入你的用戶端用來驗證身分的其他任何標頭。它必須是由名稱組成的序列，不能是單一字串。
- `cache_status_codes`（預設 `range(100, 500)`，也就是 5xx 以外的全部）：回應會被快取並重播的狀態碼。其他狀態碼的回應仍會回傳，但不會被快取，因此以同一個鍵重試時會再次執行端點。例如 `range(200, 300)` 只快取成功的回應，`range(100, 600)` 則全部快取。
- `lock_ttl`（預設 `30`）：端點執行期間，請求對其鍵所持有的鎖的存活時間，單位為秒（須大於 0）。只要請求仍在處理，鎖就會每 `lock_ttl / 3` 秒續期一次，所以端點的執行時間可以超過 `lock_ttl`；`lock_ttl` 只限制當掉或停滯的行程最多會讓這個鍵被封鎖多久。在那之後，以同一個鍵重試會再次執行端點。
- `on_cache_error`（預設 `'hold_lock'`）：端點回傳了要快取的回應，但無法確認回應已經儲存時（因為後端拋出例外，或請求在此期間被取消，請參閱下方「儲存失敗」），鎖要如何處理。`'hold_lock'` 會嘗試保留鎖直到 `lock_ttl` 到期，因此在這段期間內的重試會得到 `RequestInProgressException`（409），而不是再次執行端點。`'release_lock'` 會嘗試立即釋放鎖（fail-open：除非回應其實已經儲存，否則重試會再次執行端點）。兩者都只作用於這個請求仍持有的鎖。
- `required`（預設 `True`）：設為 `False` 時，沒有 `Idempotency-Key` 標頭的請求會照常執行端點，不加鎖也不快取，而不是拋出 `MissingKeyException`（400）。
- `key_scope`（預設 `None`，僅限關鍵字）：一個函式，接收請求並回傳它的範圍：一個不是空白、且能以 UTF-8 編碼的字串，例如已驗證身分的使用者或租戶的 ID。範圍不同的請求絕不會共用鎖或快取的回應。每個帶有 `Idempotency-Key` 的請求都會呼叫它一次。設為 `None` 時，鍵與不使用這個選項時相同。請參閱[以 `key_scope` 依使用者或租戶隔離鍵](#以-key_scope-依使用者或租戶隔離鍵)。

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

### 以 `key_scope` 依使用者或租戶隔離鍵

沒有 `key_scope` 時，請求以它的 HTTP 方法、路徑與 `Idempotency-Key` 儲存，因此兩個使用者送出相同的鍵時，他們的請求會共用同一個鎖與同一個快取的回應：只有簽章檢查能防止第二個使用者收到第一個使用者的回應（請參閱「限制」中的「使用者之間的隔離」）。使用 `key_scope` 時，每個請求也會以它的範圍（scope）儲存，範圍是你的函式為該請求回傳的字串，例如已驗證身分的使用者或租戶的 ID。範圍不同的請求絕不會共用鎖或快取的回應，不論它們的簽章為何：每個使用者或租戶的每個鍵只會執行一次端點，並拿到自己的回應。

這個函式只接收 `Request`，不接收其他任何東西。idemptx 會在中介軟體（middleware）與端點的相依項目執行之後、讀取快取或取得鎖之前，對每個帶有 `Idempotency-Key` 的請求呼叫它一次。FastAPI 不會解析這個函式的參數，所以它無法宣告自己的相依項目：它從 `request.state` 或 `request.user` 讀取你的身分驗證已經驗證過的身分。FastAPI 只把相依項目的回傳值交給端點，因此相依項目還必須把身分放進 `request.state`。如果要讓你的身分驗證相依項目保持原樣，可以用另一個會這麼做的相依項目包住它：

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

`get_current_user` 也可以自己設定 `request.state`，但以 `app.dependency_overrides[get_current_user]` 替換它的測試就會跳過這一步，它們帶有鍵的請求會得到 `500`。包住它的相依項目（例如 `payment_user`）在這些覆寫下仍能運作。如果端點以 `Security(get_current_user, scopes=[...])` 取得使用者（這是 OAuth2 的 scope，與 `key_scope` 無關），請讓包住它的相依項目以相同的 scopes 使用 `Security`，並且不要再加上不帶這些 scopes 的 `get_current_user` 相依項目：否則 FastAPI 會對每個請求驗證兩次身分。

這個函式只能有 `Request` 這一個參數（另外可以有 `*args` 和 `**kwargs`），否則 `@idempotent` 在套用時就會拋出 `TypeError`。其他參數不論預設值或標註為何，只要沒有被 `functools.partial` 綁定，一律不接受：FastAPI 不會解析這些參數，所以其中的 `Depends(...)`、`Header()` 或 Pydantic 的 `Field()` 對每個請求都會維持同一個值，範圍也會跟著相同。經過 `functools.wraps` 包裝的函式、綁定方法（bound method）和它的 `__call__`，以及物件的 `__call__` 也是如此：idemptx 會沿著呼叫找到實際執行的函式，並從它的程式碼讀取參數，不會讀取或求值任何標註，也不會執行你的其他程式碼，例如 `property` 或 `__repr__`。無法追蹤下去的呼叫會被拒絕：以 C 撰寫的函式或其他可呼叫物件，例如 `len`、`lru_cache` 的包裝器，或是 `operator.call` 和 `Context.run`，後兩者會把 `Request` 轉交給 idemptx 無法檢查的程式碼（`operator.attrgetter`、`itemgetter` 和 `methodcaller` 除外，它們只接收 `Request`）；由 `property` 計算出來的 `__call__`；覆寫了 `__call__` 的 `partial` 子類別；設為類別 `__call__` 的 `partial`（請改寫成 `staticmethod(partial(...))`）；以及繞回自己的呼叫、需要超過 64 步的呼叫（途中每個 partial、方法、物件和包裝器，以及最後抵達的函式，各算一步），或綁定超過 256 個引數的呼叫。如果要透過這些物件呼叫函式，請在你自己寫的函式裡進行這個呼叫。如果要給函式其他值（例如前綴），不要寫成有預設值的參數：`def user_scope(request, prefix='user-v1')` 會被拒絕。請改在閉包（closure）裡定義函式，例如由 `def make_scope(prefix)` 定義並回傳它；或是用 `functools.partial` 綁定這個值，綁定其他參數後只留下一個位置給 `Request`：以關鍵字綁定，例如對 `def scope(request, prefix)` 使用 `partial(scope, prefix='user-v1')`；以位置綁定，例如對 `def scope(prefix, request)` 使用 `partial(scope, 'user-v1')`（位於 `Request` 之前的參數只能以位置綁定）；或在 Python 3.14 以後，於佔住 `Request` 位置的 `functools.Placeholder` 之後以位置綁定，例如對 `def scope(request, prefix)` 使用 `partial(scope, Placeholder, 'user-v1')`。`partial` 必須綁定 `Request` 以外的每一個參數，而且綁定的值不能是 `Depends(...)`、`Header()` 或其他 FastAPI 會解析的值。

使用 Starlette 的 `AuthenticationMiddleware` 時，函式可以讀取 `request.user`。請檢查使用者已通過身分驗證且有 ID：匿名請求的使用者是 `UnauthenticatedUser`，它的 `display_name` 是 `''`，因此 `f'user-v1:{request.user.display_name}'` 會讓每個匿名請求都得到相同的範圍 `'user-v1:'`。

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

在預設的簽章檢查（`validate_signature=True`）下，並已呼叫 `install_exception_handlers(app)` 時，請求的處理方式如下：

| 請求 | 結果 |
|---|---|
| 沒有 `Idempotency-Key` | 不會呼叫 `key_scope`。`required=True` 時回應 `400`；`required=False` 時執行端點，不加鎖也不快取。 |
| `key_scope` 拋出 `HTTPException` | 該例外的回應，例如帶有 `WWW-Authenticate` 標頭的 `401`，idemptx 的日誌中不會有任何記錄。請求不會讀取快取、取得鎖或執行端點。 |
| `key_scope` 拋出其他例外，或沒有回傳有效的範圍 | `500`（`RuntimeError`，無論是否使用 `install_exception_handlers`），並在日誌中記錄一個錯誤。請求不會讀取快取、取得鎖或執行端點。 |
| `key_scope` 執行期間被取消 | 取消照常生效，idemptx 的日誌中不會有任何記錄。請求不會讀取快取、取得鎖或執行端點。 |
| 範圍與鍵都和已儲存的回應相同 | 重播已儲存的回應（`X-Idempotency-Status: hit`）；若請求的簽章與已儲存的請求不同，則為 `422`。第一個請求執行期間：`409`，或在設定 `wait_timeout` 時等待。 |
| 範圍不同、鍵相同 | 新的請求（`new`）：它不會等待另一個範圍的請求，不會與之衝突，也不會重播它。 |

有效的範圍是既不是空字串、也不是只有空白字元，而且能以 UTF-8 編碼的字串：例如含有孤立代理字元（lone surrogate）的字串就不是。沒有使用 `install_exception_handlers` 時，`400`、`409` 與 `422` 都會變成 `500`（請參閱[錯誤回應](#-錯誤回應)）。設定 `validate_signature=False` 時，範圍與鍵都和已儲存的回應相同的請求會拿到該回應，不論它的簽章為何。

需要注意的事項：

- **重播時不會執行端點**，所以端點主體中的檢查也不會執行。請在相依項目或中介軟體中對每個請求進行身分驗證與授權，它們在重播時也會執行。否則，權限在此之後被縮減的請求，例如帶著已不能再付款的權杖、且 `signature_headers=()` 的請求，仍會收到為它的範圍儲存的回應。
- **使用已驗證且穩定的身分**。範圍決定了請求能收到誰的回應。請從你的身分驗證所驗證過的資訊推導出範圍，絕不要用用戶端可以任意設定的標頭或參數（租戶標頭在你的應用程式確認使用者屬於該租戶之後就可以使用）。不要使用權杖、電子郵件地址或顯示名稱，它們會改變或可能被重複使用：請使用穩定、絕不會分配給其他人的 ID。
- **寧可失敗，也不要共用**。請求沒有身分時，請拋出例外。不要把 `None` 或空的 ID 格式化進字串（`f'user-v1:{None}'` 是有效的範圍，而且每個這樣的請求都相同），也不要退回到共用的值，例如 `'anonymous'`。
- **每次嘗試都使用相同的範圍**。重試必須得到第一次嘗試的範圍，否則會再次執行端點：不要從嘗試之間會改變的東西推導範圍，例如權杖、工作階段 ID 或時間。
- **標明範圍識別的對象，並加上版本**。以身分的種類與版本作為開頭，例如 `user-v1:<id>` 或 `tenant-v1:<id>`，讓不同種類的 ID，或你所替換的 ID 方案的 ID，絕不會得到相同的範圍。如果範圍結合了多個值，請先逐一驗證，再以不會產生歧義的方式結合，例如 `json.dumps(['user-v1', tenant_id, user_id])`。
- **使用 `request.state`，而不是 `ContextVar`**。一般的 `def` 相依項目在工作執行緒中執行，它設定的 `ContextVar` 在它返回時就會遺失。請透過 `request.state` 傳遞身分。
- **不要動到主體**。不要在函式中以 `request.stream()` 或 `request.form()` 讀取請求：idemptx 會無法再次讀取主體來計算請求簽章。
- **一個 `Request` 參數**。和任何使用 `@idempotent` 的端點一樣，端點需要一個標註為 `Request` 的參數；函式收到的就是那個請求。
- **掛載的應用程式**。以 `app.mount(...)` 掛載的子應用程式，不會執行它所掛載的應用程式的相依項目（`FastAPI(dependencies=[...])`）：請在子應用程式或它的路由上宣告設定 `request.state` 的相依項目，否則它每個帶有鍵的請求都會得到 `500`。中介軟體則涵蓋掛載的應用程式。
- **除非會阻塞，否則使用 `async def`**。`async def` 函式在事件迴圈上執行；這種函式的 `partial` 或綁定方法，以及 `__call__` 是這種函式的物件，也都在事件迴圈上執行：idemptx 是從呼叫最後到達的函式的程式碼判斷這一點。一般的 `def` 函式在工作執行緒中執行，每個事件迴圈同時最多 40 個，與執行一般 `def` 端點及相依項目的執行緒池分開。它無法被中斷：即使請求已被取消，它仍會占用其執行緒直到回傳；被 anyio 取消範圍取消的請求，也要到那時才會結束。只讀取 `request.state` 或 `request.user` 的函式，最好寫成 `async def`。如果函式回傳可等待物件（awaitable），idemptx 會等待它一次。它回傳的 `Task` 或 `Future` 仍歸應用程式所有：即使請求被取消，idemptx 也絕不會取消它。它回傳的協程若在請求被取消時尚未開始，就會被關閉。每個帶有鍵的請求都會執行它，重播也包括在內，所以請讓它保持快速且沒有副作用。
- **隱私**。idemptx 只把範圍雜湊進鍵中：它不會把範圍寫入日誌，也不會儲存它。函式失敗時（拋出 `HTTPException` 以外的例外，或沒有回傳有效的範圍；`HTTPException` 會原樣送達用戶端，也不會記錄到日誌），idemptx 會在日誌中記錄一個錯誤，包含函式的名稱、HTTP 方法、路由本身的路徑範本、出了什麼問題，以及例外或回傳值的型別，例如 `key_scope user_scope failed for POST /payments: raised (LookupError)`，但不包含範圍、請求的實際路徑、例外的訊息或它的 traceback。路徑範本是路由在它自己的應用程式中的範本：對於以 `app.mount('/tenants/{tenant}', ...)` 掛載的應用程式，掛載所比對到的那段路徑（例如租戶的名稱）不會記錄到日誌。

**搭配 `key_scope` 的 `signature_headers`**：在同一個範圍內，簽章檢查仍然適用，所以除非你有理由更改，請保留預設值 `('authorization', 'cookie')`。使用預設值時，以更新後的存取權杖送出的重試會得到 `422`，和沒有 `key_scope` 時一樣。如果範圍是已驗證身分的使用者，你可以把 `authorization` 拿掉，即 `signature_headers=('cookie',)`，讓這樣的重試改為拿到已儲存的回應，但前提是回應可以交給該使用者的每一個權杖與工作階段：重試收到的回應與儲存時完全相同，包括主體與 `Set-Cookie` 標頭，因此權限較少的工作階段，或另一台裝置上的工作階段，會收到第一個工作階段拿到的內容。只有在相同的條件下才把 `cookie` 拿掉，並保留你的回應所依賴的其他任何標頭。

**啟用、變更或停用 `key_scope`**：從 0.3.x 或 0.4.0 升級到 0.4.1，且不設定 `key_scope`、也不變更其他選項時，標頭名稱全為小寫的請求會保留它們的儲存用鍵與簽章：已升級與未升級的行程對這類請求共用鎖與已儲存的回應，所以你可以逐一升級它們。在 0.4.1 之前，idemptx 只以小寫名稱尋找 `Idempotency-Key` 與 `signature_headers` 中的標頭：如果伺服器或中介軟體交給你的應用程式的名稱有其他大小寫，請在升級之前先閱讀[變更記錄中從 0.4.0 升級的說明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)。從 0.2.x 升級則不同：0.3.0 及之後的版本不會讀取 0.2.x 儲存的回應與鎖，所以請在部署之前依照[變更記錄中的升級步驟](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)進行。在端點上設定 `key_scope`、變更它的回傳值或移除它，都會改變該端點請求的鍵：在變更之前送出的嘗試，與在變更之後送出的重試，不再共用鎖或已儲存的回應，所以重試會再次執行端點，即使第一次嘗試仍在執行也一樣。idemptx 絕不會以兩個鍵查找同一個請求（不做雙重讀取）：它無法以原子方式同時檢查兩者，而且沒有範圍的已儲存回應並沒有記錄它屬於誰。等待 `lock_ttl` 或 `key_ttl` 過去，也無法讓這個變更變得安全：請求在執行期間會一直持有它的鎖，而用戶端可能在超過 `key_ttl` 之後才重試。因此：

- 同時變更服務該端點的每一個行程，或安排請求的路由，讓同一個操作的所有嘗試都到達設定相同的行程：設定不同的行程看不到彼此的鎖。
- 在該端點沒有請求正在處理時進行變更，或在用戶端可能重試的期間內，持續把變更之前開始的操作的請求送往使用舊設定的行程。
- 如[鎖的已知限制](#鎖的已知限制)所述，在記錄該副作用的系統中也要防止不能發生兩次的事，讓再次執行端點的重試無法重複它的副作用：在同一個資料庫交易中記錄該操作的唯一 ID，或把該操作的 ID 交給支援冪等鍵的支付服務供應商。只有在服務供應商以和你的範圍相同的身分把鍵分開時，例如每個租戶都有自己的服務供應商帳戶，才把 `Idempotency-Key` 原樣傳給它：透過多個租戶共用的帳戶，送出相同鍵的兩個租戶會拿到同一個操作的結果。否則，請傳遞一個在租戶之間、操作之間都不同，且每次嘗試都相同的 ID，例如 `json.dumps([tenant_id, idempotency_key])`，或用戶端每次嘗試都會送出的訂單 ID。
- 變更之前開始的操作沿用它們原本的下游 ID：如果你傳給服務供應商的值會隨設定改變，那麼不論是啟用 `key_scope` 還是再次停用它，這些操作的重試都要繼續使用先前的 ID。

### 鎖與並行

- 請求在執行端點之前，會先取得其鍵（HTTP 方法、路徑與 `Idempotency-Key`，使用 `key_scope` 時再加上它的範圍）的鎖，取得之後再檢查一次快取，因此若在此期間已有回應儲存，就會改為重播該回應。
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

idemptx 以 `idemptx` logger 及其下層 logger（`idemptx.decorator`、...）的警告與錯誤，回報需要注意的情況，例如 `Lost idempotency lock ...`、無法儲存的回應，或失敗的 `key_scope`。如果你的應用程式沒有設定 logging，Python 會透過它的最後備用處理器（last-resort handler）輸出這些訊息：只有訊息本身，沒有時間、等級或 logger 名稱。uvicorn 預設的 logging 設定只涵蓋 uvicorn 自己的 logger。以下是最簡單的設定，請在應用程式啟動時執行：

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🤝 合併沒有 Idempotency-Key 的並行請求

### 它做什麼、不做什麼

`@coalesce()` 讓沒有 `Idempotency-Key`、並行且相同的 `GET` 與 `HEAD` 請求共用端點的同一次執行：其中一個請求執行端點時，鍵相同的其他請求會等待，並各自拿到那個請求的回應的副本，而不是再次執行端點。當許多用戶端同時要求同樣的東西時，它對執行起來緩慢或昂貴的端點有幫助，例如報表，或對另一個服務的呼叫。它需要主動啟用，並以路由為單位。

- **它不是冪等性**。不會快取任何東西：在回應分發出去之後才到達的請求，會再次執行端點。它無法防止寫入（例如付款）發生兩次；這種情況請使用 `@idempotent`。
- **它是盡力而為**。當回應無法共用、端點拋出例外、請求的 `wait_timeout` 用完，或已經有 `max_in_flight` 個鍵正在合併（coalesce）時，請求會自己執行端點。`@coalesce` 絕不會以它自己的錯誤回應。
- **請求在每個事件迴圈之內合併**，通常也就是在每個工作行程之內：到達另一個工作行程的請求，會在那裡執行端點。使用 Redis 的 `storage_backend`、而且它的伺服器能執行 Lua 腳本時，請求也會跨工作行程與 pod 合併：請參閱[跨工作行程與 pod](#跨工作行程與-pod)。

要了解它節省了多少，請把 `idemptx.coalescing` logger 設為 `DEBUG`：每一組鍵相同的請求（沒有其他請求加入的請求自成一組）在關閉時，它會記錄一行，包含 HTTP 方法、路由的路徑範本、有多少請求等待過、有多少請求拿到了共用的回應，以及這組請求的端點開始執行了幾次（執行端點的請求被取消時，會超過一次），但不包含請求本身的任何內容。使用 Redis 的 `storage_backend` 時，它還會記錄這組請求嘗試在 Redis 中認領執行的次數，不論認領是否真的送到了 Redis：這不是送出的命令數。在可以被合併的請求中，拿到共用回應的請求所佔的比例，就是它節省的部分；也請留意 p95 與 p99 延遲。

### 範例

```python
from fastapi import FastAPI, Request
from idemptx import coalesce

app = FastAPI()


@app.get('/reports/{report_id}')
@coalesce(ignore_headers=('traceparent', 'tracestate', 'x-request-id'))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

針對同一份報表、憑證相同，且除了這三個追蹤標頭之外標頭也都相同的並行請求，只會執行 `build_report` 一次。和 `@idempotent` 一樣，端點需要一個標註為 `Request` 的參數，並且可以是 `async def` 或一般 `def`。

### 哪些請求算是相同的

只有 `GET` 與 `HEAD` 請求會被合併，而且其中符合下列任一條件的請求不會：

- 帶有 `Idempotency-Key` 標頭，即使它是空的也一樣；
- 帶有 `Range` 標頭，或條件式標頭：`If-Match`、`If-None-Match`、`If-Modified-Since`、`If-Unmodified-Since` 或 `If-Range`；
- 主體大小未知（`Transfer-Encoding`）或大於 64 KiB，或主體已被某個相依項目以串流方式讀取；
- 它的相依項目變更了 FastAPI 的暫時 `Response`，例如設定了 cookie 或狀態碼：每個請求都有自己的暫時 `Response`，而共用的回應不會帶有它（每個端點記錄一次警告）；
- 在端點的路由之外呼叫端點。

這些請求會像沒有裝飾器時一樣執行端點。不會為它們呼叫 `key_func` 或 `key_scope`，除非讓請求無法合併的原因是主體：主體是在兩者都被呼叫之後才讀取的。兩個可以被合併的請求，在鍵相同時就是相同的：鍵由 HTTP 方法（`GET` 與 `HEAD` 分開）、URL 的協定（scheme）、根路徑、路徑與原始路徑、原始查詢字串、每個請求標頭連同它依序排列的值、`key_scope` 回傳的範圍，以及主體組成，並限於同一個應用程式與路由之內。因此在預設情況下，憑證不同（`Authorization`、`Cookie`、API 金鑰等）的請求絕不會共用回應，其他標頭不同的請求也不會，例如 `User-Agent` 或 `Accept-Language` 不同的請求。

**`ignore_headers`** 把標頭排除在鍵之外，例如每個請求都不同、會讓任何兩個請求都無法合併的追蹤標頭：`traceparent`、`tracestate`、`baggage`、`x-request-id`、`x-amzn-trace-id`、`cf-ray`、`x-cloud-trace-context`、`sentry-trace`。只排除你的回應不依賴的標頭。`authorization`、`proxy-authorization`、`cookie`、`host` 與 `x-api-key` 無法排除（套用裝飾器時拋出 `ValueError`）。

**`key_scope`** 接收一個函式，它的契約與 `@idempotent(key_scope=...)` 相同，說明見[以 `key_scope` 依使用者或租戶隔離鍵](#以-key_scope-依使用者或租戶隔離鍵)：範圍不同的請求絕不會共用回應。範圍只劃分請求，並不授權請求。請在相依項目中驗證身分與授權，並讓 `key_scope` 讀取該相依項目驗證過的身分。每個可以被合併的請求都會在 `key_func` 之後呼叫它一次；它拋出的 `HTTPException` 會原樣送達用戶端，而它拋出的其他任何例外，或它回傳的任何不是有效範圍的值，都會讓請求以 `500` 失敗，和 `@idempotent` 一樣。使用範圍時，標頭仍然留在鍵中：同一個租戶中憑證不同的使用者，仍然不會共用回應。

**`key_func`** 接收一個以 `Request` 為參數的函式，和 `key_scope` 一樣可以是同步或非同步的，它的結果在鍵中代替原始查詢字串，例如排序過、並去掉 `utm_source` 這類追蹤參數的查詢參數。它只取代查詢字串，不取代其他任何東西：HTTP 方法、路徑、標頭、範圍與主體都留在鍵中。如果它回傳 `None`，請求會自己執行端點。它必須回傳一個不是空白、以 UTF-8 編碼後最多 4,096 位元組的字串，或回傳 `None`；它的錯誤和 `key_scope` 的錯誤以相同方式處理。如果憑證透過查詢字串傳遞（`?api_key=...`），結果必須保留它們。

**`public=True`** 宣告回應不取決於請求者是誰：鍵只包含 `Host`、`Accept`、`Accept-Encoding` 與 `Accept-Language` 標頭，因此來自不同使用者、憑證不同的請求也會共用回應。它附帶兩項保護：`3xx` 回應（它的 `Location` 可能因使用者而異）與帶有 `Cache-Control: private` 的回應（每個端點記錄一次警告）絕不會被共用。它不能與 `key_scope` 同時使用，也不能與非空的 `ignore_headers` 同時使用（`TypeError`）。只把它用於對每個人都相同的回應，例如公開的目錄。

**不在標頭中的身分**。用戶端憑證（client certificate，mTLS）、用戶端的位址、由代理加入而你以 `ignore_headers` 排除的身分標頭，或是查詢字串中被 `key_func` 去掉的權杖：只在這些地方不同的請求，鍵是相同的，並會共用回應。請以 `key_scope` 把這類身分放進範圍。idemptx 無法得知應用程式識別其用戶端的每一種方式。在各方面都相同的匿名請求會被合併，這是預期中的行為。

### 哪些回應會被共用

執行端點的請求會拿到它自己的回應，和沒有裝飾器時一樣。其他請求只有在這個回應通過下方每一項檢查時，才會拿到它的副本；否則它們每一個都會自己執行端點，而且是同時執行。只有在有請求等待回應時，回應才會被檢查：沒有人等待的回應會原樣送出，不會記錄警告。

| 回應 | 是否共用 |
|---|---|
| 狀態碼在 `share_status_codes` 之中（預設：`206` 以外的 `2xx`，以及 `5xx`） | 是，前提是通過其餘的檢查 |
| `1xx` 或 `206`，不論 `share_status_codes` 如何設定；使用 `public=True` 時的 `3xx` | 絕不 |
| `StreamingResponse`、`FileResponse`，或覆寫了 `__call__` 的回應類別 | 否，並記錄警告 |
| 不是 `bytes`、`bytearray` 或 `memoryview` 的主體 | 否，並記錄警告 |
| 設定在回應本身上的 `background` 工作 | 否，並記錄警告 |
| `Set-Cookie` | 否，並記錄警告 |
| 使用 `public=True` 時的 `Cache-Control: private` | 否，並記錄警告 |
| `Vary: *`，或列出超過 16 個標頭的 `Vary` | 否 |
| 超過 64 行標頭 | 否 |
| 重複或無效的 `Content-Length`，或在 `GET` 中與主體長度不符的 `Content-Length` | 否 |
| 主體與標頭大於 `max_response_bytes`（預設：256 KiB） | 否 |
| 例外，包括 `HTTPException` | 絕不 |

警告是每個端點、每種原因記錄一次。只有在回應帶有 `Vary` 與 `Content-Length` 時，才會檢查它們；超過 18 位數的 `Content-Length` 視為無效。只覆寫 `render` 的回應類別會被共用。每個請求都會拿到自己的 `Response`，具有相同的狀態碼、標頭與主體，因此中介軟體會照常處理每個回應；`HEAD` 回應會保留它的 `Content-Length`。端點透過注入的 `BackgroundTasks` 加入的背景工作，會隨著端點的那次執行而執行一次；每個請求自己的相依項目所加入的背景工作，則會為該請求執行。如果回應的 `Vary` 標頭列出了被排除在鍵之外的標頭（透過 `ignore_headers` 或 `public=True`），那麼這些標頭的值與執行端點的請求不同的請求，不會拿到這個回應，而會自己執行端點。

例外絕不會被共用：每個等待過的請求都會自己執行端點，如果再次失敗，就會得到它自己的例外。若要避免每個等待中的請求都去呼叫一個正在失敗的上游服務，請在端點中捕捉它的錯誤，並自己回傳錯誤回應：預設會共用 `503`。

```python
@app.get('/rates')
@coalesce()
async def rates(request: Request) -> Response:
    try:
        return JSONResponse(await fetch_rates())
    except UpstreamUnavailable:
        return JSONResponse({'detail': 'Rates are unavailable'}, status_code=503)
```

### 等待、截止時間與取消

- **`wait_timeout`**（預設 `None`，不設限）是每個請求等待另一個請求的回應的時間，從它加入鍵相同的那些請求時起算。每個請求都有自己的截止時間。截止時間已過的請求會自己執行端點，它的回應不會交給其他任何請求。等待逾時本身不會產生任何錯誤，例如 `503`：請求會得到它自己那次執行所回傳的結果。截止時間只限制等待：它絕不會停止正在執行的端點。分發回應時會再檢查一次截止時間，因此截止時間剛好在那之前過去的請求，會自己執行端點，而不是拿到那個回應。
- **執行端點的請求可能被取消**，由伺服器或由 anyio 取消範圍取消（逾時中介軟體，或放棄 `call_next` 的 `BaseHTTPMiddleware`）。這時 `async def` 端點會和沒有裝飾器時一樣被中斷，並由下一個等待中的請求以它自己的相依項目執行端點。端點開始之後，這種情況最多發生三次，因此一組請求的端點最多執行四次；在那之後，每個仍在等待的請求都會自己執行端點；使用 Redis `storage_backend` 時，這次執行會被釋放，讓有請求在等待它的行程重新認領它。在端點開始之前就被取消的請求，會把它的位置轉交出去，不計入次數。
- **一般 `def` 端點**無法在其工作執行緒中被中斷：在執行緒開始之後被取消的請求，會等待端點回傳，把回應分發給等待它的請求（在 5 秒內；超過之後，它們會自己執行端點），然後才結束。使用 Redis `storage_backend` 時，回應只會交給它所在工作行程中的請求：請參閱「Redis 故障或很慢時」。在等待工作執行緒期間、端點開始之前截止時間就已過去的請求，不會啟動端點：它會把這次執行轉交出去，並自己執行端點。
- **`max_in_flight`**（預設 `1024`，每個端點、每個事件迴圈各自計算）是同時可以合併的不同鍵的數量，仍在分發其回應的一組請求也計算在內。到了這個數量，帶有其他鍵的請求就會自己執行端點；鍵已經在合併中的請求則一律等待。它不限制等待同一個鍵的請求數量。

### 搭配 `@idempotent`

若要重播帶有 `Idempotency-Key` 的重試，並合併沒有它的並行請求，請依照這個順序堆疊兩者，而且只能用這個順序：路由，然後是 `@idempotent(..., required=False)`，然後是 `@coalesce(...)`，最後是 `async def` 端點。

```python
async def tenant_scope(request: Request) -> str:
    return f'tenant-v1:{request.state.tenant_id}'


@app.get('/orders')
@idempotent(storage_backend=redis_backend, required=False, key_scope=tenant_scope)
@coalesce(key_scope=tenant_scope)
async def orders(request: Request) -> list[Order]:
    return await list_orders(request.state.tenant_id)
```

- 帶有 `Idempotency-Key` 的請求只經過 `@idempotent`，與沒有 `@coalesce` 時完全相同：鎖、快取、`key_scope`，以及 `409` 與 `422` 回應。沒有它的請求只經過 `@coalesce`，沒有任何鎖或快取操作。每個請求最多只會呼叫兩個 `key_scope` 函式中的一個。
- 使用 `required=True` 時，每個沒有鍵的請求都會得到 `400`，因此 `@coalesce` 絕不會合併任何請求：套用裝飾器時會記錄一個警告。
- 空的 `Idempotency-Key` 標頭對 `@idempotent` 而言算是沒有鍵，對 `@coalesce` 而言則算是有鍵：使用 `required=True` 時，請求會得到 `400`；使用 `required=False` 時，它既不會被快取，也不會被合併。
- `@coalesce` 位於 `@idempotent` 之上、兩者之間有另一個裝飾器，或兩者之下是一般 `def` 端點，都會在套用時拋出 `TypeError`。如果兩者之間的裝飾器所產生的包裝器，像 `functools.wraps` 那樣以 `__wrapped__` 指向它包裝的函式，就能被偵測到；沒有這樣做的裝飾器無法被偵測到，同樣不受支援。用在方法上時，請在類別中套用兩個裝飾器，或在方法綁定之後（`obj.method`）兩個都套用：`@idempotent` 套用在由 `@coalesce` 綁定出的綁定方法上，同樣會拋出 `TypeError`，因為它呼叫端點時不會傳入該方法所綁定的物件。

### 新鮮度與適用範圍

| 情況 | 請求得到什麼 |
|---|---|
| 在同一個事件迴圈之內 | 絕不會是請求到達之前就已分發出去的回應 |
| 跨行程，Redis 正常運作時 | 同上，除非 Redis 的資料倒退回過去的狀態（見下文） |
| 跨行程，Redis 故障時 | 在每個工作行程之內同上；跨工作行程時，和沒有 Redis 時相同 |
| 在不執行 Lua 腳本的 Redis 上 | 在每個工作行程之內同上；跨工作行程時，和沒有 Redis 時相同 |
| 相同的讀取正在執行時發生寫入 | 那次讀取的回應，而那次讀取可能發生在寫入之前 |

一組請求會在它那次執行的回應分發出去時關閉：從那時起到達的請求會開始一次新的執行。因此，回應最多只落後一次端點執行。在相同的請求執行期間到達的請求，會拿到那個請求的回應，即使在這之間發生了寫入：這正是合併的意義。若要讀取用戶端剛寫入的內容，請送出不會被合併的請求，例如讓 `key_func` 對它回傳 `None`。

沒有 Redis 的 `storage_backend`，或它的伺服器不執行 Lua 腳本時，請求以事件迴圈為單位合併。有多個工作行程時，每個工作行程會為到達它的每一組並行請求各執行一次端點。

使用能執行 Lua 腳本的 Redis 時，分散在多個行程中的一組請求，會在其中任何一個請求拿到回應之前，在 Redis 中以單一腳本關閉：從那時起到達的請求，不論在哪個行程，都會開始一次新的執行。這次執行要等到關閉之後、分發完回應，才把回應發布到 Redis，保留 2 秒，而且只在有其他行程的請求於它關閉之前加入時才發布：只有這些請求會拿到它。如果關閉這次執行失敗，或總共花費超過 100 ms（包含它的每一次往返，Redis 遺失了腳本時還要再多兩次），回應仍會照常分發，但不會發布任何東西：其他行程中等待這次執行的請求，以及在 Redis 得知它已關閉之前於 Redis 中加入它的請求，都會改為進行一次新的執行。這只在 Redis 保有它的資料時成立：如果 Redis 的狀態倒退回過去，原因可能是它的時鐘被往回調、同時又遺失了一組請求的執行計數器，或是它從較舊的快照還原，或是容錯移轉遺失了它已確認的寫入，那麼已經分發過的一次執行可能在 Redis 中再次開始，而加入它的請求會拿到那個回應。請不要讓 Redis 伺服器的時鐘往回跳（讓 NTP 以漸進方式調整，即 slew），也不要把合併所用的 Redis 從舊的快照還原。Redis 故障期間，每個工作行程只合併它自己的請求，兩個工作行程可能各自為同一組請求執行端點。

### 合併的限制

- **等待中的請求會保有它們的相依項目**。FastAPI 在裝飾器執行之前就會解析端點的相依項目，因此每個等待中的請求都會持有它的 `yield` 相依項目所開啟的東西，例如資料庫連線，直到請求結束；在截止時間過去、它自己執行端點時，也仍然持有。許多等待中的請求可能耗盡連線池。如果端點除了它自己的相依項目所持有的連線之外，還要從那個連線池取得一條連線，它可能會等待一條被等待中的請求所持有的連線，而這些請求同時正在等待它：在連線池逾時或 `wait_timeout` 到期之前，一切都不會有進展。請限制同時到達工作行程的請求數量、設定 `wait_timeout`，或在端點中而不是在相依項目中取得連線。
- **會變更回應的相依項目**。相依項目在 FastAPI 的暫時 `Response` 上設定了狀態碼、標頭或 cookie 的請求，不會被合併。
- **串流回應與檔案回應**絕不會被共用。
- **`Range` 請求與條件式請求**絕不會被合併。
- **請求主體**。64 KiB 只決定請求是否可以被合併；它不限制記憶體用量。沒有 `Content-Length` 的請求（例如透過 HTTP/2 送出的請求），它的主體會在大小得知之前，就由 `request.body()` 完整讀入記憶體。請在請求進入的地方，也就是你信任的代理上，限制請求主體的大小。
- **多個工作行程**。沒有 Redis 的 `storage_backend` 時，每個工作行程只合併它自己的請求：有 N 個工作行程時，一波相同的請求可能讓端點執行 N 次。

### 跨工作行程與 pod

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

以 `RedisBackend` 或 `AsyncRedisBackend` 作為 `storage_backend` 時，使用同一個 Redis 資料庫、後端的同一個 `prefix`、同一個 `namespace` 與同一個路由的工作行程與 pod 之間，請求也會被合併。執行端點的請求會先在 Redis 中關閉這次執行，讓其他請求不再加入，接著分發它的回應，再把回應發布到 Redis；而在這次執行關閉之前有請求加入的每個行程，會先依自己的設定檢查這個回應，就像檢查自己的回應一樣，再分發給這些請求。無法共用的回應或例外，會以一個訊號的形式送到其他行程，讓它們自己執行端點。使用 `storage_backend` 時必須提供 `namespace`，而且只有在使用 `storage_backend` 時才能提供。`InMemoryBackend` 只在每個事件迴圈之內合併，和沒有 `storage_backend` 時相同。

**Lua 腳本**。在 Redis 中的每個步驟都是一個 Lua 腳本，Redis 執行它時，中間不會穿插其他指令：跨行程合併沒有其他存取 Redis 的方式。回應說它不認得 `EVALSHA` 或 `SCRIPT` 的伺服器（這些指令被重新命名或停用的伺服器）不執行任何腳本：此時會為這個後端物件記錄一次警告，而從那時起，只要這個後端物件還在使用，它就只在每個工作行程之內合併請求，和沒有 Redis 時相同；新的後端物件，例如新啟動的行程所建立的那一個，會再試一次。被 ACL 拒絕的權限（`NOPERM`）或任何其他錯誤，都和其他故障一樣處理（見下文），絕不會被當成不執行腳本的伺服器。`@idempotent` 的鎖會自行判斷同一個後端是否執行腳本，兩者的判斷互不影響。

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

idemptx 只用它確知在每個行程中都相同的部分來編碼回應模型：類別以它的模組與限定名稱，但前提是該模組以這個名稱持有的正是同一個類別（見下文）；`None`、`Any`、`Union` 與 `Literal`；`list[Item]` 或 `Item | None` 這類泛型別名（generic alias），以及 Pydantic 2 的泛型模型，以它們的組成部分；還有中繼資料（metadata）都能編碼的 `Annotated`：`None`、布林值、整數與字串，以及由它們組成的串列、元組、集合與字典；值屬於上述類型的 `annotated_types` 限制條件 `Gt`、`Ge`、`Lt`、`Le`、`Interval`、`MultipleOf`、`MinLen`、`MaxLen` 與 `Len`；以及參數都是這類值、且限制條件只在 `gt`、`ge`、`lt`、`le`、`multiple_of`、`min_length` 與 `max_length` 之中的 pydantic `Field`（在 Pydantic 2 中，其他限制條件，例如 `pattern` 或 `strict`，不會被編碼，浮點數、函式或 `AliasPath` 也不會）。如果 idemptx 無法以這種方式編碼某個路由的回應模型或設定，這個路由只會在每個事件迴圈之內合併，並記錄一次警告：例如回應模型是在函式中定義的類別、型別別名（`TypeAliasType`，或 `type Items = ...`）、型別變數、以名稱參照的型別（forward reference）或 Pydantic 1 的泛型模型，或是在 `Annotated` 中帶有其他中繼資料（例如序列化器或驗證器）的路由。

類別是依它的模組持有什麼來找到的，而不是依它是怎麼建立的。定義在模組最上層的類別能被找到；由 pydantic 的 `create_model` 建立、且模組以建立時給的名稱持有它的類別也能被找到：`Page = create_model('Page', ...)`，或 `Page = make()`，其中函式 `make` 回傳 `create_model('Page', ...)`（在 Pydantic 1 中，請傳入 `__module__=__name__`，否則它的類別會把 `pydantic.main` 當作自己的模組）。以另一個名稱持有的類別，例如 `Rows = create_model('Page', ...)` 或 `Rows = make()`，則無法找到；由 `class` 陳述式在函式本體中定義的類別（它的限定名稱含有 `<locals>`）也無法找到，即使函式已回傳它、且模組以它的名稱持有它：它的路由只會在每個事件迴圈之內合併。idemptx 會在每個請求時、以及在 Redis 中每次認領之前再檢查一次：從模組改以這個名稱持有另一個類別、或不再持有任何類別的那一刻起，這個路由的請求只會在每個事件迴圈之內合併，而且絕不會加入正在等待另一個行程之執行的一組請求。它無法檢查的是，同一個名稱在每個行程中是否代表同一個類別：參與一次執行的每個行程，從認領到分發最後一個回應為止，都必須以這個名稱持有同一個類別。若要在其他行程仍執行舊類別時更換某個名稱背後的類別（例如在滾動部署中），請一併更改 `namespace`（見上文）。

|  | `@idempotent` | 使用 Redis 的 `@coalesce` |
|---|---|---|
| 用途 | 每個鍵執行一次，並對它的重試重播 | 並行且相同的請求共用一次執行 |
| Redis 故障時 | 請求得到 `500` | 在每個工作行程之內合併，不會出錯 |
| Redis 很慢時 | 請求會等待它 | 每個操作最多等 100 ms，之後視為故障 |
| Redis 存放的內容 | 回應（`key_ttl`）與一把鎖 | 一個認領（3 秒，會續期）、一個計數器、回應（2 秒） |
| 保證 | Redis 正常運作時，同一個鍵不會執行第二次 | 盡力而為（請參閱「新鮮度與適用範圍」） |

**Redis 故障或很慢時**。合併採用 fail-open：Redis 的錯誤，或花費超過 100 ms 的操作，絕不會讓請求失敗，請求會改為在它的工作行程之內合併。每個操作各有自己的 100 ms，涵蓋它所有的往返：認領、輪詢、在分發回應之前關閉執行的步驟，以及分發之後在背景進行的回應發布或執行的釋放。這裡有三件事要分開來看。100 ms 是請求等待這個操作的時間，超過之後請求就放棄它。請求放棄它之後，或這個操作所屬的工作停止之後，idemptx 不會再為它送出新的指令，例如在 `NOSCRIPT` 回覆之後的 `SCRIPT LOAD` 與第二次 `EVALSHA`。idemptx 一旦得知請求已被取消，從那一刻起就不會再為它開始任何 Redis 指令，只會釋放它所認領的執行，或發布它已送出關閉步驟之執行的回應；對於同一組中沒有其他請求能接手的執行，它也會停止續期其認領：它仍會在這 100 ms 之內等待它已送出之指令的回覆，並套用這個回覆，讓它的認領所開始的執行交給同一組請求中的另一個請求，或被釋放。取消若在 idemptx 自己等待的期間到達（等待 Redis、等待一般 `def` 端點的工作執行緒，或等待關閉或交出執行），idemptx 會在請求繼續之前得知這個取消：從那時起，無論取消是否已傳達給請求，都不會再開始任何認領、輪詢或關閉步驟，也不會開始在 `NOSCRIPT` 回覆之後的 `SCRIPT LOAD` 與第二次 `EVALSHA`。執行的認領則另外在它自己的 task 中續期，這個 task 要等 idemptx 得知取消時才會停止，而不是在請求被取消的那一刻就停止：它在這段期間開始的續期，或續期所需的 `SCRIPT LOAD`，仍可能送到 Redis 並續期認領；之後請求會照原本的方式釋放或關閉這次執行，而有請求在等待這次執行的行程會重新認領它，或取得它的回應。`async def` 端點在請求自己的 task 中執行：取消會進入端點的程式碼，idemptx 要等取消從端點拋出之後才會得知；在那之前，端點仍在執行（例如 `finally` 區塊中的清理工作），它的認領也照常續期。有兩種情況維持現狀：端點取消自己的 task 之後正常回傳，此時它的執行仍可能被關閉並發布；以及端點攔下取消、改為拋出其他例外（例如 `HTTPException`），此時 idemptx 只看得到這個例外，並把它當成端點的任何例外處理（若 anyio 取消範圍的取消仍待處理，會在關閉執行之前被取走）。被取消的請求正在執行的一般 `def` 端點會繼續執行到結束，它的回應仍會交給它所在工作行程中同一組的請求，但不會交給其他行程：它的執行既不會被關閉，也不會被發布，它的認領不再續期，並在端點回傳之後被釋放（如果到那時還沒過期）。有請求在等待它的行程，會在它過期或被釋放時（以先發生者為準）重新認領它：因此，在被取消的請求仍在執行端點時，另一個工作行程就可能同時執行這個端點。已經交給 redis-py 的指令則屬於用戶端：它經由用戶端連線池中的一條連線送出，可能依用戶端的 `retry` 設定再送一次，也可能在請求放棄它之後才送到 Redis，而腳本已考慮到這種情況（遲到的認領會開始一次新的執行，絕不會重新開啟已關閉的執行；執行已結束的擁有者所做的寫入不會改變任何東西）。失敗或耗時過久的認領或輪詢會開啟斷路器（circuit breaker），斷路器會在 5 秒內不讓新的認領與輪詢送到 Redis（開啟時記錄一則警告，再次關閉時記錄一則 info 訊息），之後再放行一個操作去探測 Redis。一次執行為了續期、關閉、發布或釋放它的認領而送出的操作，絕不會開啟斷路器，而且在斷路器開啟期間仍會送到 Redis，讓等待這次執行的行程不再等待。執行端點期間終止的行程，會停止續期它的認領（認領每秒續期一次）：最後一次送到 Redis 的續期（可能是行程終止時仍在途中的那一次）的 3 秒後，認領會過期，接著由某個有請求在等待的行程認領這次執行，並執行端點。一組請求最多嘗試在 Redis 中認領執行 3 次；在那之後，它會在自己的工作行程之內執行端點。

**用戶端**。請為同步 `RedisBackend` 的用戶端設定 `socket_timeout`：對一個不再回應的 Redis 所做的呼叫，會一直佔用每個事件迴圈 40 個工作執行緒中的一個，直到逾時為止；把裝飾器套用到沒有設定它的用戶端時，會記錄一則警告。後端可以是 `@idempotent` 所用的那一個，此時合併會共用它的連線池；兩者的鍵彼此分開（`prefix` 之後接 `coalesce:`）。使用 `BlockingConnectionPool` 時，合併的輪詢與 `@idempotent` 的鎖續期會等待同一批連線：請讓合併使用建立在它自己的用戶端上的後端。

**什麼時候划算**。沒有其他請求加入的請求，需要兩次 Redis 往返（一次認領，以及關閉執行的步驟，請求要等它完成才拿到回應），端點執行期間每秒再多一次；有其他行程加入的執行還要多一次，也就是發布它的回應：它自己行程中的請求不等待這一次，但其他行程的請求會等待，它們在發布之後的第一次輪詢拿到回應；Redis 每需要重新載入一個腳本（在重新啟動或 `SCRIPT FLUSH` 之後），還要再多兩次。等待另一個行程中的執行的請求，在前半秒每 10 ms 輪詢一次，之後到 5 秒為止每 50 ms 一次，再之後每 100 ms 一次。執行時間 50 到 100 ms 以上的端點是開始量測的起點，而不是門檻：請比較使用與不使用時的延遲，以及 `DEBUG` 日誌中拿到共用回應的請求比例。

**一個慢的 pod 會拖慢其他 pod**。加入另一個 pod 中的執行的請求，會等待那個 pod。請為端點所呼叫的東西設定它自己的截止時間，因為永遠不返回的端點會讓它的認領一直有效、讓其他行程一直等待；也請設定 `wait_timeout`。

**Redis**。合併需要 Redis 7 或 8，而且是能執行 Lua 腳本的 Redis：認領腳本在寫入之前會讀取 `TIME`，而 Redis 從 7 版起以腳本的效果來複寫它。「Redis 相容性」列出了它需要的權限。對每一組請求，Redis 會存放幾個短期的鍵：這次執行的認領（最多 3 秒，執行期間會續期）、執行的計數器（最後一次寫入後保留 5 秒），以及在有其他行程加入的執行關閉之後，一個之後會被回應取代的標記（最多 3 秒），然後是回應，大小比它的主體與標頭多約三分之一，保留 2 秒。請依你的路由中可能同時進行的最大回應規劃記憶體，並像 `@idempotent` 一樣，在發生逐出時發出警示。

如果在邊緣（edge）合併更適合你，代理與 CDN 也提供這種功能，例如 nginx 的 `proxy_cache_lock`。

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

- **為什麼是 4.5.5**：idemptx 在正常運作時就會取消執行中的 Redis 指令，例如請求結束時仍在等待回覆的鎖續期。在更早的 redis-py 版本中，取消非同步指令可能讓同一條連線上後續的指令讀到它的回覆，使某個請求拿到另一個請求的快取回應（4.2.0 到 4.4.3 以及 4.5.0 到 4.5.3，[CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) 與 [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)），或讓連線無法再使用（4.4.4 與 4.5.4，發生在下文所述、鎖的 `WATCH`/`MULTI` 備援方案上）。
- **Lua 腳本**：鎖的操作以 Lua 腳本執行（`EVALSHA`，以及在伺服器回應 `NOSCRIPT` 時使用 `SCRIPT LOAD`，例如在 `SCRIPT FLUSH` 或重新啟動之後）。只有完全不認得這些指令的伺服器才會改用備援方案，而且只限於鎖：記錄一次警告，並改為執行等效的 `WATCH`/`MULTI`/`EXEC` 交易。拒絕這些指令的 ACL（`NOPERM`）不會被繞過：該操作會拋出例外。下方的「ACL 權限」列出 Redis 使用者需要的權限。`@coalesce` 沒有備援方案：請參閱下方它的項目。

  備援方案會在送出某筆交易的 `WATCH` 的那條連線上送出該交易的讀取與指令，否則就完全不送出。如果那條連線在這之間必須重新連線（例如應用程式對用戶端的連線池呼叫了 `disconnect()`），idemptx 會拒絕，因此它拒絕的任何內容都不會在新連線上送出，並從 `WATCH` 開始重新執行該操作。如果連線在交易期間失敗（連線錯誤或逾時，redis-py 在監看期間會為此拋出 `WatchError`），idemptx 也會重新開始。這些連線問題合併計算，最多重新開始三次：第四次會讓該操作拋出 `redis.ConnectionError`，這屬於儲存失敗（請參閱「儲存失敗」）。被監看的鍵有所變更，或應用程式的回應回呼（response callback）拋出的 `WatchError`，都不計入：它們會讓操作重新開始，發生幾次就重來幾次，和以前一樣。這個 `redis.ConnectionError` 並不代表沒有寫入任何東西：先前送出的每一個 `MULTI` ... `EXEC`，都可能已經在它自己的 `WATCH` 之下、在那個 `WATCH` 的連線上執行，只是回覆遺失了（每次回覆都遺失時最多四個，每個 `WATCH` 一個），因此結果是未知的。

  在交易進行期間，idemptx 會在其連線物件上設定 `connect`、`connect_check_health` 與 `retry`：連線會拒絕重新連線，用戶端的重試策略也不參與，因此 redis-py 不會自行再次送出交易的任何指令（從 redis-py 5.0.2 起，對 `WatchError` 或任何例外重試的用戶端，會在 `EXEC` 發現被監看的鍵已變更之後，在沒有 `WATCH` 的情況下再次送出 `MULTI` ... `EXEC`）。這也會改變交易期間 redis-py 把哪些錯誤轉成 `WatchError`：監看期間的連線錯誤或逾時都會被轉換，不論用戶端的策略列出了哪些錯誤，因此例如即使用戶端只對 `TimeoutError` 重試，在那時遺失回覆也算一次連線問題，會讓操作重新開始。其他錯誤如何傳出則取決於 redis-py：在 `MULTI` ... `EXEC` 執行之後，應用程式的回應回呼所拋出的 `ValueError` 只會傳出一次，而交易也只生效一次。其餘部分交由 redis-py 處理：設定新連線的指令、應用程式的連線回呼（connect callback）所送出的指令、結束交易的 `UNWATCH`，以及連線回到連線池之後用戶端的重試策略。你自己的 `connection_class` 必須像 redis-py 的連線一樣，只透過 `connect` 與 `connect_check_health` 連線，並允許在其物件上設定這些方法與 `retry`。如果無法設定，該操作會在送出交易的任何內容之前拋出 `TypeError`；此時請求可能已經持有它的鎖（以不需要交易的 `SET NX` 取得），並在確認或釋放鎖時失敗，這時鎖會保留到其 `lock_ttl` 到期為止，和任何儲存失敗一樣。

  不支援在交易進行期間變更用戶端的重試策略：請在沒有鎖操作進行時，才對用戶端呼叫 `set_retry()`。`set_retry()` 也會把策略設定到使用中的連線上，因此在交易期間呼叫時，新策略會套用到交易剩下的步驟，並在交易結束後保留下來。每一次拒絕仍然會被計入，即使新策略把它轉成 `WatchError` 也一樣，而這時被監看的鍵有所變更也可能被計入：新策略在把控制權交回之前，可能已經遇到好幾次拒絕，每一次都會計入，因此操作可能更早放棄。不過，在策略變更的那一筆交易中，連線失敗（連線錯誤或逾時）可能不會被計入，因此操作可能重新開始超過三次：「最多重新開始三次」的上限，只在用戶端設定維持不變的期間成立。對任何例外都無限重試的新策略，可能讓操作卡在用戶端自己的重試裡，idemptx 無法介入，這個設定對任何指令都是如此。
- **ACL 權限**：idemptx 只使用以其 `prefix`（預設為 `idempotency:`）開頭的鍵。它會執行 `GET`、`SET`、`DEL`、`PEXPIRE` 與 `EXISTS`，其中部分在它的 Lua 腳本內執行（Redis 也會依使用者的權限檢查腳本所執行的指令），並以 `EVALSHA` 與 `SCRIPT LOAD` 執行這些腳本。給 idemptx 使用的 Redis 使用者需要以下權限，不需要其他權限（請換成你自己的密碼，並在鍵模式中使用你的 `prefix`）：

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  在不支援 Lua 腳本的伺服器上，鎖的備援方案會執行 `WATCH`、`MULTI`、`EXEC` 與 `UNWATCH`，而不是腳本，因此需要以 `+watch +multi +exec +unwatch` 取代 `+evalsha +script|load`。這些是 idemptx 本身的指令。redis-py 建立連線不需要其他權限（`AUTH` 與 `HELLO` 不需要任何權限）。redis-py 5 以後的版本還會送出 `CLIENT SETINFO`，被拒絕時會忽略；此時 Redis 會把這次拒絕記錄在 `ACL LOG` 中，加上 `+client|setinfo` 即可避免。以 0 以外的資料庫、`client_name` 或 `health_check_interval` 建立的用戶端，還分別需要 `+select`、`+client|setname` 或 `+ping`。你的應用程式以同一個用戶端所做的其他任何操作，都需要各自的權限。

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
- **使用 Redis `storage_backend` 的 `@coalesce`** 同樣執行 Lua 腳本，而且只執行 Lua 腳本：沒有交易，在不支援 Lua 腳本的伺服器上也沒有備援方案，此時它只在每個工作行程之內合併（記錄一次警告；請參閱「跨工作行程與 pod」）。它只使用後端 `prefix` 之下的鍵，執行 `EVALSHA`、`SCRIPT LOAD`（在伺服器回應 `NOSCRIPT` 時），並在它的腳本中執行 `GET`、`SET`、`DEL`、`PEXPIRE`、`EXISTS`、`TYPE`、`STRLEN`、`PTTL` 與 `TIME`：供它使用的 Redis 使用者，除了上述權限之外，還需要 `+type +strlen +pttl +time`。它不需要 `INCR`，也不需要 `WATCH`、`MULTI` 或 `EXEC`。被拒絕的指令會讓操作失敗，而合併會像處理任何 Redis 故障一樣處理它，絕不會當成不執行腳本的伺服器：例如缺少 `SCRIPT LOAD` 時，合併可以正常運作，直到伺服器遺失它的腳本（重新啟動、`SCRIPT FLUSH`），之後每個需要重新載入腳本的操作都會失敗。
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

- **Request 參數**：端點需要一個型別註記為 `Request` 的參數，名稱不拘。`async def` 與一般 `def` 端點都支援（一般函式和在 FastAPI 中一樣，在執行緒池中執行）。
- **回傳值**：你回傳的 `Response` 會原樣快取。其他任何值（dict、list、Pydantic 模型）會由裝飾器以 FastAPI 的方式序列化，使用路由的 `response_model`（及其 `response_model_include` / `exclude` / `by_alias` / `exclude_*` 選項）、`response_class` 與 `status_code`。由端點（`response: Response`）或其相依項目在 FastAPI 的暫時 `Response` 上設定的狀態碼、標頭與 cookie，會完全依照 FastAPI 的方式套用，而且在那裡設定的 5xx 不會被快取。為了在端點沒有宣告那個回應時也能取得它，裝飾器會在 FastAPI 檢查的函式簽章中加入一個隱藏的僅限關鍵字參數（`_idemptx_response`，如果端點已經有同名的參數，則加上數字後綴）；它不會出現在 OpenAPI schema 中。和 FastAPI 一樣，當端點自己回傳 `Response` 時，對那個暫時回應所做的變更會被忽略。被裝飾的函式一律是協程函式（coroutine function），端點是一般 `def` 時也一樣，因此直接呼叫它會回傳一個協程。await 這個協程會得到 `Response`；如果在被裝飾的函式自己的路由之外呼叫它，端點回傳的值若不是 `Response`，會以一般 JSON 輸出。例外是 `required=False` 且請求沒有 `Idempotency-Key` 的情況：此時端點會在不加鎖也不快取的情況下執行（請參閱 `required`），而 await 得到的是端點自己的回傳值，原封不動，例如一個 `dict`。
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

鎖是一種租約：除非持有它的請求及時續期，否則它只存活 `lock_ttl`。idemptx 只在請求的租約有效時才啟動端點，但租約無法讓端點的副作用恰好只發生一次。如果某件事絕不能發生兩次（向信用卡請款、出貨），請同時在儲存該副作用的系統中強制保證，例如在同一個資料庫交易中對冪等鍵設定唯一約束（使用 `key_scope` 時，則是對鍵加上範圍中的身分，例如租戶 ID，一起設定），或使用由該系統檢查的 fencing token。

- **鎖遺失時，第二個請求就能執行**。如果鎖在端點執行期間消失，以同一個鍵重試會在同一時間再次執行端點。以下情況會發生這種事：Redis 遺失了鎖（未啟用持久化而重新啟動、容錯移轉到尚未收到該鎖的副本、在 `maxmemory` 下被逐出）、Redis 無法連線的時間超過鎖的剩餘存活時間、有其他東西刪除了鎖，或行程停滯（長時間暫停、事件迴圈被阻塞、Redis 連線停滯）過久而來不及續期租約。idemptx 會記錄遺失的鎖（`Lost idempotency lock ...`），而遺失鎖的請求，在另一個請求持有鎖或已儲存回應時，不會儲存自己的回應。若要避免 Redis 逐出鎖，請參閱 [Redis 相容性](#-redis-相容性)中的「記憶體上限與逐出」。
- **端點開始前的最後一次檢查只在本地進行**。請求在啟動端點之前，會向後端確認它的鎖。一般 `def` 端點若之後還要等待工作執行緒，在取得執行緒時會再檢查一次，但只依據請求自己所知道的資訊：它最後一次續期成功的時間，以及是否有某次續期發現鎖已不存在。在這之間從 Redis 刪除的鎖，在那裡不會被察覺。
- **`wait_timeout=0`（預設）絕不會第二次取得同一個鍵**。如果租約在端點開始前就遺失，請求會重播已儲存的回應，或回應 `409`。`wait_timeout` 只限制一個請求等待另一個請求的時間上限；它不會提前中止後端呼叫（請參閱 [Redis 相容性](#-redis-相容性)中的「重試與逾時」）。
- **回覆遺失時，結果無法得知**。拋出例外、或回報沒有做任何變更的快取寫入或釋放，並不能證明什麼都沒有改變：回覆遺失的那個指令，可能已經儲存了回應，或釋放了鎖。請求結束時釋放或保留鎖是盡力而為，請求最多等待 5 秒。
- **`key_ttl` 從最後一次成功寫入起算**。如果 Redis 用戶端重試一個回覆遺失的快取寫入，而這次重試在第一次嘗試所儲存的回應過期之後才到達 Redis，它會再次儲存回應，並維持完整的 `key_ttl`，除非屆時有另一個請求持有這個鍵或已儲存回應。只要有一次重試因為用戶端的重試與退避或行程停滯，延遲超過 `key_ttl` 的剩餘時間，就會發生這種情況，因此任何 `key_ttl` 都可能發生，包括預設的 3600 秒：idemptx 不限制快取寫入所花的時間。
- **自訂後端**必須遵守 `idemptx.backend.base`（[原始碼](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)）中的鎖契約：以原子操作比對擁有者權杖，並且在同一個權杖已持有鎖時，讓 `acquire_lock` 回傳 `True`，且不延長鎖的期限。否則，`acquire_lock` 指令因回覆遺失而被重試的請求，會因為自己的鎖而得到 `409`。

---

## 📄 授權條款

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
