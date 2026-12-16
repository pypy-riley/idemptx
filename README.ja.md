<!-- source: README.md sha256:99a3327da256cacaf1d00981b993e1ff63156f43c1f6f01b82809d2416695571 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | **日本語** | [한국어](README.ko.md) | [Deutsch](README.de.md)

> この文書は英語版 [README.md](README.md) の翻訳です。内容に相違がある場合は、英語版が優先されます。詳細なドキュメント（`docs/`）は英語版のみです。

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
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
- 👥 異なるユーザーやテナントのキーを分けておく、オプションの `key_scope`
- 🤝 `Idempotency-Key` のない同一の `GET` リクエストが同時に届いたとき、それらにエンドポイントの 1 回の実行を共有させる、オプションの `@coalesce`（各ワーカーの中で、または Lua スクリプトを実行する Redis を通じてワーカーや Pod をまたいで）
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
| キーがシグネチャの異なるリクエストで再利用された（かつ `validate_signature=True`） | `ConflictRequestException` | `422` | |
| キーがまだ別のリクエストによって処理中 | `RequestInProgressException` | `409` | `Retry-After: 1` |

ボディは FastAPI の通常のエラー形式です（例：`{"detail": "Missing Idempotency-Key"}`）。各例外は `status_code`、`detail`、`headers` も公開しているので、それらから独自のレスポンスを組み立てることもできます。

