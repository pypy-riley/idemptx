<!-- source: README.md sha256:c45a7d0b7d49583acb9ea4fe5dc7b3f3a062fed1e5a1dbd0d9127a66229d0af6 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | **日本語** | [한국어](README.ko.md) | [Deutsch](README.de.md)

> この文書は英語版 [README.md](README.md) の翻訳です。内容に相違がある場合は、英語版が優先されます。詳細なドキュメント（`docs/`）は英語版のみです。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> FastAPI のための冪等キー（idempotency key）とリクエストの集約（request coalescing）：`@idempotent` は、決済のような書き込みについて保存したレスポンスを、同じ `Idempotency-Key` を持つリトライにリプレイします。`@coalesce` は、同時に届いた同一の `GET` リクエストに、エンドポイントの 1 回の実行を共有させます。

どちらも、Lua スクリプトを実行するサーバーの Redis をバックエンドにできます。`@idempotent` はロックとキャッシュされたレスポンスを Redis に置き、`@coalesce` は Redis を通じてワーカーや Pod をまたいでリクエストを集約します。Redis がないとき、または Redis に障害が起きたときは、`@coalesce` は各ワーカーの中で集約します。

---

## ✨ 特徴

- ✅ `Idempotency-Key` ヘッダーを標準でサポート
- 🤝 `Idempotency-Key` のない同一の `GET` リクエストが同時に届いたとき、それらにエンドポイントの 1 回の実行を共有させる、オプションの `@coalesce`（各ワーカーの中で、または Lua スクリプトを実行する Redis を通じてワーカーや Pod をまたいで）
- 🔒 Redis によるロックで二重実行を防止
- ⚡️ 同期・非同期バックエンドに対応し、自動で判別
- 🧠 リクエストシグネチャの検証（メソッド + パス + ソート済みクエリ + ボディ。デフォルトでは `Authorization` と `Cookie` ヘッダーも対象）
- 👥 異なるユーザーやテナントのキーを分けておく、オプションの `key_scope`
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

