<!-- source: README.md sha256:f8abf8a53c20aff668fef596d1a0ae951069fa8dac85be1da69b710ef8d8892b -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | **日本語** | [한국어](README.ko.md) | [Deutsch](README.de.md)

> この文書は英語版 [README.md](README.md) の翻訳です。内容に相違がある場合は、英語版が優先されます。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Python versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> バックエンドを差し替えられる、FastAPI 向けの最小限の冪等性（idempotency）デコレーターです。決済や、安全にリトライできる必要がある API のために設計されています。

重複排除、分散ロック、レスポンスのキャッシュのためのバックエンドとして Redis をサポートしています。

---

## ✨ 特徴

- ✅ `Idempotency-Key` ヘッダーを標準でサポート
- 🔒 Redis によるロックで二重実行を防止
- ⚡️ 同期・非同期バックエンドに対応し、自動で判別
- 🧠 リクエストシグネチャの検証（メソッド + パス + ソート済みクエリ + ボディ。デフォルトでは `Authorization` と `Cookie` ヘッダーも対象）
- ⏳ `wait_timeout` の動作を設定可能
- 🔁 キャッシュからのレスポンスの正確なリプレイ（ボディのバイト列、ステータスコード、ヘッダー）。dict、list、Pydantic モデル、`response_model` を使うルート、ストリーミング以外のあらゆる `Response` に対応
- 🚫 デフォルトでは 5xx レスポンスをキャッシュしないため、一時的なエラーの後のリトライが成功しうる
- 🧵 `async def` と通常の `def` のエンドポイントの両方で動作
- 🔢 テストやローカル利用のためのインメモリバックエンド

---

## 📦 インストール

```bash
pip install idemptx
```

Python 3.10 以上が必要で、redis-py `>=4.5.5,<9` がインストールされます。サポートする Redis サーバーと、注意が必要なクライアント設定については、[Redis との互換性](#-redis-との互換性)を参照してください。

---

## 🚀 クイックスタート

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

> ⚠️ エンドポイントには、`Request` 型の注釈が付いた引数が必要です。名前は何でもかまいません（例：`req: Request`）。

クライアントは、操作ごとに新しいランダムな値（UUID v4 など）を `Idempotency-Key` ヘッダーで送り、その操作をリトライするたびに、同じキーで同じリクエストを送ります。キーを予測できる値にしてはいけない理由は、「制限事項」の「ユーザー間の分離」を参照してください。

---

## 💡 サンプル

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) は、Docker Compose で Redis とともに動作する決済 API で、この文書が決済向けに推奨する設定を使っています。`docker compose up --build` で起動してから、デモの `python3 client.py` を実行してください。デモは、決済をリトライし、その冪等キーを別の決済に再利用し、まだ処理中の決済をリトライし、冪等キーなしで決済を送信して、各レスポンスと、各決済が何回課金されたかを表示します。各レスポンスと各設定については、サンプルの README で説明しています。

---

## 🚦 エラーレスポンス

`@idempotent` は、問題を例外の送出によって報告します。`install_exception_handlers(app)` は、それらの例外に対して IETF のドラフト [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) が推奨するステータスコードで応答するハンドラーを登録します。これを登録しない場合、FastAPI はそれらを処理されないエラーとして扱い、クライアントは `500 Internal Server Error` を受け取ります。

| 状況 | 例外 | ステータス | 追加のヘッダー |
|---|---|---|---|
| `Idempotency-Key` ヘッダーがない（かつ `required=True`） | `MissingKeyException` | `400` | |
| キーが異なるリクエストで再利用された | `ConflictRequestException` | `422` | |
| キーがまだ別のリクエストによって処理中 | `RequestInProgressException` | `409` | `Retry-After: 1` |

ボディは FastAPI の通常のエラー形式です（例：`{"detail": "Missing Idempotency-Key"}`）。各例外は `status_code`、`detail`、`headers` も公開しているので、それらから独自のレスポンスを組み立てることもできます。

リクエストは、そのキーに保存されたレスポンスと比較されます。そのため、そのキーを持つ最初のリクエストがまだ実行中のときに送られた異なるリクエストは、`422` ではなく `409` を受け取ります（`wait_timeout` を設定している場合は待機します）。`422` を受け取るのは最初のレスポンスが保存された後です。そのレスポンスがキャッシュされない場合（`cache_status_codes` を参照）、そのリクエストは代わりに新しいリクエストとして実行されます。

> ⚠️ 0.3.0 での動作の変更：異なるリクエストで再利用されたキーは **422** になります。0.2.x にはハンドラーがなく、このプロジェクト自身のテストではこれを 409 に対応付けていました。409 のままにするには、`ConflictRequestException` 用のハンドラーを自分で登録してください。

これらの例外のいずれかに対して自分で登録したハンドラーは、`install_exception_handlers` が登録するハンドラーより優先されます。それらの基底クラスである `IdempotencyException` のハンドラーが優先されるのは、`install_exception_handlers(app)` を呼び出した後に登録した場合だけです。先に登録すると置き換えられます。`Retry-After` の値を変えるには、`RequestInProgressException.default_retry_after`（秒単位）を設定してください。

---

## 🔧 高度な使い方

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

この例では、すべてのオプションを `idempotent()` の引数の順に並べています。