`key_scope` が送出した `HTTPException` は、そのままクライアントに届きます。それ以外の例外を送出するか、有効なスコープ（空白でなく、UTF-8 でエンコードできる文字列）でない値を返すと、リクエストは `RuntimeError` で失敗し、ハンドラーをインストールしているかどうかにかかわらず `500` になります。[`key_scope` によるユーザーやテナントごとのキーの分離](#key_scope-によるユーザーやテナントごとのキーの分離)を参照してください。

リクエストは、そのキーに保存されたレスポンスと比較されます。そのため、そのキーを持つ最初のリクエストがまだ実行中のときに送られた異なるリクエストは、`422` ではなく `409` を受け取ります（`wait_timeout` を設定している場合は待機します）。`422` を受け取るのは最初のレスポンスが保存された後です。そのレスポンスがキャッシュされない場合（`cache_status_codes` を参照）、そのリクエストは代わりに新しいリクエストとして実行されます。

> ⚠️ 0.3.0 での動作の変更：異なるリクエストで再利用されたキーは **422** になります。0.2.x にはハンドラーがなく、このプロジェクト自身のテストではこれを 409 に対応付けていました。409 のままにするには、`ConflictRequestException` 用のハンドラーを自分で登録してください。

これらの例外のいずれかに対して自分で登録したハンドラーは、`install_exception_handlers` が登録するハンドラーより優先されます。それらの基底クラスである `IdempotencyException` のハンドラーが優先されるのは、`install_exception_handlers(app)` を呼び出した後に登録した場合だけです。先に登録すると置き換えられます。`Retry-After` の値を変えるには、`RequestInProgressException.default_retry_after`（秒単位）を設定してください。

---

## 🔧 高度な使い方

[Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)（英語）を参照してください。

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

この例では、すべてのオプションを `idempotent()` の引数の順に並べています。最後の `key_scope` は名前でしか渡せません。`user_scope` は、[`key_scope` によるユーザーやテナントごとのキーの分離](#key_scope-によるユーザーやテナントごとのキーの分離)にあるような関数を表しています。

### `key_ttl` の選び方

[Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)（英語）を参照してください。

リトライが保存済みのレスポンスを受け取れるのは、それがキャッシュされている間、つまり最初のリクエストがレスポンスを保存してから `key_ttl` 秒の間だけです。それより後に同じ `Idempotency-Key` で送られたリクエストは、新しいリクエストとしてエンドポイントを再度実行します。クライアントがリクエストを再送する可能性のある時間より長い `key_ttl` を選んでください。

- デフォルトの 1 時間は、クライアントの自動リトライと、短い障害の後に再送されるリクエスト（たとえば数分間接続が切れたクライアントによるもの）をカバーします。
- 決済や注文のように 2 回実行されてはならない操作には 24 時間を使い、下記のとおりそのための Redis のメモリを確保してください。比較として、Stripe の API v1 は、作成から少なくとも 24 時間が経過した冪等キーを削除します（[Idempotent requests](https://docs.stripe.com/api/idempotent_requests)）。Powertools for AWS Lambda の冪等性ユーティリティは、デフォルトでレコードを 1 時間保持します（[Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)）。

**メモリ**：Redis は直近 `key_ttl` 秒間にキャッシュされたすべてのレスポンスを保持するため、それらが使うメモリはおよそ次のとおりです。

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

### `key_scope` によるユーザーやテナントごとのキーの分離

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)（英語）を参照してください。

注意すべき点：

- **リプレイではエンドポイントは実行されない**ので、エンドポイントの本体にあるチェックも実行されません。各リクエストの認証と認可は、リプレイでも実行される依存関係やミドルウェアで行ってください。そうしないと、その後に権限が減らされたリクエスト（たとえば、もう支払いができなくなったトークンを持ち、`signature_headers=()` のリクエスト）が、そのスコープに保存されたレスポンスを受け取り続けます。
- **認証済みで安定したアイデンティティを使う**。スコープは、リクエストが誰のレスポンスを受け取れるかを決めます。スコープは認証が検証したものから導き、クライアントが自由に設定できるヘッダーや引数からは決して導かないでください（テナントヘッダーは、ユーザーがそのテナントに属していることをアプリケーションが確認した後なら使えます）。トークン、メールアドレス、表示名は、変わったり再利用されたりするので使わないでください。ほかの人に割り当てられることのない、安定した ID を使ってください。
- **共有するより失敗させる**。リクエストにアイデンティティがない場合は、例外を送出してください。`None` や空の ID を文字列に埋め込まないでください（`f'user-v1:{None}'` は有効なスコープであり、そうしたリクエストすべてで同じになります）。`'anonymous'` のような共有の値にフォールバックすることもしないでください。

**`key_scope` と `signature_headers`**：スコープの中では、シグネチャのチェックは引き続き適用されるので、変更する理由がない限り、デフォルトの `('authorization', 'cookie')` のままにしてください。デフォルトでは、更新されたアクセストークンで送られたリトライは、`key_scope` を使わない場合と同じく `422` を受け取ります。スコープが認証済みのユーザーであれば、`authorization` を外して `signature_headers=('cookie',)` にし、そうしたリトライが代わりに保存済みのレスポンスを受け取るようにできます。ただしそれは、レスポンスをそのユーザーのどのトークンやセッションに渡してもよい場合に限ります。リトライは、保存されたとおりのレスポンスを、ボディや `Set-Cookie` ヘッダーも含めて受け取るので、権限の少ないセッションや別のデバイスのセッションが、最初のセッションが受け取ったものを受け取ることになります。`cookie` を外すのも同じ条件の場合だけにし、レスポンスが依存するほかのヘッダーは残してください。

**`key_scope` の有効化、変更、無効化**：0.3.x または 0.4.0 から 0.4.1 へ、`key_scope` を設定せず、ほかのオプションも変えずにアップグレードする場合、ヘッダー名がすべて小文字のリクエストは、保存用のキーもシグネチャも変わりません。そうしたリクエストについては、アップグレード済みのプロセスとそうでないプロセスがロックと保存済みのレスポンスを共有するので、1 つずつアップグレードできます。0.4.1 より前の idemptx は、`Idempotency-Key` と `signature_headers` のヘッダーを小文字の名前でしか見つけられませんでした。サーバーやミドルウェアが大文字を含む名前をアプリケーションに渡す場合は、アップグレードする前に[変更履歴の 0.4.0 からのアップグレードの説明](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)を読んでください。0.2.x からのアップグレードは事情が異なります。0.3.0 以降は 0.2.x が保存したレスポンスとロックを読み取らないため、デプロイする前に[変更履歴のアップグレード手順](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)に従ってください。エンドポイントに `key_scope` を設定したり、その戻り値を変えたり、削除したりすると、そのエンドポイントのリクエストのキーが変わります。変更前に送られた試行と、変更後のそのリトライは、ロックも保存済みのレスポンスも共有しなくなるので、リトライはエンドポイントを再度実行します。最初の試行がまだ実行中であってもです。idemptx は 1 つのリクエストを両方のキーで探すことはしません（二重読み取りはしません）。両方をアトミックにチェックすることはできず、スコープなしで保存されたレスポンスには、それが誰のものだったかが記録されていないからです。`lock_ttl` や `key_ttl` が過ぎるのを待っても、変更は安全になりません。リクエストは実行中ずっとロックを保持し、クライアントは `key_ttl` より後にリトライすることもあるからです。したがって：

- エンドポイントを処理するすべてのプロセスを一緒に変更するか、1 つの操作のすべての試行が同じ設定のプロセスに届くようにリクエストをルーティングしてください。設定の異なるプロセスは、互いのロックを認識しません。
- エンドポイントのリクエストが処理中でないときに変更するか、変更前に始まった操作のリクエストを、クライアントがリトライする可能性がある間は、古い設定のプロセスに送り続けてください。
- [ロックの既知の制限](#ロックの既知の制限)で説明しているとおり、2 回起きてはならないことは、それを記録するシステムの側でも防ぎ、エンドポイントを再度実行したリトライがその副作用を繰り返せないようにしてください。操作の一意な ID を同じデータベーストランザクションの中で記録するか、冪等キーに対応した決済プロバイダーに操作の ID を渡します。`Idempotency-Key` をそのまま渡してよいのは、プロバイダーがスコープと同じアイデンティティでキーを分けている場合（たとえばテナントごとにプロバイダーのアカウントがある場合）だけです。複数のテナントが共有するアカウントを通すと、同じキーを送った 2 つのテナントが1 つの操作の結果を受け取ることになります。そうでなければ、テナント間でも操作間でも異なり、試行ごとに変わらない ID を渡してください。たとえば `json.dumps([tenant_id, idempotency_key])` や、クライアントが試行のたびに送る注文 ID です。
- 変更前に始まった操作は、下流に渡していた ID を使い続けます。プロバイダーに渡す値が設定によって変わるなら、`key_scope` を有効にする場合も、無効に戻す場合も、それらの操作のリトライには以前の ID を渡し続けてください。

### ロックと同時実行

[Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)（英語）を参照してください。

### ストレージ障害

[Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures)（英語）を参照してください。

### ログ出力

[Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging)（英語）を参照してください。

---

## 🤝 Idempotency-Key のない同時リクエストの集約

[Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)（英語）を参照してください。

### できること、できないこと

[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)（英語）を参照してください。

`@coalesce()` は、`Idempotency-Key` のない同一の `GET` リクエストや `HEAD` リクエストが同時に届いたとき、それらにエンドポイントの 1 回の実行を共有させます。そのうちの 1 つがエンドポイントを実行している間、同じキーを持つほかのリクエストは、エンドポイントを再度実行する代わりに待機し、それぞれがそのレスポンスのコピーを受け取ります。レポートや別のサービスの呼び出しのように実行に時間やコストのかかるエンドポイントで、多くのクライアントが同時に同じものを求めるときに役立ちます。ルートごとのオプトインです。

- **冪等性ではない**。何もキャッシュされません。レスポンスが配られた後に届いたリクエストは、エンドポイントを再度実行します。決済のような書き込みが 2 回起きるのを防ぐことはできません。それには `@idempotent` を使ってください。
- **ベストエフォートである**。レスポンスを共有できない場合、エンドポイントが例外を送出した場合、リクエストの `wait_timeout` が過ぎた場合、またはすでに `max_in_flight` 個のキーが集約（coalescing）されている場合、そのリクエストは自分でエンドポイントを実行します。`@coalesce` が独自のエラーで応答することはありません。
- **リクエストは各イベントループの中で集約される**。通常は、各ワーカープロセスの中でということです。別のワーカーに届いたリクエストは、そのワーカーでエンドポイントを実行します。Lua スクリプトを実行するサーバーの Redis を `storage_backend` に使うと、ワーカーや Pod をまたいでも集約されます。[ワーカーと Pod をまたいだ集約](#ワーカーと-pod-をまたいだ集約)を参照してください。

- <a name="例"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)（英語）

### どのリクエストが同じとみなされるか

[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)（英語）を参照してください。

**`ignore_headers`** は、ヘッダーをキーから除外します。たとえば、リクエストごとに異なり、どの 2 つのリクエストも別々にしてしまうトレース用ヘッダーです：`traceparent`、`tracestate`、`baggage`、`x-request-id`、`x-amzn-trace-id`、`cf-ray`、`x-cloud-trace-context`、`sentry-trace`。除外するのは、レスポンスが依存しないヘッダーだけにしてください。`authorization`、`proxy-authorization`、`cookie`、`host`、`x-api-key` は除外できません（デコレーターの適用時に `ValueError` になります）。

**`key_scope`** は、[`key_scope` によるユーザーやテナントごとのキーの分離](#key_scope-によるユーザーやテナントごとのキーの分離)で説明している `@idempotent(key_scope=...)` と同じ契約の関数を受け取ります。スコープの異なるリクエストがレスポンスを共有することはありません。スコープはリクエストを分けるものであり、リクエストを認可するものではありません。認証と認可は依存関係で行い、その依存関係が検証したアイデンティティを `key_scope` に読み取らせてください。この関数は、集約されうるリクエストごとに、`key_func` の後で 1 回呼び出されます。関数が送出した `HTTPException` はそのままクライアントに届きます。それ以外の例外を送出した場合や、有効なスコープでない値を返した場合は、`@idempotent` と同じく、リクエストは `500` で失敗します。スコープがあっても、ヘッダーはキーに残ります。同じテナントのユーザーでも、認証情報が異なれば、レスポンスを共有することはありません。

**`key_func`** は、`Request` を受け取る関数を受け取ります。`key_scope` と同じく、同期でも非同期でもかまいません。その結果が、キーの中で生のクエリ文字列の代わりになります。たとえば、`utm_source` のようなトラッキング用パラメーターを除いて、クエリパラメーターをソートしたものです。置き換わるのはクエリだけで、それ以外は何も置き換わりません。メソッド、パス、ヘッダー、スコープ、ボディはキーに残ります。`None` を返した場合、そのリクエストは自分でエンドポイントを実行します。関数は、UTF-8 で 4,096 バイト以下の空白でない文字列か、`None` を返さなければなりません。関数のエラーは `key_scope` のエラーと同じように処理されます。認証情報がクエリで送られる場合（`?api_key=...`）、結果にはそれを残さなければなりません。

**`public=True`** は、レスポンスが誰の要求かに依存しないことを宣言します。キーに含まれるヘッダーは `Host`、`Accept`、`Accept-Encoding`、`Accept-Language` だけになるため、異なるユーザーからの、異なる認証情報を持つリクエストがレスポンスを共有します。これには 2 つの保護が伴います。ユーザーによって `Location` が異なりうる `3xx` レスポンスと、`Cache-Control: private` を持つレスポンス（エンドポイントごとに一度だけ警告がログに記録されます）は、決して共有されません。`key_scope` と組み合わせることはできず、`ignore_headers` とも、それが空でない限り組み合わせることはできません（`TypeError`）。公開カタログのように、誰にとっても同じレスポンスにだけ使ってください。

**ヘッダーにないアイデンティティ**。クライアント証明書（mTLS）、クライアントのアドレス、プロキシが付加し、あなたが `ignore_headers` で除外したアイデンティティのヘッダー、`key_func` が取り除くクエリ内のトークン：これらだけが異なるリクエストは、キーが同じになり、レスポンスを共有します。そうしたアイデンティティは、`key_scope` でスコープに含めてください。idemptx は、アプリケーションがクライアントを識別するあらゆる方法を知ることはできません。あらゆる点で同じ匿名のリクエストは、意図どおり集約されます。

- <a name="どのレスポンスが共有されるか"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)（英語）
- <a name="待機期限キャンセル"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)（英語）
- <a name="idempotent-との併用"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)（英語）

### 鮮度と適用範囲

[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)（英語）を参照してください。

リクエストのグループは、その実行のレスポンスが配られた時点で締め切られます。それ以降に届いたリクエストは、新しい実行を開始します。そのため、レスポンスの古さは最大でもエンドポイントの実行 1 回分です。同一のリクエストの実行中に届いたリクエストは、その間に書き込みがあったとしても、そのリクエストのレスポンスを受け取ります。これが集約というものです。クライアントが書き込んだばかりの内容を読み取るには、集約されないリクエストを送ってください。たとえば、そのリクエストに対しては `key_func` が `None` を返すようにします。

Redis の `storage_backend` がない場合や、そのサーバーが Lua スクリプトを実行しない場合、リクエストはイベントループごとに集約されます。複数のワーカーがある場合、各ワーカーは、そのワーカーに届いた同時リクエストのグループごとにエンドポイントを 1 回実行します。

Lua スクリプトを実行する Redis の `storage_backend` がある場合、複数のプロセスにまたがるリクエストのグループは、どのリクエストもレスポンスを受け取る前に、Redis の中で 1 つのスクリプトで締め切られます。それ以降に届いたリクエストは、どのプロセスであっても新しい実行を開始します。実行がレスポンスを Redis に書き込むのは、締め切ってレスポンスを配った後だけで、2 秒間残ります。書き込むのは、締め切られる前にほかのプロセスのリクエストがその実行に参加した場合だけで、受け取れるのはそれらのリクエストだけです。実行の締め切りが失敗した場合や、全体で 100 ms（その往復をすべて含みます。Redis がスクリプトを失っていた場合は 2 回増えます）を超えた場合でも、レスポンスはそのまま配られますが、何も書き込まれません。その実行を待っていたほかのプロセスのリクエストや、締め切られたことを Redis が知る前に Redis でその実行に参加したリクエストは、新しい実行に進みます。これは Redis がデータを保持している限り成り立ちます。Redis の状態が過去に戻った場合、つまり、あるグループの実行のカウンターを失っている間にクロックが巻き戻された場合、古いスナップショットから復元された場合、またはフェイルオーバーで確認済みの書き込みが失われた場合には、すでに配られた実行が Redis の中で再び開始されることがあり、それに参加したリクエストはそのレスポンスを受け取ります。Redis サーバーのクロックが巻き戻らないようにし（NTP で徐々に調整する slew を使ってください）、集約に使う Redis を古いスナップショットから復元しないでください。Redis の障害中は、各ワーカーは自分のリクエストだけを集約し、2 つのワーカーが同じリクエストのグループのためにそれぞれエンドポイントを実行することがあります。

- <a name="集約の制限事項"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)（英語）