Python 3.11 以上と FastAPI 0.130.0 以上（したがって Pydantic 2）が必要で、redis-py `>=4.5.5,<9` と AnyIO `>=4.10.0,<5` がインストールされます。サポートする Redis サーバーと、注意が必要なクライアント設定については、[Redis との互換性](#-redis-との互換性)を参照してください。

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

クライアントは、操作ごとに新しいランダムな値（UUID v4 など）を `Idempotency-Key` ヘッダーで送り、その操作をリトライするたびに、同じキーで同じリクエストを送ります。キーを予測できる値にしてはいけない理由は、[Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英語）の「Isolation between users」を参照してください。

上のクライアントは redis-py のデフォルトのままで作成されています。本番環境では、接続タイムアウト、読み取りタイムアウト、リトライ回数の上限を自分で設定してください。[Redis との互換性](#-redis-との互換性)を参照してください。

---

## 💡 サンプル

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) は、Docker Compose で Redis とともに動作する決済 API で、ドキュメントが決済向けに推奨する設定を使っています。`docker compose up --build` で起動してから、デモの `python3 client.py` を実行してください。デモは、決済をリトライし、その冪等キーを別の決済に再利用し、まだ処理中の決済をリトライし、冪等キーなしで決済を送信して、各レスポンスと、各決済が何回課金されたかを表示します。各レスポンスと各設定については、サンプルの README で説明しています。

---

## 📚 ドキュメント

この README は概要です。詳細は [`docs/`](https://github.com/pypy-riley/idemptx/blob/main/docs/README.md)（英語）の各ページにあり、これらのページは英語版のみです。

| ページ | 内容 |
|---|---|
| [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英語） | `@idempotent` のすべてのオプション、`key_ttl` の選び方、ロック、ストレージ障害、ログ出力 |
| [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英語） | ユーザーやテナントごとにキーを分ける |
| [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英語） | `@coalesce`：同時に届いた同一のリクエストでエンドポイントの 1 回の実行を共有する |
| [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英語） | サポートするバージョン、ACL の権限、クライアントのタイムアウトとリトライ、メモリとエビクション |
| [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英語） | 何がキャッシュされリプレイされるか、ユーザー間の分離、ロックが保証しないこと |

---

## 🚦 エラーレスポンス

`@idempotent` は、問題を例外の送出によって報告します。`install_exception_handlers(app)` は、それらの例外に対して IETF のドラフト [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) が推奨するステータスコードで応答するハンドラーを登録します。これを登録しない場合、FastAPI はそれらを処理されないエラーとして扱い、クライアントは `500 Internal Server Error` を受け取ります。

| 状況 | 例外 | ステータス | 追加のヘッダー |
|---|---|---|---|
| `Idempotency-Key` ヘッダーがない（かつ `required=True`） | `MissingKeyException` | `400` | |
| キーがシグネチャの異なるリクエストで再利用された（かつ `validate_signature=True`） | `ConflictRequestException` | `422` | |
| キーがまだ別のリクエストによって処理中 | `RequestInProgressException` | `409` | `Retry-After: 1` |

ボディは FastAPI の通常のエラー形式です（例：`{"detail": "Missing Idempotency-Key"}`）。各例外は `status_code`、`detail`、`headers` も公開しているので、それらから独自のレスポンスを組み立てることもできます。

`key_scope` が送出した `HTTPException` は、そのままクライアントに届きます。それ以外の例外を送出するか、有効なスコープ（空白でなく、UTF-8 でエンコードできる文字列）でない値を返すと、リクエストは `RuntimeError` で失敗し、ハンドラーをインストールしているかどうかにかかわらず `500` になります。[`key_scope` によるユーザーやテナントごとのキーの分離](#key_scope-によるユーザーやテナントごとのキーの分離)を参照してください。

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
    key_scope=user_scope,
)
```

この例では、すべてのオプションを `idempotent()` の引数の順に並べています。最後の `key_scope` は名前でしか渡せません。`user_scope` は、[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英語）にあるような関数を表しています。

`storage_backend` は必須です。そのほかのオプションと、それぞれのデフォルトは次のとおりです（上の例では、いくつかを別の値にしています）。

| オプション | デフォルト | 制御する内容 |
|---|---|---|
| `key_ttl` | `3600` | キャッシュされたレスポンスの有効期間（秒）。 |
| `required` | `True` | リクエストに `Idempotency-Key` が必須かどうか。`False` の場合、キーのないリクエストについて、`@idempotent` はロックを取得せず、レスポンスもキャッシュしません。 |
| `wait_timeout` | `0` | 同じキーのロックを別のリクエストが保持しているときに、リクエストが最大でどれだけ待つか（秒）。`0` は待ちません。 |
| `validate_signature` | `True` | リクエストのハッシュ（メソッド、パス、クエリパラメーター、ボディ、`signature_headers`）を、そのキーに保存されたものと比較するかどうか。 |
| `signature_headers` | `('authorization', 'cookie')` | ハッシュに含めるリクエストヘッダー。 |
| `cache_status_codes` | `range(100, 500)` | レスポンスがキャッシュの対象になりうるステータスコード。デフォルトには 5xx は含まれません。 |
| `lock_ttl` | `30` | リクエストが自分のキーに対して保持するロックの有効期間（秒）。リクエストはロックの更新を試みるので、エンドポイントは `lock_ttl` より長く実行できます。 |
| `on_cache_error` | `'hold_lock'` | レスポンスの保存が確認できなかったときに、リクエストが自分のロックをどう扱うか。`'hold_lock'` は `lock_ttl` の期限が切れるまでロックを保持しようとし、`'release_lock'` はすぐに解放しようとします。 |
| `key_scope` | `None` | リクエストのスコープを返す関数。スコープは、認証済みのユーザーやテナントの ID などです。`None` の場合、リクエストにスコープはありません。 |

各オプションの詳しい説明は [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英語）を参照してください。

### `key_ttl` の選び方

`key_ttl` は、キャッシュされたレスポンスの有効期間です。レスポンスがキャッシュからなくなった後に同じ `Idempotency-Key` を再利用するリクエストは、エンドポイントを再度実行する可能性があります。クライアントがリクエストを再送する可能性のある時間より長い `key_ttl` を選んでください。デフォルトは 1 時間です。決済や注文のように 2 回実行されてはならない操作には、24 時間を推奨します。[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英語）では、その理由と、`key_ttl` に必要な Redis のメモリの見積もりを説明しています。

### `key_scope` によるユーザーやテナントごとのキーの分離

`key_scope` を使わない場合、メソッド、パス、`Idempotency-Key` が同じリクエストは、誰が送ったものであっても、1 つのロックと 1 つのキャッシュされたレスポンスを共有します。`key_scope` には、リクエストのスコープを返す関数を渡します。スコープは文字列で、たとえば認証済みのユーザーを表す `user-v1:<id>` です。スコープの異なるリクエストがロックやキャッシュされたレスポンスを共有することはありません。

- **認証済みで安定したアイデンティティを返す**。スコープは認証が検証したものから導き、クライアントが自由に設定できるものからは決して導かないでください。リトライのたびに同じで、ほかの人に割り当てられることのない ID を使ってください。リクエストにアイデンティティがない場合は、例外を送出してください。共有の値にフォールバックしてはいけません。
- **各リクエストの認証と認可は、依存関係かミドルウェアで行う**。エンドポイントの本体では行わないでください。リプレイされたレスポンスを受け取るリクエストや、`@coalesce` が共有するレスポンスを受け取るリクエストでは、エンドポイントは実行されません。スコープはリクエストをグループに分けるだけで、認可はしません。

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英語）には、例、この関数のすべてのルール、`key_scope` を有効化、変更、無効化する前にすべきことがあります。

### ロックと同時実行

リクエストは、エンドポイントを実行する前に自分のキーのロックを取得し、エンドポイントの実行中は定期的にロックの更新を試みるので、エンドポイントは `lock_ttl` より長く実行できます。[Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)（英語）では、ロックの期限が切れたとき、リクエストがキャンセルされたとき、クライアントが切断したときに何が起こるかを説明しています。ロックはリースであり、エンドポイントの副作用が厳密に 1 回だけ起こることを保証するものではありません。[ロックの既知の制限](#ロックの既知の制限)を参照してください。

### ストレージ障害

ストレージバックエンドの呼び出しが例外を送出した場合、idemptx はその結果を失敗ではなく不明として扱います。コマンドは実行されていて、応答だけが失われた可能性があるからです。レスポンスの保存が確認できなかった場合でも、クライアントはレスポンスを受け取ることがあります。`on_cache_error` が制御するのは、リクエストがロックをまだ保持している場合に、そのロックをどう扱おうとするかだけです。[Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures)（英語）では、それぞれの場合を説明しています。

### ログ出力

idemptx は、失われたことがわかったロック、確認できなかったキャッシュへの書き込み、無効なスコープなど、注意が必要なことを、`idemptx` ロガーとその配下のロガーの警告およびエラーとして報告します。[Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging)（英語）には、logging を設定していないアプリケーション向けの最小限の設定があります。

---

## 🤝 Idempotency-Key のない同時リクエストの集約

`@coalesce()` を使うと、`Idempotency-Key` のない同一の `GET` リクエストや `HEAD` リクエストが同時に届いたとき、それらはエンドポイントの 1 回の実行を共有できます。そのうちの 1 つがエンドポイントを実行している間、同じキーを持つほかのリクエストは、エンドポイントを再度実行する代わりに、それを待って、そのレスポンスのコピーを受け取ることができます。レポートや別のサービスの呼び出しのように実行に時間やコストのかかるエンドポイントで、多くのクライアントが同時に同じものを求める場合のためのものです。ルートごとのオプトインです。

- **キャッシュでも、書き込みの重複を排除する手段でもない**。決済のような書き込みが 2 回起きるのを防ぐことはできません。書き込みのリトライには `@idempotent` を使ってください。
- **ベストエフォートである**。レスポンスを共有できない場合、待っていた実行が例外を送出した場合、または自分の `wait_timeout` が過ぎた場合、待機中のリクエストは自分でエンドポイントを実行することがあります。いずれの場合も、`@coalesce` が独自のエラーを生じさせることはありません。
- **各イベントループの中で働く**。通常は、各ワーカープロセスの中でということです。Lua スクリプトを実行するサーバーの Redis を `storage_backend` に使うと、集約（coalescing）の範囲を、ワーカーや Pod をまたいで広げることができます。[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英語）を参照してください。
- **読み取りは、重なった書き込みを反映しないことがある**。クライアントが書き込んだばかりのデータを読むには、集約されないリクエストを送ってください。
- **レスポンスを変えるものは、すべてキーに残す**。デフォルトでは、キーにはすべてのリクエストヘッダーとクエリ文字列が含まれます。レスポンスが依存するヘッダー（`ignore_headers`）やクエリパラメーター（`key_func`）を除外しないでください。クエリに含まれる認証情報も同じです。ヘッダーにないアイデンティティは、`key_scope` でキーに入れてください。`public=True` は、エラーレスポンスも含めて、誰に対しても同じになるレスポンスにだけ使ってください。
- **プロセスをまたいで集約する場合、`namespace` は idemptx から見えない違いを区別しなければならない**。アプリケーション、そのデータソース、デプロイのリージョンと環境、レスポンス形式のバージョンです。

そのほかの内容は [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英語）にあります。各節は次のとおりです。

- <a name="できることできないこと"></a>[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)（英語）
- <a name="例"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)（英語）
- <a name="どのリクエストが同じとみなされるか"></a>[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)（英語）
- <a name="どのレスポンスが共有されるか"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)（英語）
- <a name="待機期限キャンセル"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)（英語）
- <a name="idempotent-との併用"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)（英語）
- <a name="鮮度と適用範囲"></a>[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)（英語）
- <a name="集約の制限事項"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)（英語）
- <a name="ワーカーと-pod-をまたいだ集約"></a>[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英語）

---

## 🔀 非同期 Redis バックエンド

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

このクライアントも redis-py のデフォルトのままで作成されています。本番環境で設定すべきことは、[Redis との互換性](#-redis-との互換性)を参照してください。

---

## 🧩 Redis との互換性

| サポート | CI でのテスト |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、5.x・6.x・7.x の最新版、およびバージョン範囲で許される最新リリース |
| Lua スクリプトを実行する Redis サーバー 7.x、8.x | `redis:7-alpine` と `redis:8-alpine`、スタンドアロン構成 |
| バックエンド | `RedisBackend`（同期）と `AsyncRedisBackend`（`redis.asyncio`） |
| クライアント設定 | RESP2 と RESP3（`protocol=2` / `3`）、`decode_responses` のオン・オフ |

idemptx は、渡されたクライアントの設定を行いません。プロトコル、リトライ、タイムアウト、コネクションプールをどうするかは、利用者に委ねられています。そのため、次のことは自分で設定する必要があります。

- **タイムアウトとリトライ**。`socket_connect_timeout`、`socket_timeout`、および回数に上限のある `retry` を、クライアントに自分で設定してください。それらの値は、失敗するコマンドが、すべてのリトライを含めて `lock_ttl / 3`（デフォルトの `lock_ttl` では 10 秒）以内に余裕をもって終わるように選んでください。redis-py のデフォルトはバージョンによって異なり、デフォルトによってはコマンドが無期限に待つことがあります。「クイックスタート」と「非同期 Redis バックエンド」のクライアントは、そのデフォルトのままです。
- **メモリ**。idemptx が使う Redis では `maxmemory-policy noeviction` を使ってください。それ以外のポリシーでは、Redis が `maxmemory` に達すると、ロックやキャッシュされたレスポンスがエビクションされる可能性があります。`maxmemory` は十分な余裕を持たせて設定し、メモリがなくなるよりかなり前にアラートを出してください。`noeviction` では、メモリがいっぱいになった Redis は、代わりに新しいロックやレスポンスを拒否します。
- **テストもサポートもしていないもの**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis パーサー、クライアントサイドキャッシュ。バックエンドの `prefix` には `{` と `}` を使わないでください。

Redis はレスポンスのボディとヘッダーを保存し、そこには `Set-Cookie` が含まれることがあるので、Redis へのアクセスを制限してください。[Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英語）には、各項目の詳細、そのようなクライアントの設定例、idemptx が必要とする ACL の権限があります。[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英語）では、確保すべきメモリを見積もっています。[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英語）には、独自のストレージバックエンドが従うべき契約があります。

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

- **リトライが必ず最初のレスポンスを受け取るわけではない**。デフォルトでは 5xx レスポンスはキャッシュされません。また、送出された例外、`StreamingResponse`、`FileResponse` は、`cache_status_codes` の設定にかかわらず、決してキャッシュされません。レスポンスがキャッシュされなかった場合は、リトライがその操作と副作用を繰り返すことに備えてください。
- **`key_scope` を使わない場合、メソッド、パス、`Idempotency-Key` が同じリクエストは、誰が送ったものであっても、1 つのロックと 1 つのキャッシュされたレスポンスを共有する**。シグネチャのチェックは有効のままにし（`validate_signature=True`、デフォルト）、誰がリクエストしているかを示すヘッダーと、レスポンスが依存するヘッダーをすべて `signature_headers` に入れてください。デフォルトは `authorization` と `cookie` だけです。
- **アップグレードや `key_scope` の変更によって、保存用のキーやシグネチャが変わることがある**。0.2.x に、それ以降のバージョンと同じリクエストを同時に処理させてはなりません。[変更履歴のアップグレード手順](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)に従ってください。サーバーやミドルウェアが、すべて小文字ではないヘッダー名をアプリケーションに渡す場合は、0.4.1 より前のバージョンからアップグレードする前に、[変更履歴の 0.4.0 からのアップグレードの説明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)を読んでください。エンドポイントに `key_scope` を設定する、それが返すものを変える、またはそれを取り除く前には、[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英語）を読んでください。

そのほかの内容は [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英語）にあります。

### ロックの既知の制限

`Idempotency-Key` があっても、エンドポイントの副作用が厳密に 1 回だけ起こるようになるわけではありません。ロックはリースです。保持しているリクエストが期限内に更新しない限り、`lock_ttl` の間だけ有効であり、エンドポイントの実行中に失われることがあります（Redis の再起動、フェイルオーバー、エビクション、あるいはプロセスやその接続の停止）。その場合、最初のリクエストがまだ実行中であっても、リトライがエンドポイントを再度実行することがあります。決して 2 回起きてはならないこと（カードへの請求、注文の発送）は、それを記録するシステムの側でも保証してください。たとえば、同じデータベーストランザクション内で、その操作の ID に一意制約を課します。[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英語）に、それぞれの場合を挙げています。

---

## 📄 ライセンス

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