- `key_ttl`（デフォルト `3600`、つまり 1 時間）：完了したレスポンスをリプレイ用にキャッシュしておく秒数です。0 より大きい値でなければなりません。[`key_ttl` の選び方](#key_ttl-の選び方)を参照してください。
- `wait_timeout`（デフォルト `0`）：同じキーのロックを別のリクエストが保持しているとき、最大でこの秒数だけ待機します（0.1 秒ごとに確認します）。そのリクエストのキャッシュされたレスポンスが現れればすぐにリプレイし、そのリクエストがレスポンスをキャッシュせずにキーを解放した場合（失敗した場合や、そのレスポンスがキャッシュされない場合）は、このリクエストがキーを引き継いでエンドポイントを実行します。`0` はただちに `RequestInProgressException`（409）で応答します。待機が終わった時点で別のリクエストがまだロックを保持している場合も同様です。
- `validate_signature`（デフォルト `True`）：リクエストのハッシュをそのキーに保存されたハッシュと比較し、異なる場合は `ConflictRequestException`（422）を送出します。ハッシュの対象は、メソッド、パス、名前順にソートしたクエリパラメーター、ボディの生のバイト列、`signature_headers` に挙げたヘッダーです。`False` にするとハッシュは計算されず、キーを再利用したリクエストは、誰が送ったものであってもキャッシュされたレスポンスを受け取ります。
- `signature_headers`（デフォルト `('authorization', 'cookie')`）：シグネチャに含めるリクエストヘッダーです（大文字と小文字は区別しません）。デフォルトのままなら、キーを再利用した別のユーザーは、最初のユーザーのレスポンスではなく 422 を受け取ります。このリストを絞り込む前に、下記「制限事項」の「ユーザー間の分離」を読み、クライアントが認証に使うほかのヘッダーがあれば追加してください。単一の文字列ではなく、名前のシーケンスでなければなりません。
- `cache_status_codes`（デフォルト `range(100, 500)`、つまり 5xx 以外のすべて）：レスポンスをキャッシュしてリプレイするステータスコードです。それ以外のステータスのレスポンスも返されますが、キャッシュされないため、同じキーでリトライするとエンドポイントが再度実行されます。たとえば `range(200, 300)` は成功のみをキャッシュし、`range(100, 600)` はすべてをキャッシュします。
- `lock_ttl`（デフォルト `30`）：エンドポイントの実行中にリクエストがキーに対して保持するロックの有効期間です（秒単位、0 より大きい値）。ロックは、リクエストが処理を続けている間は `lock_ttl / 3` 秒ごとに更新されるため、エンドポイントは `lock_ttl` より長く実行できます。`lock_ttl` が制限するのは、クラッシュしたり停止したりしたプロセスがキーをブロックし続ける時間だけです。その時間が過ぎると、同じキーでのリトライはエンドポイントを再度実行します。
- `on_cache_error`（デフォルト `'hold_lock'`）：エンドポイントがキャッシュ対象のレスポンスを返したものの、その保存が確認できなかったとき（バックエンドが例外を送出した場合や、その間にリクエストがキャンセルされた場合。下記「ストレージ障害」を参照）に、ロックをどう扱うかを指定します。`'hold_lock'` は `lock_ttl` が切れるまでロックを保持しようとするため、その間のリトライはエンドポイントを再実行せずに `RequestInProgressException`（409）を受け取ります。`'release_lock'` はロックをすぐに解放しようとします（fail-open：レスポンスが実際には保存されていた場合を除き、リトライはエンドポイントを再度実行します）。どちらも、このリクエストがまだ保持しているロックにのみ作用します。
- `required`（デフォルト `True`）：`False` にすると、`Idempotency-Key` ヘッダーのないリクエストは、`MissingKeyException`（400）を送出する代わりに、ロックもキャッシュもせずに通常どおりエンドポイントを実行します。

### `key_ttl` の選び方

リトライが保存済みのレスポンスを受け取れるのは、それがキャッシュされている間、つまり最初のリクエストがレスポンスを保存してから `key_ttl` 秒の間だけです。それより後に同じ `Idempotency-Key` で送られたリクエストは、新しいリクエストとしてエンドポイントを再度実行します。クライアントがリクエストを再送する可能性のある時間より長い `key_ttl` を選んでください。

- デフォルトの 1 時間は、クライアントの自動リトライと、短い障害の後に再送されるリクエスト（たとえば数分間接続が切れたクライアントによるもの）をカバーします。
- 決済や注文のように 2 回実行されてはならない操作には 24 時間を使い、下記のとおりそのための Redis のメモリを確保してください。比較として、Stripe の API v1 は、作成から少なくとも 24 時間が経過した冪等キーを削除します（[Idempotent requests](https://docs.stripe.com/api/idempotent_requests)）。Powertools for AWS Lambda の冪等性ユーティリティは、デフォルトでレコードを 1 時間保持します（[Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)）。

`key_ttl` はエンドポイントごとに設定するため、メモリを余分に使うのは、より長い `key_ttl` を必要とするエンドポイントだけです。

```python
@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60)  # 24 hours
async def create_payment(request: Request):
    return {'status': 'paid'}
```

**メモリ**：Redis は直近 `key_ttl` 秒間にキャッシュされたすべてのレスポンスを保持するため、それらが使うメモリはおよそ次のとおりです。

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

数えるのは、レスポンスを保存するリクエストだけです。リプレイと、キャッシュされないレスポンス（`cache_status_codes` を参照）はメモリを使いません。トラフィックが変動する場合は、レートに `key_ttl` を掛けるのではなく、最も混雑する `key_ttl` の長さの期間にキャッシュされるレスポンス数を数えてください。キャッシュされたレスポンスは、そのボディより多くのメモリを使います。idemptx はボディを base64 エンコードして保存するため、サイズは 4/3 倍になり、それがステータスコード、ヘッダー、リクエストシグネチャとともに JSON レコードに収められます。さらに Redis が各キーに独自のオーバーヘッドを加えます。Redis 7.4 と 8.12 で測定したところ、ボディが 4 KB までのレスポンスは、ボディの 4/3 に最大で約 1 KB を加えた値になりました。たとえば 2 KB の JSON ボディなら 3.6～3.8 KB です。それより大きいレスポンスは、さらに多くのメモリを使いました。Redis のメモリアロケーターが各値をいずれかのサイズクラス（size class）に切り上げるためで、6 KB のボディではボディの 4/3 に 2.1 KB を、64 KB のボディでは 10.8 KB を加えた値になりました。自分のレスポンスが使う量を確認するには、idemptx が保存するキー（デフォルトのプレフィックスでは `idempotency:cache:{...}`）のいくつかに対して `MEMORY USAGE` を実行してください。

ボディが 2 KB で、1 件あたり 4 KB として数えた場合（1 KB = 1024 バイト、1 MB = 1024 KB、1 GB = 1024 MB）：

| 1 秒あたりにキャッシュされるレスポンス数 | `key_ttl=300`（5 分） | `key_ttl=3600`（1 時間、デフォルト） | `key_ttl=86400`（24 時間） |
|---|---|---|---|
| 1 | 1.2 MB | 14 MB | 338 MB |
| 10 | 12 MB | 141 MB | 3.3 GB |
| 100 | 117 MB | 1.4 GB | 33 GB |

ロックが使うメモリはわずかで、処理中のリクエスト 1 件につき小さなキーが 1 つです。見積もりより十分な余裕を Redis に持たせ、Redis が idemptx のキーをエビクションしないようにしてください。[Redis との互換性](#-redis-との互換性)の「メモリ上限とエビクション」を参照してください。

> ⚠️ 0.3.0 での動作変更：0.2.x は、デフォルトでレスポンスを 300 秒間保持していました。最初のリリース候補である 0.3.0rc1 も同じです。新しいデフォルトでは、アップグレードから 1 時間以内に、Redis が保持するキャッシュ済みレスポンスが最大で 12 倍になります。そのための空きがあることを確認するか、`key_ttl=300` を渡して以前のデフォルトを維持してください。

### ロックと同時実行

- リクエストは、エンドポイントを実行する前にそのキー（メソッド、パス、`Idempotency-Key`）のロックを取得し、取得後にもう一度キャッシュを確認します。そのため、その間に保存されたレスポンスがあれば、代わりにそれをリプレイします。
- ロックは、それを取得したリクエストのものです。ロックの期限が切れたリクエストは、キーを引き継いだリクエストのロックを解放することも更新することもできず、そのリクエストが保存するレスポンスを上書きすることもありません。
- エンドポイントの開始前にロックの期限が切れていたことがわかった場合、エンドポイントは実行されません。リクエストは、保存済みのレスポンスをリプレイするか、`wait_timeout` が過ぎるまではキーを再度取得し、それ以外の場合は `RequestInProgressException`（409）で応答します。通常の `def` エンドポイントでは、ワーカースレッドを確保した時点でこれをもう一度確認します。スレッドを待っていた可能性があるためです。
- エンドポイントが戻った後、レスポンスが保存される前にリクエストがキャンセルされた場合は、ストレージのエラーのときと同様に `on_cache_error` が適用されます。実行中にキャンセルされた `async def` エンドポイントは中断され、ロックは解放されるため、リトライで再度実行されます。通常の `def` エンドポイントはワーカースレッド内で中断できません。リクエストは、エンドポイントが戻ってレスポンスを保存するまでロックを保持し、その後で初めてキャンセルを通します。そのレスポンスの保存にかける時間は最大 5 秒で、それを過ぎると `on_cache_error` が適用されます。
- サーバーがリクエストを 1 回キャンセルする場合（シャットダウン時など）のほかに、リクエストを囲む anyio のキャンセルスコープ（cancel scope）がリクエストをキャンセルすることもあります。キャンセルスコープの上に作られたリクエストタイムアウト用のミドルウェアや、`dispatch` が `call_next` を待つのをやめたとき（例：`asyncio.wait_for(call_next(request), timeout)` が `TimeoutError` を送出したとき）の Starlette の `BaseHTTPMiddleware` がそうです。anyio は、ワーカースレッドで実行されているものを中断しません。`run_in_threadpool` も同様です。そのため、そこで待っている `async def` エンドポイントは最後まで実行され、そのレスポンスは `def` エンドポイントのレスポンスと同じように保存されます。このようなミドルウェアがタイムアウトのレスポンスを送信するのは、エンドポイントが戻ってレスポンスが保存された後です。FastAPI 自体も、`def` エンドポイントのスレッドを待ちます。
- uvicorn では、クライアントが切断してもリクエストはキャンセルされません。エンドポイントは最後まで実行されてレスポンスが保存されるため、クライアントのリトライは、エンドポイントの実行中は `409` を、その後はリプレイされたレスポンスを受け取ります。
- ロックはリース（lease）であり、エンドポイントの副作用が厳密に 1 回だけ起こることを保証するものではありません。[ロックの既知の制限](#ロックの既知の制限)を参照してください。

### ストレージ障害

ここでは、ストレージバックエンドが例外を送出した場合（例：Redis に接続できない）に何が起きるかを説明します。例外を送出した呼び出しでも、実際には効果が生じている可能性があります。Redis がコマンドを実行した後、その応答が届く前に接続が切れることがあるからです。そのため idemptx は、そうした呼び出しの結果を失敗ではなく不明として扱います。

- キャッシュの読み取りまたはロックの取得に失敗した場合、例外はそのまま伝播し（`500` になります）、エンドポイントは実行されません。ロックの取得に失敗したときは、エラーの前にバックエンドがロックを取得していた場合に備えて、リクエストは自分のトークンでロックの解放も試みます。これによって、別のリクエストが保持しているロックが解放されることはありません。
- レスポンスの保存に失敗した場合、エラーは traceback 付きでログに記録され、クライアントは `X-Idempotency-Status: new` 付きのレスポンスをそのまま受け取ります。レスポンスが保存されたかどうかは確認できません。保存されている可能性もあり、その場合リトライはそれをリプレイします。保存されていなければ、`on_cache_error='hold_lock'`（デフォルト）では、リクエストは `lock_ttl` が切れるまでロックを保持しようとするため、その間のリトライは `RequestInProgressException`（409）を受け取ります。その後、または代わりにロックの解放を試みる `'release_lock'` の場合はただちに、同じキーでのリトライがエンドポイントを再度実行します。保持も解放も、このリクエストがまだ保持しているロックにのみ作用します。
- そもそもキャッシュされないレスポンス（ステータスが `cache_status_codes` に含まれないもの、またはストリーミングレスポンスやファイルレスポンス）は、バックエンドに書き込まれることはなく、ロックは通常どおり解放されます。
- ロックの更新に失敗した場合、エラーはログに記録され、更新がリトライされます。ロックの解放に失敗した場合、エラーはログに記録され、レスポンスは通常どおり返されます。保持されたままのロックは `lock_ttl` の後に期限切れになります。
- リクエストの終了時にロックを処理する（解放または保持する）ための時間は最大 5 秒です。それを過ぎるとリクエストは先に進み、保持されたままのロックは `lock_ttl` の後に期限切れになります。

### ログ出力

idemptx は、`Lost idempotency lock ...` や保存できなかったレスポンスのように注意が必要なことを、`idemptx` ロガーとその配下のロガー（`idemptx.decorator`、...）の警告とエラーとして報告します。アプリケーションが logging を設定していない場合、Python はそれらを最終手段のハンドラー（last-resort handler）で出力します。出力されるのはメッセージだけで、時刻、レベル、ロガー名は含まれません。uvicorn のデフォルトの logging 設定は、uvicorn 自身のロガーにしか適用されません。アプリケーションの起動時に実行する最小限の設定は次のとおりです。

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🔀 非同期 Redis バックエンド

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis との互換性

| サポート | CI でのテスト |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、5.x・6.x・7.x の最新版、およびバージョン範囲で許される最新リリース |
| Redis サーバー 7.x、8.x | `redis:7-alpine` と `redis:8-alpine`、スタンドアロン構成 |
| バックエンド | `RedisBackend`（同期）と `AsyncRedisBackend`（`redis.asyncio`） |
| クライアント設定 | RESP2 と RESP3（`protocol=2` / `3`）、`decode_responses` のオン・オフ |

idemptx は、渡されたクライアントをそのまま使います。プロトコル、リトライ、タイムアウト、プールを変更することはありません。以下では、それらの設定が idemptx にとって何を意味するかを説明します。

- **4.5.5 である理由**：idemptx は、通常の動作の中で実行中の Redis コマンドをキャンセルします。たとえば、リクエストの終了時にまだ応答を待っているロックの更新です。それより前の redis-py では、非同期コマンドをキャンセルすると、同じ接続上の後続のコマンドがその応答を読んでしまい、あるリクエストが別のリクエストのキャッシュされたレスポンスを受け取ることがあります（4.2.0 から 4.4.3 まで、および 4.5.0 から 4.5.3 まで。[CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) と [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)）。また、接続が使えなくなることもあります（4.4.4 と 4.5.4。後述の `WATCH`/`MULTI` フォールバックの場合）。
- **Lua スクリプト**：ロックの操作は Lua スクリプトとして実行されます（`EVALSHA` で実行し、サーバーが `NOSCRIPT` を返したとき、たとえば `SCRIPT FLUSH` や再起動の後には `SCRIPT LOAD` も使います）。これらのコマンドをまったく知らないサーバーの場合にのみ、フォールバックが使われます。警告が一度だけログに記録され、代わりに同等の `WATCH`/`MULTI`/`EXEC` トランザクションが実行されます。これらのコマンドを拒否する ACL（`NOPERM`）を回避することはなく、その操作は例外を送出します。Redis ユーザーに必要な権限は、下記の「ACL 権限」に挙げています。
- **ACL 権限**：idemptx は、その `prefix`（デフォルトは `idempotency:`）で始まるキーだけを使います。`GET`、`SET`、`DEL`、`PEXPIRE`、`EXISTS` を実行し（その一部は Lua スクリプト内で実行します。Redis はスクリプトが実行するコマンドもユーザーの権限と照合します）、スクリプトを実行するために `EVALSHA` と `SCRIPT LOAD` を実行します。idemptx 用の Redis ユーザーに必要なのは次の権限だけで、それ以外は必要ありません（パスワードは自分のものに、キーパターンは自分の `prefix` に置き換えてください）：

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  Lua スクリプトを使えないサーバーでは、フォールバックがスクリプトの代わりに `WATCH`、`MULTI`、`EXEC`、`UNWATCH` を実行するため、`+evalsha +script|load` の代わりに `+watch +multi +exec +unwatch` が必要です。これらは idemptx 自体が使うコマンドです。接続のために redis-py がそれ以上の権限を必要とすることはありません（`AUTH` と `HELLO` には権限が不要です）。redis-py 5 以降は `CLIENT SETINFO` も送信し、拒否された場合は無視します。このとき Redis は拒否を `ACL LOG` に記録しますが、`+client|setinfo` を付ければこれを避けられます。0 以外のデータベース、`client_name` または `health_check_interval` を指定して作成したクライアントには、それぞれ `+select`、`+client|setname`、`+ping` も必要です。アプリケーションが同じクライアントで行うその他の操作には、それぞれに必要な権限が別途必要です。

  権限が足りなくても、必ずしもエラーレスポンスとして現れるとは限りません。`EVALSHA` がない場合（または、再起動後などサーバーにスクリプトが読み込まれていないときに `SCRIPT LOAD` がない場合）、リクエストはロックを取得しますが、それを更新することも解放することもできません。そのリクエストはエンドポイントの実行前に `500` で失敗し、同じキーでのリトライは `lock_ttl` の期限が切れるまで `409` を受け取り、その後は再び `500` を受け取ります。`DEL` がない場合、レスポンスは通常どおり保存されてリプレイされますが、保存のたびにエラーがログに記録され（`Could not confirm storing the response ...`）、そのロックは `lock_ttl` の期限が切れるまで残ります。
- **`HELLO` をサポートしないサーバーとプロキシ**：redis-py 8 はデフォルトで RESP3 を使い、すべての接続を `HELLO` で開始します。Redis 6 より前のバージョンや、一部のプロキシ、Redis 互換サービスはこれをサポートしていません。その場合、redis-py 8.2 は警告を出して RESP2 にフォールバックしますが、8.0 と 8.1 は `unknown command 'HELLO'` で失敗します。そして、Python 3.10 で pip がインストールするのは 8.1 です（8.2 には Python 3.11 が必要です）。このようなサーバーには、`protocol=2` を指定してクライアントを作成してください：`redis.Redis(host='localhost', port=6379, protocol=2)`（redis-py 5 以降）。
- **redis-py 8 の接続数の上限**：redis-py 8 のクライアントが開く接続は最大 100 本です（`max_connections`。それより前のバージョンには上限がありません）。さらに 1 本を必要とするコマンドは `MaxConnectionsError` でただちに失敗し、これは idemptx にとってストレージ障害です（「ストレージ障害」を参照）。`AsyncRedisBackend` は、同時にクライアントを使うリクエストの数を制限しません（`RedisBackend` は、イベントループごとに最大 40 のワーカースレッドで呼び出しを実行します）。1 つのクライアントで、アプリケーション自身のものも含めて 100 を超えるコマンドが同時に実行されうる場合は、`max_connections` を引き上げるか、`BlockingConnectionPool` を使って余分なコマンドが接続を待つようにしてください。その際は、無期限に待たないよう `timeout` を指定します：

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

- **リトライとタイムアウト**は、redis-py のバージョンとクライアントの作成方法によって異なります（同期・非同期とも同じです。タイムアウトとは `socket_connect_timeout` と `socket_timeout` のことです）：

  | redis-py | リトライ回数、`Redis(...)` | リトライ回数、`Redis.from_url(...)` | 接続・読み取りのタイムアウト |
  |---|---|---|---|
  | 4.5.5–5.x | なし（`retry_on_timeout=True` で 1 回） | なし | なし（無期限に待機） |
  | 6.x、7.x | 3 | なし | なし（無期限に待機） |
  | 8.x | 10 | なし | 5 秒 |

  リクエストは `lock_ttl / 3` 秒ごとにロックを更新します（デフォルトの `lock_ttl=30` では 10 秒）。1 つのコマンドがすべてのリトライを含めてその時間内に余裕をもって終わるように、`socket_timeout` を選んでください。そうしないと、停止した接続がロックの期限切れまで更新を妨げ、その後の同じキーでのリトライがエンドポイントを 2 回目に実行することになります。リトライは、到達できない Redis への呼び出しが失敗するまでの時間も長くします。また、`wait_timeout` が呼び出しを途中で打ち切ることはありません。バージョン間で変わるデフォルトに頼るのではなく、`retry` と `socket_timeout` をクライアントに自分で設定してください。

  リトライは、Redis の再起動やフェイルオーバーのときにも重要です。そのときクライアントのコネクションプールにある接続は閉じられ、リトライがないと、それぞれの接続での最初のコマンドが `ConnectionError` で失敗することがあります。idemptx にとってこれはストレージ障害です（「ストレージ障害」を参照）。リクエストはエンドポイントの実行前に `500` を受け取るため、何かが 2 回実行されることはありませんが、各プロセスは接続が置き換わるまで、いくつかのリクエストに `500` で応答します。テストでは、redis-py 4.5.5、4.6、5.3 の非同期クライアント（5.3 は `Redis(...)` で作成した場合のみ）と、redis-py 8.1 の `redis.asyncio.Redis.from_url(...)` でこれが起きました。同期クライアントは自動的に再接続しました。`ConnectionError` と `TimeoutError` に対してリトライすると、テストしたすべての redis-py バージョンでこれを回避できました。たとえば次のように、20～100 ms の間隔で 2 回リトライします。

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

  非同期クライアントには `redis.asyncio.retry` の `Retry` が、同期クライアントには `redis.retry` の `Retry` が必要です。`Redis.from_url(...)` も同じ引数を受け取ります。`retry_on_error` は省かないでください。redis-py 4.x では、`retry` だけでは失敗を防げませんでした。`socket_connect_timeout` も設定してください。設定しないと、redis-py 8 は接続に最大 5 秒待ちます。

  リトライによって、失敗するコマンドにかかる時間は長くなり、タイムアウトはその合計を制限しません。それぞれのタイムアウトが適用されるのは 1 つのステップだけです。リトライでは再接続が行われ、接続に最大 `socket_connect_timeout`、さらに redis-py が接続の準備のために送る各コマンド（redis-py のバージョンとクライアントの設定に応じて `HELLO`、`CLIENT SETINFO`、`CLIENT MAINT_NOTIFICATIONS`、`SELECT` など）にそれぞれ最大 `socket_timeout` かかり、その後コマンド自体が再び最大 `socket_timeout` 待ちます。上記の設定で、そのコマンドにまったく応答しないサーバーを相手にしたテスト（同期クライアントと非同期クライアントで結果は同じでした）では、サーバーが準備用のコマンドにすぐ応答した場合、テストしたすべての redis-py バージョン（4.5.5、4.6、5.3、6.4、7.4、8.1、8.2）で、コマンドは 3.1 秒後に失敗しました。サーバーが準備用の各コマンドに 0.9 秒後に応答した場合、コマンドが失敗するまでの時間は、redis-py 4.5.5 と 4.6 で 3.1 秒、5.3、6.4、7.4 で 8.5 秒、8.1 と 8.2 で 14 秒（デフォルトの `db=0` ではなく `db=1` の場合は 16.7 秒）でした。これは、デフォルトの `lock_ttl=30` でのロック更新の間隔である 10 秒より長くなっています。redis-py 8.1 と 8.2 はデフォルトで `CLIENT MAINT_NOTIFICATIONS ON` も送り、Redis 7.4 と 8.12 がこれにエラーで応答するにもかかわらず、その応答を待ちます。クライアントでメンテナンス通知（maintenance notifications）を無効にした場合や、サーバーがそのエラーをすぐに返した場合、コマンドは 11.3 秒後（`db=1` の場合は 14 秒後）に失敗しました。失敗するコマンドにかかる時間を、自分のクライアント、ネットワーク、Redis で測定し、上記のとおり、それが `lock_ttl / 3` を十分に下回る時間で終わるように、タイムアウト、リトライ回数、`lock_ttl` を選んでください。
- **メモリ上限とエビクション**：idemptx が保存するすべてのキーには TTL（キャッシュされたレスポンスには `key_ttl`、ロックには `lock_ttl`）があるため、Redis が `maxmemory` に達すると、`noeviction` 以外のどの `maxmemory-policy` でも、`volatile-*` ポリシーを含め、それらのキーがエビクションされる可能性があります。レスポンスがエビクションされると、リトライがエンドポイントを再度実行します。ロックがエビクションされると、最初のリクエストがまだエンドポイントを実行している間に、リトライがエンドポイントを実行します。最初のリクエストは、次の更新の時点でエンドポイントがまだ実行中であれば `Lost idempotency lock ...` をログに記録します。Redis 7.4 と 8.12 を `maxmemory` を超えるまで埋めたテストでは、エビクションを行うすべてのポリシーで保存済みのレスポンスがエビクションされ、`allkeys-lfu` と `volatile-lfu` 以外のすべてのポリシーでは、エンドポイントを実行中のリクエストのロックもエビクションされ、リトライがエンドポイントを 2 回目に実行しました。

  `noeviction` では、Redis はすべてのキーを保持し、代わりにメモリをさらに使う可能性のあるコマンドを拒否します。Redis は `OOM command not allowed when used memory > 'maxmemory'` と応答し、redis-py はこれを `ResponseError` の一種である `OutOfMemoryError` として送出します（redis-py 4.5.5 は通常の `ResponseError` を送出します）。

  - ロックを必要とするリクエストは `500` で失敗し、エンドポイントを実行しません。まだロックを保持しているリクエストのリトライも同じです。Redis はその `SET NX` も拒否するため、`409` ではなく `500` になります。
  - 保存済みのレスポンスは引き続きリプレイされます。
  - すでにエンドポイントを実行中のリクエストはロックを保持し続けます（ロックの更新は引き続き機能します）が、そのレスポンスの保存は失敗します。これはストレージ障害です（上記「ストレージ障害」を参照）。クライアントはそれでもレスポンスを受け取り、エラーはログに記録され（`Could not confirm storing the response ...`）、`on_cache_error` が適用されます。そのため、ロックの期限が切れ、Redis に再び空きができた後に届いたリトライは、エンドポイントを再度実行します。

  したがって、idemptx が使う Redis では `maxmemory-policy noeviction` を使ってください。理想的には idemptx 専用の Redis にします。このポリシーはサーバー全体に適用されるため、エビクションに頼るキャッシュと共有することはできません。`maxmemory` は [`key_ttl` の選び方](#key_ttl-の選び方)の見積もりより十分な余裕を持たせて設定し、`used_memory`（`INFO memory` 内）がそれに達するよりかなり前にアラートを出してください。`evicted_keys`（`INFO stats` 内）は 0 のままでなければなりません。Redis のデフォルトは `noeviction` ですが、キャッシュとして構成されたサーバーはそうでない場合があり、Amazon ElastiCache のデフォルトのパラメーターグループは `volatile-lru` を使います（[Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)）。`CONFIG GET maxmemory-policy` か、利用しているサービスの設定を確認してください。
- **テストもサポートもしていないもの**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis パーサー、クライアントサイドキャッシュ。特に Redis Cluster では、`WATCH`/`MULTI` フォールバックは動作せず、ロックのスクリプトは、リクエストのキャッシュエントリとロックが同じスロット（slot）にあることを必要とします。そのため、キーは冪等キーを `{...}` のハッシュタグ（hash tag）に入れていますが、`{` や `}` を含む `prefix` はこれを壊します。`prefix` には波かっこを使わないでください。

---

## 🔖 インメモリバックエンド（テスト専用）

```python
from idemptx.backend import InMemoryBackend

backend = InMemoryBackend()

@app.post('/example')
@idempotent(storage_backend=backend)
async def create_something(request: Request):
    return {'ok': True}
```

> 注：マルチプロセス環境や本番環境には適していません。

---

## 🔐 レスポンスヘッダー

| ヘッダー | 説明 |
|---|---|
| `Idempotency-Key` | クライアントにそのまま返される |
| `X-Idempotency-Signature` | 競合検出用のリクエストのハッシュ（`validate_signature=False` のときは付かない） |
| `X-Idempotency-Status` | `"hit"`（キャッシュからリプレイ）または `"new"` |

リプレイされたレスポンスには保存時のヘッダーが付くため、`validate_signature` を無効にする前に保存されたものであれば、`X-Idempotency-Signature` が付いていることがあります。

---

## ❗️制限事項

- **Request 引数**：エンドポイントには `Request` 型の注釈が付いた引数が必要です。名前は問いません。`async def` と通常の `def` のどちらのエンドポイントもサポートしています（通常の関数は、FastAPI と同様にスレッドプールで実行されます）。
- **戻り値**：返した `Response` はそのままキャッシュされます。それ以外の値（dict、list、Pydantic モデル）は、デコレーターが FastAPI と同じ方法で、ルートの `response_model`（とその `response_model_include` / `exclude` / `by_alias` / `exclude_*` オプション）、`response_class`、`status_code` を使ってシリアライズします。エンドポイント（`response: Response`）やその依存関係が FastAPI の一時的な `Response` に設定したステータスコード、ヘッダー、Cookie は、FastAPI とまったく同じように適用され、そこで設定された 5xx はキャッシュされません。エンドポイントがそのレスポンスを宣言していなくても取得できるよう、デコレーターは FastAPI が検査する関数シグネチャに、隠しのキーワード専用引数（`_idemptx_response`。エンドポイントに同名の引数がすでにある場合は数字の接尾辞付き）を追加します。この引数は OpenAPI スキーマには現れません。FastAPI と同様に、エンドポイントが自分で `Response` を返した場合、その一時的なレスポンスへの変更は無視されます。デコレートされた関数は、エンドポイントが通常の `def` であっても、常にコルーチン関数です。そのため、直接呼び出すとコルーチンが返されます。それを await すると `Response` が得られます。関数をそのルート以外から呼び出した場合、エンドポイントが返した値のうち `Response` 以外のものは、素の JSON としてレンダリングされます。例外は、`required=False` で、リクエストに `Idempotency-Key` がない場合です。このときエンドポイントはロックもキャッシュもなしに実行され（`required` を参照）、await すると、エンドポイント自身の戻り値（たとえば `dict`）がそのまま得られます。
- **リプレイされる内容**：ボディのバイト列、ステータスコード、ヘッダーがそのまま、元の順序で再現されます（複数の `Set-Cookie` のような重複したヘッダーも含みます）。`Content-Length` だけは保存されず、ボディから再計算されて、保存されたヘッダーの後に付けられます。`StreamingResponse` と `FileResponse` はキャッシュされることがなく、そのまま通過させたうえでエンドポイントごとに一度だけ警告がログに記録されるため、リトライではエンドポイントが再度実行されます。送出された例外（例：`HTTPException`）もキャッシュされません。
- **ステータスコード**：デフォルトでは 5xx レスポンスはキャッシュされないため、リトライは再度実行されます。何をキャッシュするかは `cache_status_codes` で選べます。たとえば `cache_status_codes=range(200, 300)`、すべてをキャッシュするなら `range(100, 600)` です。キャッシュされなかったレスポンスの後や、エンドポイントが例外を送出した後のリトライは、エンドポイントを再度実行するため、最初の試行が失敗する前に行ったこと（たとえば確認が届かなかった課金）を繰り返します。そのような変更を行うサービスが冪等キーに対応していれば `Idempotency-Key` をそのサービスに渡すか、変更を記録する場所で重複を排除してください。
- **リクエストシグネチャ**：メソッド、パス、クエリパラメーター（名前順にソート）、生のボディ、`signature_headers` に挙げたヘッダー（デフォルト：`('authorization', 'cookie')`）が対象です。そのほかのヘッダー（`User-Agent`、トレース ID など）は、リトライのたびに変わることがあります。`validate_signature=False` の場合、シグネチャは計算されず、新しいレスポンスには `X-Idempotency-Signature` が付きません。
- **ユーザー間の分離**：キャッシュキーはメソッド、パス、`Idempotency-Key` だけで構成され、ユーザーは含まれません。2 人のユーザーが同じキーを送ったときに、あるユーザーが別のユーザーのキャッシュされたレスポンス（ボディや `Set-Cookie` も含め、そのままリプレイされます）を受け取らないようにしているのはシグネチャのチェックであり、これは認証情報が `signature_headers` に含まれている場合にしか機能しません：
  - `Cookie` がデフォルトに含まれているのは、Cookie ベースのセッションを `Authorization` と同じように分離するためです。キーを再利用した別のユーザーは、最初のユーザーのレスポンスではなく `ConflictRequestException`（`install_exception_handlers` を使っている場合は 422）を受け取ります。
  - その代償として、`Cookie` ヘッダーが変わったリトライ（たとえば、最初のレスポンスが新しい Cookie を設定した場合や、トラッキング用の Cookie が変わった場合）も `ConflictRequestException`（422）を受け取ります。`signature_headers=('authorization',)` のようにリストを絞り込むこともできますが、その場合は `Idempotency-Key` がユーザー間で決して共有されないようにしなければなりません（たとえば、クライアントがランダムなキーを生成し、再利用しないようにする）。
  - `Authorization` にも同じ代償があります。同じリクエストの 2 回の試行の間にクライアントがアクセストークンを更新すると（OAuth や JWT のクライアントはトークンの期限が切れたときにそうします）、リトライは別の `Authorization` ヘッダーで送られ、同じユーザーからのリクエストであっても `ConflictRequestException`（422）を受け取ります。これを避けるには、トークンが有効なうちは、同じリクエストのすべての試行を同じトークンで送ってください。たとえば、期限が切れそうなトークンは、試行と試行の間ではなく、最初の試行の前に更新します。`signature_headers` から `authorization` を外しても避けられますが、その場合は `Cookie` のときと同じく、`Idempotency-Key` がユーザー間で決して共有されないようにしなければなりません。
  - クライアントが別のヘッダー（API キー、テナントヘッダーなど）で認証する場合は、それを `signature_headers` に追加してください。空のリストや `validate_signature=False` では、分離はまったく行われません。
  - クライアントは、操作ごとにランダムで予測できないキー（UUID v4 など）を生成するべきです。予測できるキー（注文番号など）は、別のクライアントが同じメソッドとパスで使うこともできます。デフォルトの `wait_timeout=0` では、同じキーを持つ 2 つのリクエストのうち 2 番目のリクエストは、最初のリクエストの実行中は `409` を受け取ります。最初のリクエストのレスポンスが保存された後は、その期限が切れる（`key_ttl`）まで、2 つのシグネチャが異なり、かつ `validate_signature` が有効（デフォルト）であれば、2 番目のリクエストは `422` を受け取ります。そうでなければ、最初のリクエストのレスポンスが 2 番目のリクエストにリプレイされます。どちらの場合も、2 番目のリクエストは実行されません。そのため、別のクライアントがキーを先に使うと、そのキーを使うはずだったリクエストは実行されなくなり、後から使ったクライアントは、シグネチャが一致すれば、そのリクエストのレスポンスを受け取ることがあります。これは、キーがユーザー間で共有された場合と同じです。
  - シグネチャに依存しない完全な分離には、キャッシュキーをユーザーまたはテナントごとに区切る必要があり、これは別の機能として計画されています。
- **0.2.x からのアップグレード**：0.3.0 は 0.2.x が保存したレスポンスとロックを読み取らないため、両者に同じリクエストを同時に処理させてはなりません。[変更履歴のアップグレード手順](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)に従ってください。

### ロックの既知の制限

ロックはリースです。保持しているリクエストが期限内に更新しない限り、`lock_ttl` の間だけ有効です。idemptx は、リクエストのリースが有効な間にのみエンドポイントを開始しますが、リースによってエンドポイントの副作用が厳密に 1 回だけ起こるようにすることはできません。決して 2 回起きてはならないこと（カードへの請求、注文の発送）は、その副作用を保存するシステムの側でも保証してください。たとえば、同じデータベーストランザクション内で冪等キーに一意制約をかける、あるいはそのシステムが検証する fencing token を使う、といった方法があります。

- **ロックが失われると、2 つ目のリクエストが実行される**。エンドポイントの実行中にロックが消えると、同じキーでのリトライが、同時にエンドポイントをもう一度実行します。これが起きるのは、Redis がロックを失ったとき（永続化なしでの再起動、ロックを受け取っていなかったレプリカへのフェイルオーバー、`maxmemory` によるエビクション）、ロックの残りの有効期間より長く Redis に到達できないとき、何か別のものがロックを削除したとき、またはリースの更新が間に合わないほど長くプロセスが停止したとき（長い一時停止、ブロックされたイベントループ、停止した Redis 接続）です。idemptx は失われたロックをログに記録し（`Lost idempotency lock ...`）、ロックを失ったリクエストは、別のリクエストがロックを保持しているか、すでにレスポンスを保存している場合には、自分のレスポンスを保存しません。Redis にロックをエビクションさせないようにするには、[Redis との互換性](#-redis-との互換性)の「メモリ上限とエビクション」を参照してください。
- **エンドポイント開始前の最後のチェックはローカルで行われる**。リクエストは、エンドポイントを開始する前にバックエンドでロックを確認します。その後ワーカースレッドを待つ通常の `def` エンドポイントは、スレッドを確保した時点で再度チェックされますが、その根拠はリクエスト自身が知っていることだけです。つまり、最後に更新が成功した時刻と、ロックがなくなっていることをいずれかの更新で検出したかどうかです。その間に Redis から削除されたロックには、そこでは気づきません。
- **`wait_timeout=0`（デフォルト）では、キーを 2 回取得することはない**。エンドポイントの開始前にリースが失われた場合、リクエストは保存済みのレスポンスをリプレイするか、`409` で応答します。`wait_timeout` は、リクエストが別のリクエストを待つ時間の上限を決めるだけで、バックエンドの呼び出しを途中で打ち切ることはありません（[Redis との互換性](#-redis-との互換性)の「リトライとタイムアウト」を参照）。
- **応答が失われると、結果は不明になる**。例外を送出したキャッシュの書き込みや解放、あるいは何も変更しなかったと報告したものも、何も変更されなかったことの証明にはなりません。応答が失われたコマンドによって、レスポンスが保存されたり、ロックが解放されたりしている可能性があります。リクエストの終了時のロックの解放や保持はベストエフォートであり、最大 5 秒かかります。
- **`key_ttl` は最後に成功した書き込みから数えられる**。応答が失われたキャッシュの書き込みを Redis クライアントがリトライし、そのリトライが、最初の試行で保存されたレスポンスの期限が切れた後に Redis に届いた場合、レスポンスは改めて `key_ttl` の全期間にわたって保存されます。ただし、その時点で別のリクエストがキーを保持しているか、レスポンスを保存している場合は除きます。これに必要なのは、クライアントのリトライとバックオフ、あるいは停止したプロセスによって、`key_ttl` の残り時間より長く遅れたリトライが 1 回あることだけです。したがって、デフォルトの 3600 秒を含め、どの `key_ttl` でも起こりえます。idemptx は、キャッシュの書き込みにかかる時間を制限していません。
- **カスタムバックエンド**は、`idemptx.backend.base`（[ソースコード](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)）にあるロックの契約に従わなければなりません。つまり、所有者トークンをアトミックに比較すること、そして同じトークンがすでにロックを保持している場合は、ロックを延長せずに `acquire_lock` が `True` を返すことです。そうしないと、応答が失われたために `acquire_lock` コマンドがリトライされたリクエストが、自分自身のロックのせいで `409` を受け取ります。

---

## 📄 ライセンス

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