### ワーカーと Pod をまたいだ集約

[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)（英語）を参照してください。

**`namespace` に入れるもの**。idemptx は、宣言されたとおりのパス（`/{x:int}` と `/{x:str}` は別のルートです）、エンドポイントのモジュールと修飾名（qualified name）、ルートのレスポンスモデル（Pydantic 2 での `Page[Item]` のようなジェネリックなものは、そのモデルと各引数のモジュールと名前で区別します）と設定によってルートを区別します。2 つのレスポンスを異ならせるそれ以外の要素は見えません。論理的なアプリ、そのデータソース、デプロイのリージョンと環境、レスポンス形式のバージョンです。これらを `namespace` に入れ（UTF-8 で最大 1,024 バイト。ハッシュされてから Redis のキーに入ります）、ローリングデプロイの新旧のプロセスがレスポンスを共有してはならないときは変更してください。1 つのファクトリーが同じルートで作る 2 つのアプリが異なるデータを読む場合は、それぞれに名前空間（namespace）が必要です。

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

## 🔀 非同期 Redis バックエンド

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis との互換性

[Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)（英語）を参照してください。

| サポート | CI でのテスト |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5、5.x・6.x・7.x の最新版、およびバージョン範囲で許される最新リリース |
| Redis サーバー 7.x、8.x | `redis:7-alpine` と `redis:8-alpine`、スタンドアロン構成 |
| バックエンド | `RedisBackend`（同期）と `AsyncRedisBackend`（`redis.asyncio`） |
| クライアント設定 | RESP2 と RESP3（`protocol=2` / `3`）、`decode_responses` のオン・オフ |

idemptx は、渡されたクライアントをそのまま使います。プロトコル、リトライ、タイムアウト、プールを変更することはありません。以下では、それらの設定が idemptx にとって何を意味するかを説明します。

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

- **メモリ上限とエビクション**：idemptx が保存するすべてのキーには TTL（キャッシュされたレスポンスには `key_ttl`、ロックには `lock_ttl`）があるため、Redis が `maxmemory` に達すると、`noeviction` 以外のどの `maxmemory-policy` でも、`volatile-*` ポリシーを含め、それらのキーがエビクションされる可能性があります。レスポンスがエビクションされると、リトライがエンドポイントを再度実行します。ロックがエビクションされると、最初のリクエストがまだエンドポイントを実行している間に、リトライがエンドポイントを実行します。最初のリクエストは、次の更新の時点でエンドポイントがまだ実行中であれば `Lost idempotency lock ...` をログに記録します。Redis 7.4 と 8.12 を `maxmemory` を超えるまで埋めたテストでは、エビクションを行うすべてのポリシーで保存済みのレスポンスがエビクションされ、`allkeys-lfu` と `volatile-lfu` 以外のすべてのポリシーでは、エンドポイントを実行中のリクエストのロックもエビクションされ、リトライがエンドポイントを 2 回目に実行しました。

  したがって、idemptx が使う Redis では `maxmemory-policy noeviction` を使ってください。理想的には idemptx 専用の Redis にします。このポリシーはサーバー全体に適用されるため、エビクションに頼るキャッシュと共有することはできません。`maxmemory` は [`key_ttl` の選び方](#key_ttl-の選び方)の見積もりより十分な余裕を持たせて設定し、`used_memory`（`INFO memory` 内）がそれに達するよりかなり前にアラートを出してください。`evicted_keys`（`INFO stats` 内）は 0 のままでなければなりません。Redis のデフォルトは `noeviction` ですが、キャッシュとして構成されたサーバーはそうでない場合があり、Amazon ElastiCache のデフォルトのパラメーターグループは `volatile-lru` を使います（[Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)）。`CONFIG GET maxmemory-policy` か、利用しているサービスの設定を確認してください。
- **テストもサポートもしていないもの**：Redis Cluster、Redis Sentinel、TLS（`rediss://`）、hiredis パーサー、クライアントサイドキャッシュ。`@coalesce` についても `@idempotent` と同じです。特に Redis Cluster では、ロックの `WATCH`/`MULTI` フォールバックは動作せず、ロックのスクリプトは、リクエストのキャッシュエントリとロックが同じスロット（slot）にあることを必要とします。そのため、キーは冪等キーを `{...}` のハッシュタグ（hash tag）に入れていますが、`{` や `}` を含む `prefix` はこれを壊します。`prefix` には波かっこを使わないでください。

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

[Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)（英語）を参照してください。

- **リプレイされる内容**：ボディのバイト列、ステータスコード、ヘッダーがそのまま、元の順序で再現されます（複数の `Set-Cookie` のような重複したヘッダーも含みます）。`Content-Length` だけは保存されず、ボディから再計算されて、保存されたヘッダーの後に付けられます。`StreamingResponse` と `FileResponse` はキャッシュされることがなく、そのまま通過させたうえでエンドポイントごとに一度だけ警告がログに記録されるため、リトライではエンドポイントが再度実行されます。送出された例外（例：`HTTPException`）もキャッシュされません。
- **ステータスコード**：デフォルトでは 5xx レスポンスはキャッシュされないため、リトライは再度実行されます。何をキャッシュするかは `cache_status_codes` で選べます。たとえば `cache_status_codes=range(200, 300)`、すべてをキャッシュするなら `range(100, 600)` です。キャッシュされなかったレスポンスの後や、エンドポイントが例外を送出した後のリトライは、エンドポイントを再度実行するため、最初の試行が失敗する前に行ったこと（たとえば確認が届かなかった課金）を繰り返します。そのような変更を行うサービスが冪等キーに対応していれば `Idempotency-Key` をそのサービスに渡すか、変更を記録する場所で重複を排除してください。`key_scope` を使う場合、キーをそのまま渡してよいのは、そのサービスがスコープと同じアイデンティティでキーを分けている場合だけです（「`key_scope` の有効化、変更、無効化」を参照）。
- **リクエストシグネチャ**：メソッド、パス、クエリパラメーター（名前順にソート）、生のボディ、`signature_headers` に挙げたヘッダー（デフォルト：`('authorization', 'cookie')`）が対象です。そのほかのヘッダー（`User-Agent`、トレース ID など）は、リトライのたびに変わることがあります。`validate_signature=False` の場合、シグネチャは計算されず、新しいレスポンスには `X-Idempotency-Signature` が付きません。
- **ユーザー間の分離**：`key_scope` を使わない場合、キャッシュキーはメソッド、パス、`Idempotency-Key` だけで構成され、ユーザーは含まれません。その場合、2 人のユーザーが同じキーを送ったときに、あるユーザーが別のユーザーのキャッシュされたレスポンス（ボディや `Set-Cookie` も含め、そのままリプレイされます）を受け取らないようにしているのはシグネチャのチェックであり、これは認証情報が `signature_headers` に含まれている場合にしか機能しません。`key_scope` を使う場合、スコープの異なるリクエストがキャッシュされたレスポンスを共有することはなく、以下の内容は同じスコープのリクエストにだけ当てはまります（[`key_scope` によるユーザーやテナントごとのキーの分離](#key_scope-によるユーザーやテナントごとのキーの分離)を参照）：
  - `Cookie` がデフォルトに含まれているのは、Cookie ベースのセッションを `Authorization` と同じように分離するためです。キーを再利用した別のユーザーは、最初のユーザーのレスポンスではなく `ConflictRequestException`（`install_exception_handlers` を使っている場合は 422）を受け取ります。
  - その代償として、`Cookie` ヘッダーが変わったリトライ（たとえば、最初のレスポンスが新しい Cookie を設定した場合や、トラッキング用の Cookie が変わった場合）も `ConflictRequestException`（422）を受け取ります。`signature_headers=('authorization',)` のようにリストを絞り込むこともできますが、その場合は `Idempotency-Key` がユーザー間で決して共有されないようにしなければなりません（たとえば、クライアントがランダムなキーを生成し、再利用しないようにする）。または、`key_scope` によって異なるユーザーが常に異なるスコープを持つようにしなければなりません。
  - `Authorization` にも同じ代償があります。同じリクエストの 2 回の試行の間にクライアントがアクセストークンを更新すると（OAuth や JWT のクライアントはトークンの期限が切れたときにそうします）、リトライは別の `Authorization` ヘッダーで送られ、同じユーザーからのリクエストであっても `ConflictRequestException`（422）を受け取ります。これを避けるには、トークンが有効なうちは、同じリクエストのすべての試行を同じトークンで送ってください。たとえば、期限が切れそうなトークンは、試行と試行の間ではなく、最初の試行の前に更新します。`signature_headers` から `authorization` を外しても避けられますが、その場合は `Cookie` のときと同じく、`Idempotency-Key` がユーザー間で決して共有されないようにしなければなりません。`key_scope` を認証済みのユーザーにすれば、異なるユーザーがキーを共有することはありません。保存されたレスポンスを同じユーザーのどのトークンやセッションに渡してもよいのであれば、`authorization` を外せます。リトライは、保存されたとおりのレスポンスを `Set-Cookie` も含めて受け取ります。リトライ自身のトークンやセッションの権限は関係ありません（「`key_scope` と `signature_headers`」を参照）。
  - クライアントが別のヘッダー（API キー、テナントヘッダーなど）で認証する場合は、それを `signature_headers` に追加してください。`key_scope` を使わない場合、空のリストや `validate_signature=False` では、分離はまったく行われません。
  - クライアントは、操作ごとにランダムで予測できないキー（UUID v4 など）を生成するべきです。予測できるキー（注文番号など）は、別のクライアントが同じメソッドとパスで使うこともできます。デフォルトの `wait_timeout=0` では、同じキーを持つ 2 つのリクエストのうち 2 番目のリクエストは、最初のリクエストの実行中は `409` を受け取ります。最初のリクエストのレスポンスが保存された後は、その期限が切れる（`key_ttl`）まで、2 つのシグネチャが異なり、かつ `validate_signature` が有効（デフォルト）であれば、2 番目のリクエストは `422` を受け取ります。そうでなければ、最初のリクエストのレスポンスが 2 番目のリクエストにリプレイされます。どちらの場合も、2 番目のリクエストは実行されません。そのため、別のクライアントがキーを先に使うと、そのキーを使うはずだったリクエストは実行されなくなり、後から使ったクライアントは、シグネチャが一致すれば、そのリクエストのレスポンスを受け取ることがあります。これは、キーがユーザー間で共有された場合と同じです。`key_scope` を使う場合、これができるのは同じスコープのクライアントだけです。別のスコープのクライアントがそのキーを使うと、そのクライアント自身のリクエストが実行されます。
  - シグネチャに依存しない分離が必要なら、`key_scope` を、ユーザーやテナントのようにアプリケーションが認証したアイデンティティに設定してください。そうすれば、`signature_headers` が空でも `validate_signature=False` でも、スコープの異なるリクエストがロックやキャッシュされたレスポンスを共有することはありません。
- **0.2.x からのアップグレード**：0.3.0 は 0.2.x が保存したレスポンスとロックを読み取らないため、両者に同じリクエストを同時に処理させてはなりません。[変更履歴のアップグレード手順](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)に従ってください。

### ロックの既知の制限

[Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)（英語）を参照してください。

ロックはリースです。保持しているリクエストが期限内に更新しない限り、`lock_ttl` の間だけ有効です。idemptx は、リクエストのリースが有効な間にのみエンドポイントを開始しますが、リースによってエンドポイントの副作用が厳密に 1 回だけ起こるようにすることはできません。決して 2 回起きてはならないこと（カードへの請求、注文の発送）は、その副作用を保存するシステムの側でも保証してください。たとえば、同じデータベーストランザクション内で冪等キー（`key_scope` を使う場合は、キーとスコープのアイデンティティ、たとえばテナント ID の組み合わせ）に一意制約をかける、あるいはそのシステムが検証する fencing token を使う、といった方法があります。

---

## 📄 ライセンス

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
