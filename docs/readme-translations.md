# Translating the README

How to translate `README.md` into a `README.<language>.md`, and the style and glossary of each language. How the
translations are kept in sync with `README.md` (the hash in their first line, the CI check) and how to add a language
is in [CONTRIBUTING.md](../CONTRIBUTING.md#readme-translations).

## Rules for every language

- Translate from `README.md`, and translate each language on its own: don't derive one translation from another,
  e.g. Simplified Chinese from Traditional Chinese with a character converter. Their terms differ.
- Translate `README.md` only. The other pages of `docs/` are in English only: don't add a `docs/<page>.<language>.md`.
- Translate the prose only. Keep code blocks exactly as they are, comments included, so that what readers copy is the
  same in every language. Keep inline code as it is: option and parameter names, exceptions and classes, headers,
  commands, values and version ranges. Badges and the license line stay as they are.
- Keep the structure of `README.md`: the same headings with the same emoji, and the same lists, tables and code
  blocks, in the same order.
- Translate sentence by sentence and leave nothing out, least of all where correctness depends on it: the error
  response table, the option table, and the warnings that
  [CONTRIBUTING.md](../CONTRIBUTING.md#summaries-and-warnings-of-the-readme) lists, with the section of `README.md`
  each one is in. Keep every condition, number and warning, and don't soften what `README.md` says, such as that the
  lock does not make side effects happen exactly once, or that 0.2.x and a later version must not serve the same
  requests at the same time.
- Use the terms of the language's glossary below, the same way throughout. The first time a term appears, its English
  name may follow in parentheses, e.g. 冪等鍵（idempotency key）.
- Translate headings. A link to a heading of the same README points to the anchor that GitHub makes from the translated
  heading: GitHub lowercases it, turns each space into a hyphen, and removes most punctuation and emoji, but not `_`,
  `-` and some symbols. Letters with accents or umlauts, Chinese characters, kana and Hangul stay, so
  `## 🧩 Redis 相容性` gets `#-redis-相容性`. What GitHub makes of the heading is what counts: check every such link in
  its rendering of the file. `make check-links` fails for one that names no anchor of the file. Links to
  `CHANGELOG.md` keep pointing to the English changelog.
- A link to a page of `docs/` keeps the URL it has in `README.md` and its text in English, as the reader finds that
  title on the page, and is followed by the language's note that the page is in English, given in the language's
  section below: `請參閱 [Logging](...)（英文）。` `make check-links` compares the whole addresses of
  `docs/` on `main` (`https://github.com/pypy-riley/idemptx/blob/main/docs/...`, `.../tree/main/docs`): it fails unless
  a translation has those of `README.md`, the same URLs in the same order, a link for a link and an image for an
  image. It does not count a relative link to `docs/`, or one to another branch or tag, so don't write those.
- Where `README.md` has `<a name="...">` in place of a heading, for a section that is now a page of `docs/`, keep in
  its `name` the anchor that the translated heading had, so that links to the section of the translation still find
  it: `- <a name="範例"></a>[Example](...)（英文）`. Besides that, write Markdown: `make check-links` refuses any raw
  HTML but such an `<a name="..."></a>` and comments.
- Keep the comment in the first line as the only one of the file. That is a convention of the translations:
  `make check-links` takes a comment elsewhere too.
- Other sites link to the sections of a translation as well. `scripts/published_anchors.json` lists the anchors of
  each README, and `make check-links` fails when one of them is gone: a heading whose translation changes keeps the
  anchor it had, in an `<a name="..."></a>` before it. A new `README.<language>.md` adds its anchors to that list,
  and so does a heading added to an existing one (see
  [Adding a language](../CONTRIBUTING.md#adding-a-language) and
  [Documentation](../CONTRIBUTING.md#documentation) in CONTRIBUTING.md).
- Where `README.md` names another section in italics (*Storage failures*), name the translated heading or label. In
  Chinese, Japanese and Korean, put it in the quotation marks of the language instead of italics. A section that is
  in `docs/` and not in the README keeps its English name, as a link to its page.
- Write each paragraph and each list item on a single line: in Chinese and Japanese, a line break inside a paragraph
  shows as a space.
- Start the file with the hash line, then the language links (the file's own language in bold, without a link), then
  a note, in the language, that the file is a translation of `README.md` and that `README.md` prevails where they
  differ, with a link to it, and that the documentation in `docs/` is in English only.

## Languages

Each section gives the style conventions of a language and its glossary. Add a term to the glossary when you first
translate it, and keep the glossaries of all languages to the same list of terms where you can.

Kept in English in every language: names of products and protocols (Redis, redis-py, FastAPI, Pydantic, uvicorn,
hiredis, Lua, ACL, RESP2, RESP3, TLS, Redis Cluster, Redis Sentinel, JSON, OpenAPI, CVE, IETF), `dict` and `list`
as Python types, traceback, fail-open and fencing token. Redis's *slot* and *hash tag* are translated, with
the English term in parentheses. A language may keep more terms in English, as its section says.

### 繁體中文 (`README.zh-TW.md`)

- Taiwanese usage, as in the glossary below; never Mainland terms or simplified characters.
- Full-width punctuation: ，。、；：（）「」. Section names are quoted with 「」 (下方「儲存失敗」).
- A half-width space between Chinese and Latin letters, digits or inline code (``預設 `300` ``), but none next to
  full-width punctuation.
- The reader is 你.
- Bold labels end before the full-width punctuation that follows them (`**鎖與並行**：`, `**…執行**。`): GitHub does
  not render `**…。**` as bold when a Chinese character follows it.
- After a link to a page of `docs/`: `（英文）`.

| English | 繁體中文 |
|---|---|
| idempotency / idempotency key | 冪等性／冪等鍵 |
| decorator | 裝飾器 |
| endpoint | 端點 |
| request / response | 請求／回應 |
| header | 標頭 |
| body | 主體 |
| status code | 狀態碼 |
| query parameters | 查詢參數 |
| request signature | 請求簽章 |
| hash | 雜湊 |
| cache, cached | 快取 |
| replay | 重播 |
| retry | 重試 |
| (storage) backend | （儲存）後端 |
| lock | 鎖 |
| lease | 租約 |
| owner token | 擁有者權杖 |
| take / hold / release a lock | 取得／持有／釋放鎖 |
| refresh a lock | 續期 |
| take over a key | 接手 |
| expire | 過期 |
| exception / raise | 例外／拋出 |
| exception handler | 處理器 |
| default | 預設 |
| timeout | 逾時 |
| worker thread / threadpool | 工作執行緒／執行緒池 |
| event loop | 事件迴圈 |
| process | 行程 |
| concurrency | 並行 |
| connection / connection pool | 連線／連線池 |
| server / client | 伺服器／用戶端 |
| user / tenant | 使用者／租戶 |
| credentials | 憑證 |
| command (Redis) | 指令 |
| reply (Redis) | 回覆 |
| Lua scripting / script | Lua 腳本 |
| transaction | 交易 |
| fallback | 備援方案 |
| permission | 權限 |
| prefix | 前綴 |
| slot / hash tag | 雜湊槽（slot）／雜湊標籤（hash tag） |
| persistence / failover / replica / eviction | 持久化／容錯移轉／副本／逐出 |
| side effect | 副作用 |
| exactly once | 恰好只發生一次 |
| streaming / file response | 串流回應／檔案回應 |
| sync / async | 同步／非同步 |
| in-memory | 記憶體 |
| dependency (FastAPI) | 相依項目 |
| pre-release / release candidate | 預發行版本／候選版本 |
| changelog | 變更記錄 |
| compatibility | 相容性 |
| log (an error) | 記錄到日誌 |
| best effort | 盡力而為 |
| stall, stalled | 停滯 |
| OpenAPI schema | OpenAPI schema |
| parameter (of a function) | 參數 |
| cookie | cookie |
| eviction policy (`maxmemory-policy`) | 逐出策略 |
| coroutine function | 協程函式（coroutine function） |
| base class | 基底類別 |
| logger / logging (Python) | logger／logging |
| last-resort handler (Python's logging) | 最後備用處理器（last-resort handler） |
| memory allocator / size class | 記憶體配置器（allocator）／大小級別（size class） |
| maintenance notifications (redis-py) | 維護通知（maintenance notifications） |
| access token | 存取權杖（access token） |
| cancel / cancellation | 取消 |
| middleware | 中介軟體（middleware） |
| cancel scope (anyio) | 取消範圍（cancel scope） |
| time limit | 時限 |
| serialize | 序列化 |
| scope (`key_scope`) | 範圍（scope） |
| identity / authenticate / authorize | 身分／驗證身分／授權 |
| session | 工作階段（session） |
| mount / sub-application | 掛載／子應用程式 |
| path template (of a route) | 路徑範本 |
| awaitable | 可等待物件（awaitable） |
| annotation (of a parameter) | 標註 |
| signature (of a function) | 函式簽章 |
| closure | 閉包（closure） |
| bound method | 綁定方法（bound method） |
| coroutine | 協程 |
| evaluate (an annotation) | 求值 |
| coalesce / coalescing (`@coalesce`) | 合併（coalesce） |
| run (of the endpoint) | （端點的）一次執行 |
| hand out (a response) | 分發 |
| deadline | 截止時間 |
| group of requests | 一組請求 |
| tracing header | 追蹤標頭 |
| client certificate (mTLS) | 用戶端憑證（client certificate，mTLS） |
| freshness / scope (how far coalescing reaches) | 新鮮度／適用範圍 |
| worker process | 工作行程 |
| raw path / raw query string / root path | 原始路徑／原始查詢字串／根路徑 |
| upstream service | 上游服務 |
| claim (a run, in Redis) / renew it | 認領／續期 |
| namespace (`namespace`) | 命名空間（namespace） |
| pod | pod |
| poll | 輪詢 |
| publish (a response, in Redis) | 發布 |
| close (a run, in Redis) | 關閉 |
| release (a run, in Redis) | 釋放 |
| mark (that a closed run leaves in Redis) | 標記 |
| circuit breaker | 斷路器（circuit breaker） |
| round trip | 往返 |
| metadata (of `Annotated`) | 中繼資料（metadata） |
| type alias | 型別別名 |
| backend object (one `RedisBackend` instance) | 後端物件 |
| rolling deploy | 滾動部署 |
| snapshot | 快照 |
| edge (proxies, CDNs) | 邊緣（edge） |
| time to live (of a cached response) | 存活時間 |
| unique constraint (database) | 唯一限制 |

### 简体中文 (`README.zh-CN.md`)

- Mainland Chinese usage, as in the glossary below; translated from `README.md` itself, not converted from the
  Traditional Chinese translation. No traditional characters.
- Full-width punctuation: ，。、；：（）“”. Section names are quoted with “” (下文“存储失败”).
- A half-width space between Chinese and Latin letters, digits or inline code, but none next to full-width
  punctuation, as in Traditional Chinese.
- The reader is 你.
- Bold labels end before the full-width punctuation that follows them, as in Traditional Chinese.
- After a link to a page of `docs/`: `（英文）`.

| English | 简体中文 |
|---|---|
| idempotency / idempotency key | 幂等性／幂等键 |
| decorator | 装饰器 |
| endpoint | 端点 |
| request / response | 请求／响应 |
| header | 请求头、响应头 |
| body | 请求体、响应体 |
| status code | 状态码 |
| query parameters | 查询参数 |
| request signature | 请求签名 |
| hash | 哈希 |
| cache, cached | 缓存 |
| replay | 重放 |
| retry | 重试 |
| (storage) backend | （存储）后端 |
| lock | 锁 |
| lease | 租约 |
| owner token | 所有者令牌 |
| take / hold / release a lock | 获取／持有／释放锁 |
| refresh a lock | 续期 |
| take over a key | 接管 |
| expire | 过期 |
| exception / raise | 异常／抛出 |
| exception handler | 处理器 |
| default | 默认 |
| timeout | 超时 |
| worker thread / threadpool | 工作线程／线程池 |
| event loop | 事件循环 |
| process | 进程 |
| concurrency | 并发 |
| connection / connection pool | 连接／连接池 |
| server / client | 服务器／客户端 |
| user / tenant | 用户／租户 |
| credentials | 凭据 |
| command (Redis) | 命令 |
| reply (Redis) | 回复 |
| Lua scripting / script | Lua 脚本 |
| transaction | 事务 |
| fallback | 回退方案 |
| permission | 权限 |
| prefix | 前缀 |
| slot / hash tag | 哈希槽（slot）／哈希标签（hash tag） |
| persistence / failover / replica / eviction | 持久化／故障转移／副本／淘汰 |
| side effect | 副作用 |
| exactly once | 恰好只发生一次 |
| streaming / file response | 流式响应／文件响应 |
| sync / async | 同步／异步 |
| in-memory | 内存 |
| dependency (FastAPI) | 依赖项 |
| pre-release / release candidate | 预发布版本／候选版本 |
| changelog | 更新日志 |
| compatibility | 兼容性 |
| log (an error) | 记录到日志 |
| best effort | 尽力而为 |
| stall, stalled | 卡住 |
| OpenAPI schema | OpenAPI schema |
| parameter (of a function) | 参数 |
| cookie | cookie |
| eviction policy (`maxmemory-policy`) | 淘汰策略 |
| coroutine function | 协程函数（coroutine function） |
| base class | 基类 |
| logger / logging (Python) | logger／logging |
| last-resort handler (Python's logging) | 最后兜底处理器（last-resort handler） |
| memory allocator / size class | 内存分配器（allocator）／大小等级（size class） |
| maintenance notifications (redis-py) | 维护通知（maintenance notifications） |
| access token | 访问令牌（access token） |
| cancel / cancellation | 取消 |
| middleware | 中间件（middleware） |
| cancel scope (anyio) | 取消作用域（cancel scope） |
| time limit | 时限 |
| serialize | 序列化 |
| scope (`key_scope`) | 范围（scope） |
| identity / authenticate / authorize | 身份／认证／授权 |
| session | 会话 |
| mount / sub-application | 挂载／子应用 |
| path template (of a route) | 路径模板 |
| awaitable | 可等待对象（awaitable） |
| annotation (of a parameter) | 标注 |
| signature (of a function) | 函数签名 |
| closure | 闭包（closure） |
| bound method | 绑定方法（bound method） |
| coroutine | 协程 |
| evaluate (an annotation) | 求值 |
| coalesce / coalescing (`@coalesce`) | 合并 |
| run (of the endpoint) | （端点的）一次执行 |
| hand out (a response) | 分发 |
| deadline | 截止时间 |
| group of requests | 一组请求 |
| tracing header | 追踪请求头 |
| client certificate (mTLS) | 客户端证书（mTLS） |
| freshness / scope (how far coalescing reaches) | 新鲜度／适用范围 |
| worker process | 工作进程 |
| raw path / raw query string / root path | 原始路径／原始查询字符串／根路径 |
| upstream service | 上游服务 |
| claim (a run, in Redis) / renew it | 认领／续期 |
| namespace (`namespace`) | 命名空间（namespace） |
| pod | pod |
| poll | 轮询 |
| publish (a response, in Redis) | 发布 |
| close (a run, in Redis) | 关闭 |
| release (a run, in Redis) | 释放 |
| mark (that a closed run leaves in Redis) | 标记 |
| circuit breaker | 熔断器（circuit breaker） |
| round trip | 往返 |
| metadata (of `Annotated`) | 元数据（metadata） |
| type alias | 类型别名 |
| backend object (one `RedisBackend` instance) | 后端对象 |
| rolling deploy | 滚动部署 |
| snapshot | 快照 |
| edge (proxies, CDNs) | 边缘（edge） |
| time to live (of a cached response) | 存活时间 |
| unique constraint (database) | 唯一约束 |

### Español (`README.es.md`)

- Neutral international Spanish: no regional forms (no *vosotros*, no *voseo*) and words understood in Spain and in
  Latin America alike (*solicitud* rather than *petición*, *el precio* rather than *el coste* or *el costo*).
- Formal register: the reader is *usted* (*Consulte*, *su endpoint*); otherwise impersonal *se*.
- Terms that Spanish-speaking developers use in English stay in English: endpoint, backend, hash, token, pool,
  streaming, parser, proxy, backoff, script. *lease*, *slot*, *hash tag* and *best effort* follow their translation
  in parentheses the first time.
- Section names in italics, as in `README.md` (*Fallos del almacenamiento*).
- Numbers keep the decimal point, as in code (`0.1 s`); *e.g.* is *p. ej.*
- After a link to a page of `docs/`: `(en inglés)`.

| English | Español |
|---|---|
| idempotency / idempotency key | idempotencia / clave de idempotencia |
| decorator | decorador |
| endpoint | endpoint |
| request / response | solicitud / respuesta |
| header | encabezado |
| body | cuerpo |
| status code | código de estado |
| query parameters | parámetros de consulta |
| request signature | firma de la solicitud |
| hash | hash |
| cache, cached | caché (*la caché*), almacenar en caché, en caché |
| replay | reproducir |
| retry | reintento, reintentar |
| (storage) backend | backend (de almacenamiento) |
| lock | bloqueo |
| lease | concesión temporal (lease) |
| owner token | token del propietario |
| take / hold / release a lock | adquirir / tener / liberar un bloqueo |
| refresh a lock | renovar |
| take over a key | hacerse cargo de la clave |
| expire | expirar |
| exception / raise | excepción / lanzar |
| exception handler | manejador |
| default | por defecto, valor por defecto |
| timeout | tiempo de espera |
| worker thread / threadpool | hilo de trabajo / pool de hilos |
| event loop | bucle de eventos |
| process | proceso |
| concurrency | concurrencia |
| connection / connection pool | conexión / pool de conexiones |
| server / client | servidor / cliente |
| user / tenant | usuario / inquilino |
| credentials | credenciales |
| command (Redis) | comando |
| reply (Redis) | respuesta (de Redis) |
| Lua scripting / script | scripts de Lua / script de Lua |
| transaction | transacción |
| fallback | mecanismo alternativo |
| permission | permiso |
| prefix | prefijo |
| slot / hash tag | ranura (slot) / etiqueta hash (hash tag) |
| persistence / failover / replica / eviction | persistencia / conmutación por error / réplica / desalojo |
| side effect | efecto secundario |
| exactly once | exactamente una vez |
| streaming / file response | respuesta en streaming / respuesta de archivo |
| sync / async | síncrono / asíncrono |
| in-memory | en memoria |
| dependency (FastAPI) | dependencia |
| pre-release / release candidate | versión preliminar / versión candidata |
| changelog | registro de cambios |
| compatibility | compatibilidad |
| log (an error) | registrar |
| best effort | en la medida de lo posible (best effort) |
| stall, stalled | atascarse, atascado |
| OpenAPI schema | esquema de OpenAPI |
| parameter (of a function) | parámetro |
| cookie | cookie |
| eviction policy (`maxmemory-policy`) | política de desalojo |
| coroutine function | función de corrutina (coroutine function) |
| base class | clase base |
| logger / logging (Python) | logger / registro (logging) |
| last-resort handler (Python's logging) | manejador de último recurso (last-resort handler) |
| memory allocator / size class | asignador de memoria / clase de tamaño (size class) |
| maintenance notifications (redis-py) | notificaciones de mantenimiento (maintenance notifications) |
| access token | token de acceso |
| cancel / cancellation | cancelar / cancelación |
| middleware | middleware |
| cancel scope (anyio) | ámbito de cancelación (cancel scope) |
| time limit | tiempo límite |
| serialize | serializar |
| scope (`key_scope`) | ámbito (scope) |
| identity / authenticate / authorize | identidad / autenticar / autorizar |
| session | sesión |
| mount / sub-application | montar / subaplicación |
| path template (of a route) | plantilla de ruta |
| awaitable | awaitable |
| annotation (of a parameter) | anotación |
| signature (of a function) | firma de la función |
| closure | clausura (closure) |
| bound method | método enlazado (bound method) |
| coroutine | corrutina |
| evaluate (an annotation) | evaluar |
| coalesce / coalescing (`@coalesce`) | agrupar / agrupación |
| run (of the endpoint) | ejecución (del endpoint) |
| hand out (a response) | entregar |
| deadline | plazo |
| group of requests | grupo de solicitudes |
| tracing header | encabezado de trazas |
| client certificate (mTLS) | certificado de cliente (mTLS) |
| freshness / scope (how far coalescing reaches) | frescura / alcance |
| worker process | proceso de trabajo (worker) |
| raw path / raw query string / root path | ruta sin procesar / cadena de consulta sin procesar / ruta raíz |
| upstream service | servicio upstream |
| claim (a run, in Redis) / renew it | reserva, reservar / renovar |
| namespace (`namespace`) | espacio de nombres (namespace) |
| pod | pod |
| poll | consultar, consulta |
| publish (a response, in Redis) | publicar |
| close (a run, in Redis) | cerrar |
| release (a run, in Redis) | liberar / liberación |
| mark (that a closed run leaves in Redis) | marca |
| circuit breaker | disyuntor (circuit breaker) |
| round trip | viaje de ida y vuelta |
| metadata (of `Annotated`) | metadatos (metadata) |
| type alias | alias de tipo |
| backend object (one `RedisBackend` instance) | objeto del backend |
| rolling deploy | despliegue gradual (rolling deploy) |
| snapshot | instantánea (snapshot) |
| edge (proxies, CDNs) | borde (edge) |
| time to live (of a cached response) | tiempo de vida |
| unique constraint (database) | restricción de unicidad |

### 日本語 (`README.ja.md`)

- Polite form (です・ます調) in sentences; list items that are noun phrases in `README.md` (the features) may end
  without it.
- Loanwords as Japanese developers write them, with the long-vowel mark (キャッシュ, ロック, リトライ, エンドポイント,
  サーバー, ユーザー, ヘッダー, ハンドラー, デコレーター, パラメーター); Python's own terms as in the Japanese Python
  documentation (例外を送出する, キーワード専用引数, 型注釈).
- Full-width punctuation: 、。（）「」：. Section names are quoted with 「」 (下記「ストレージ障害」).
- A half-width space between Japanese and Latin letters, digits or inline code, but none next to full-width
  punctuation.
- Bold labels end before the full-width punctuation that follows them, as in Chinese.
- *response* (HTTP) is レスポンス and *reply* (Redis) is 応答, so that the two stay apart.
- After a link to a page of `docs/`: `（英語）`.

| English | 日本語 |
|---|---|
| idempotency / idempotency key | 冪等性 / 冪等キー |
| decorator | デコレーター |
| endpoint | エンドポイント |
| request / response | リクエスト / レスポンス |
| header | ヘッダー |
| body | ボディ |
| status code | ステータスコード |
| query parameters | クエリパラメーター |
| request signature | リクエストシグネチャ |
| hash | ハッシュ |
| cache, cached | キャッシュ、キャッシュされた |
| replay | リプレイ |
| retry | リトライ |
| (storage) backend | （ストレージ）バックエンド |
| lock | ロック |
| lease | リース |
| owner token | 所有者トークン |
| take / hold / release a lock | ロックを取得 / 保持 / 解放する |
| refresh a lock | 更新する |
| take over a key | 引き継ぐ |
| expire | 期限が切れる、期限切れになる |
| exception / raise | 例外 / 送出する |
| exception handler | ハンドラー |
| default | デフォルト |
| timeout | タイムアウト |
| worker thread / threadpool | ワーカースレッド / スレッドプール |
| event loop | イベントループ |
| process | プロセス |
| concurrency | 同時実行 |
| connection / connection pool | 接続 / コネクションプール |
| server / client | サーバー / クライアント |
| user / tenant | ユーザー / テナント |
| credentials | 認証情報 |
| command (Redis) | コマンド |
| reply (Redis) | 応答 |
| Lua scripting / script | Lua スクリプト |
| transaction | トランザクション |
| fallback | フォールバック |
| permission | 権限 |
| prefix | プレフィックス |
| slot / hash tag | スロット（slot） / ハッシュタグ（hash tag） |
| persistence / failover / replica / eviction | 永続化 / フェイルオーバー / レプリカ / エビクション |
| side effect | 副作用 |
| exactly once | 厳密に 1 回だけ |
| streaming / file response | ストリーミングレスポンス / ファイルレスポンス |
| sync / async | 同期 / 非同期 |
| in-memory | インメモリ |
| dependency (FastAPI) | 依存関係 |
| pre-release / release candidate | プレリリース / リリース候補 |
| changelog | 変更履歴 |
| compatibility | 互換性 |
| log (an error) | ログに記録する |
| best effort | ベストエフォート |
| stall, stalled | 停止する、停止した |
| OpenAPI schema | OpenAPI スキーマ |
| parameter (of a function) | 引数 |
| cookie | Cookie |
| eviction policy (`maxmemory-policy`) | エビクションポリシー |
| coroutine function | コルーチン関数 |
| base class | 基底クラス |
| logger / logging (Python) | ロガー / logging |
| last-resort handler (Python's logging) | 最終手段のハンドラー（last-resort handler） |
| memory allocator / size class | メモリアロケーター / サイズクラス（size class） |
| maintenance notifications (redis-py) | メンテナンス通知（maintenance notifications） |
| access token | アクセストークン |
| cancel / cancellation | キャンセル |
| middleware | ミドルウェア |
| cancel scope (anyio) | キャンセルスコープ（cancel scope） |
| time limit | 制限時間 |
| serialize | シリアライズ |
| scope (`key_scope`) | スコープ |
| identity / authenticate / authorize | アイデンティティ / 認証 / 認可 |
| session | セッション |
| mount / sub-application | マウント / サブアプリケーション |
| path template (of a route) | パステンプレート |
| awaitable | awaitable |
| annotation (of a parameter) | 注釈 |
| signature (of a function) | 関数のシグネチャ |
| closure | クロージャ（closure） |
| bound method | バインドされたメソッド（bound method） |
| coroutine | コルーチン |
| evaluate (an annotation) | 評価する |
| coalesce / coalescing (`@coalesce`) | 集約する／集約（coalescing） |
| run (of the endpoint) | （エンドポイントの）実行 |
| hand out (a response) | 配る |
| deadline | 期限 |
| group of requests | リクエストのグループ |
| tracing header | トレース用ヘッダー |
| client certificate (mTLS) | クライアント証明書（mTLS） |
| freshness / scope (how far coalescing reaches) | 鮮度／適用範囲 |
| worker process | ワーカープロセス／ワーカー |
| raw path / raw query string / root path | 生のパス（raw path）／生のクエリ文字列／ルートパス（root path） |
| upstream service | 上流のサービス |
| claim (a run, in Redis) / renew it | 確保する／更新する |
| namespace (`namespace`) | 名前空間（namespace） |
| pod | Pod |
| poll | ポーリングする |
| publish (a response, in Redis) | 書き込む |
| close (a run, in Redis) | 締め切る |
| release (a run, in Redis) | 解放 |
| mark (that a closed run leaves in Redis) | 印 |
| circuit breaker | サーキットブレーカー（circuit breaker） |
| round trip | 往復 |
| metadata (of `Annotated`) | メタデータ（metadata） |
| type alias | 型エイリアス |
| backend object (one `RedisBackend` instance) | バックエンドのオブジェクト |
| rolling deploy | ローリングデプロイ |
| snapshot | スナップショット |
| edge (proxies, CDNs) | エッジ（edge） |
| time to live (of a cached response) | 有効期間 |
| unique constraint (database) | 一意制約 |

### 한국어 (`README.ko.md`)

- 합니다체 in sentences, and -십시오 for instructions (참고하십시오); list items that are noun phrases in `README.md`
  (the features) stay noun phrases.
- Loanwords as Korean developers write them (캐시, 락, 엔드포인트, 데코레이터, 핸들러, 백엔드). *retry* is always 재시도,
  never 리트라이.
- Half-width punctuation, as Korean normally uses. A parenthesis follows the word before it without a space
  (`검증(메서드 …)`, also in headings).
- Particles attach directly to inline code and follow the pronunciation of its last word (`key_ttl`은, `True`를,
  `RequestInProgressException`(409)으로). Where that is unclear, add a noun (`install_exception_handlers(app)` 함수는).
- Section names are quoted with ‘ ’ (아래 ‘스토리지 장애’).
- *response* (HTTP) is 응답 and *reply* (Redis) is 회신, so that the two stay apart.
- After a link to a page of `docs/`: `(영문)`, with no space before it; a particle that follows it is the one that
  the link's text takes (`[Logging](...)(영문)을 참고하십시오.`).

| English | 한국어 |
|---|---|
| idempotency / idempotency key | 멱등성 / 멱등성 키 |
| decorator | 데코레이터 |
| endpoint | 엔드포인트 |
| request / response | 요청 / 응답 |
| header | 헤더 |
| body | 본문 |
| status code | 상태 코드 |
| query parameters | 쿼리 매개변수 |
| request signature | 요청 시그니처 |
| hash | 해시 |
| cache, cached | 캐시, 캐시된 |
| replay | 재생 |
| retry | 재시도 |
| (storage) backend | (스토리지) 백엔드 |
| lock | 락 |
| lease | 리스 |
| owner token | 소유자 토큰 |
| take / hold / release a lock | 락을 획득 / 보유 / 해제하다 |
| refresh a lock | 갱신하다 |
| take over a key | 넘겨받다 |
| expire | 만료되다 |
| exception / raise | 예외 / 발생시키다 |
| exception handler | 핸들러 |
| default | 기본값 |
| timeout | 타임아웃 |
| worker thread / threadpool | 워커 스레드 / 스레드 풀 |
| event loop | 이벤트 루프 |
| process | 프로세스 |
| concurrency | 동시성 |
| connection / connection pool | 연결 / 연결 풀 |
| server / client | 서버 / 클라이언트 |
| user / tenant | 사용자 / 테넌트 |
| credentials | 자격 증명 |
| command (Redis) | 명령 |
| reply (Redis) | 회신 |
| Lua scripting / script | Lua 스크립트 |
| transaction | 트랜잭션 |
| fallback | 폴백 |
| permission | 권한 |
| prefix | 접두사 |
| slot / hash tag | 슬롯(slot) / 해시 태그(hash tag) |
| persistence / failover / replica / eviction | 영속성 / 페일오버 / 레플리카 / 축출 |
| side effect | 부수 효과 |
| exactly once | 정확히 한 번 |
| streaming / file response | 스트리밍 응답 / 파일 응답 |
| sync / async | 동기 / 비동기 |
| in-memory | 인메모리 |
| dependency (FastAPI) | 의존성 |
| pre-release / release candidate | 사전 릴리스 / 릴리스 후보 |
| changelog | 변경 내역 |
| compatibility | 호환성 |
| log (an error) | 로그에 기록하다 |
| best effort | 최선의 노력(best effort) |
| stall, stalled | 멈추다, 멈춘 |
| OpenAPI schema | OpenAPI 스키마 |
| parameter (of a function) | 매개변수 |
| cookie | 쿠키 |
| eviction policy (`maxmemory-policy`) | 축출 정책 |
| coroutine function | 코루틴 함수 |
| base class | 기본 클래스 |
| logger / logging (Python) | 로거 / 로깅 |
| last-resort handler (Python's logging) | 최후 수단 핸들러(last-resort handler) |
| memory allocator / size class | 메모리 할당자 / 크기 클래스(size class) |
| maintenance notifications (redis-py) | 유지 보수 알림(maintenance notifications) |
| access token | 액세스 토큰 |
| cancel / cancellation | 취소 |
| middleware | 미들웨어 |
| cancel scope (anyio) | 취소 스코프(cancel scope) |
| time limit | 제한 시간 |
| serialize | 직렬화 |
| scope (`key_scope`) | 스코프 |
| identity / authenticate / authorize | 신원 / 인증 / 인가 |
| session | 세션 |
| mount / sub-application | 마운트 / 하위 애플리케이션 |
| path template (of a route) | 경로 템플릿 |
| awaitable | awaitable |
| annotation (of a parameter) | 주석 |
| signature (of a function) | 함수 시그니처 |
| closure | 클로저(closure) |
| bound method | 바인딩된 메서드(bound method) |
| coroutine | 코루틴 |
| evaluate (an annotation) | 평가하다 |
| coalesce / coalescing (`@coalesce`) | 병합하다 / 병합(coalesce) |
| run (of the endpoint) | (엔드포인트) 실행 |
| hand out (a response) | (응답을) 나누어 주다 |
| deadline | 기한 |
| group of requests | 요청 그룹 |
| tracing header | 추적 헤더 |
| client certificate (mTLS) | 클라이언트 인증서(mTLS) |
| freshness / scope (how far coalescing reaches) | 최신성 / 범위 |
| worker process | 워커 프로세스 |
| raw path / raw query string / root path | 원시 경로 / 원시 쿼리 문자열 / 루트 경로 |
| upstream service | 업스트림 서비스 |
| claim (a run, in Redis) / renew it | 선점 / 갱신하다 |
| namespace (`namespace`) | 네임스페이스(namespace) |
| pod | 파드(pod) |
| poll | 폴링하다 |
| publish (a response, in Redis) | 게시하다 |
| close (a run, in Redis) | 닫다 |
| release (a run, in Redis) | 해제 |
| mark (that a closed run leaves in Redis) | 표시 |
| circuit breaker | 서킷 브레이커(circuit breaker) |
| round trip | 왕복 |
| metadata (of `Annotated`) | 메타데이터(metadata) |
| type alias | 타입 별칭 |
| backend object (one `RedisBackend` instance) | 백엔드 객체 |
| rolling deploy | 롤링 배포 |
| snapshot | 스냅숏 |
| edge (proxies, CDNs) | 엣지(edge) |
| time to live (of a cached response) | 수명 |
| unique constraint (database) | 고유 제약 조건 |

### Deutsch (`README.de.md`)

- Formal register: the reader is *Sie* (*Ihr Endpoint*, *Lesen Sie*); otherwise impersonal or passive.
- Terms that German-speaking developers use in English stay in English, with a fixed gender: der Request, die
  Response, der Endpoint, der Lock, der Cache (*cachen*, *gecacht*), das Backend, der Header, der Body, der Hash, das
  Token, der Retry, der Timeout, die Lease, der Slot, der Hash-Tag, der Fallback, der Worker-Thread, der Event-Loop,
  der Threadpool, das Backoff, der Traceback.
- Nouns are capitalized. Compounds with an English part or with inline code take a hyphen (*Request-Signatur*,
  *Storage-Backend*, *Lock-Erneuerung*, `Idempotency-Key`-Header, `def`-Endpoint, `WATCH`/`MULTI`-Fallback); German
  compounds are written as one word (*Statuscode*, *Idempotenzschlüssel*, *Datenbanktransaktion*).
- Section names in italics, as in `README.md` (*Storage-Ausfälle*).
- Decimal comma in prose (`0,1 s`); code stays as it is. *e.g.* is *z. B.*
- *response* (HTTP) is Response and *reply* (Redis) is Antwort, so that the two stay apart; *key* is Schlüssel.
- After a link to a page of `docs/`: `(auf Englisch)`.

| English | Deutsch |
|---|---|
| idempotency / idempotency key | Idempotenz / Idempotenzschlüssel |
| decorator | Dekorator |
| endpoint | Endpoint |
| request / response | Request / Response |
| header | Header |
| body | Body |
| status code | Statuscode |
| query parameters | Query-Parameter |
| request signature | Request-Signatur |
| hash | Hash |
| cache, cached | Cache, gecacht |
| replay | (aus dem Cache) ausliefern |
| retry | Retry; wiederholen |
| (storage) backend | (Storage-)Backend |
| lock | Lock |
| lease | Lease |
| owner token | Token des Besitzers |
| take / hold / release a lock | einen Lock nehmen / halten / freigeben |
| refresh a lock | erneuern |
| take over a key | den Schlüssel übernehmen |
| expire | ablaufen |
| exception / raise | Exception / auslösen |
| exception handler | Handler |
| default | Standard, Standardwert |
| timeout | Timeout |
| worker thread / threadpool | Worker-Thread / Threadpool |
| event loop | Event-Loop |
| process | Prozess |
| concurrency | Nebenläufigkeit |
| connection / connection pool | Verbindung / Connection-Pool |
| server / client | Server / Client |
| user / tenant | Benutzer / Mandant |
| credentials | Zugangsdaten |
| command (Redis) | Befehl |
| reply (Redis) | Antwort |
| Lua scripting / script | Lua-Skripting / Lua-Skript |
| transaction | Transaktion |
| fallback | Fallback |
| permission | Berechtigung |
| prefix | Präfix |
| slot / hash tag | Slot / Hash-Tag |
| persistence / failover / replica / eviction | Persistenz / Failover / Replica / Verdrängung |
| side effect | Seiteneffekt |
| exactly once | genau einmal |
| streaming / file response | Streaming-Response / File-Response |
| sync / async | synchron / asynchron |
| in-memory | In-Memory |
| dependency (FastAPI) | Abhängigkeit |
| pre-release / release candidate | Vorabversion / Release Candidate |
| changelog | Changelog |
| compatibility | Kompatibilität |
| log (an error) | protokollieren |
| best effort | nach bestem Bemühen (Best Effort) |
| stall, stalled | hängen, hängend |
| OpenAPI schema | OpenAPI-Schema |
| parameter (of a function) | Parameter |
| cookie | Cookie |
| eviction policy (`maxmemory-policy`) | Policy (Verdrängungs-Policy) |
| coroutine function | Coroutine-Funktion |
| base class | Basisklasse |
| logger / logging (Python) | Logger / Logging |
| last-resort handler (Python's logging) | Last-Resort-Handler |
| memory allocator / size class | Speicher-Allocator / Größenklasse (Size Class) |
| maintenance notifications (redis-py) | Wartungsbenachrichtigungen (Maintenance Notifications) |
| access token | Access-Token |
| cancel / cancellation | abbrechen / Abbruch |
| middleware | die Middleware |
| cancel scope (anyio) | der Cancel-Scope |
| time limit | die Frist |
| serialize | serialisieren |
| scope (`key_scope`) | Scope (der Scope) |
| identity / authenticate / authorize | Identität / authentifizieren / autorisieren |
| session | Session |
| mount / sub-application | mounten / Unteranwendung |
| path template (of a route) | Pfadvorlage |
| awaitable | Awaitable |
| annotation (of a parameter) | Annotation |
| signature (of a function) | Funktionssignatur |
| closure | Closure |
| bound method | gebundene Methode (bound method) |
| coroutine | Coroutine |
| evaluate (an annotation) | auswerten |
| coalesce / coalescing (`@coalesce`) | zusammenführen / Zusammenführen (Coalescing) |
| run (of the endpoint) | Ausführung (des Endpoints) |
| hand out (a response) | verteilen |
| deadline | Deadline |
| group of requests | Gruppe von Requests |
| tracing header | Tracing-Header |
| client certificate (mTLS) | Client-Zertifikat (mTLS) |
| freshness / scope (how far coalescing reaches) | Aktualität / Reichweite |
| worker process | Worker-Prozess |
| raw path / raw query string / root path | roher Pfad / roher Query-String / Root-Pfad |
| upstream service | Upstream-Dienst |
| claim (a run, in Redis) / renew it | Claim, beanspruchen / erneuern |
| namespace (`namespace`) | Namespace |
| pod | Pod |
| poll | abfragen (Poll) |
| publish (a response, in Redis) | veröffentlichen |
| close (a run, in Redis) | schließen |
| release (a run, in Redis) | freigeben / Freigeben |
| mark (that a closed run leaves in Redis) | Markierung |
| circuit breaker | Circuit Breaker |
| round trip | Roundtrip |
| metadata (of `Annotated`) | Metadaten (Metadata) |
| type alias | Typalias |
| backend object (one `RedisBackend` instance) | Backend-Objekt |
| rolling deploy | Rolling Deployment |
| snapshot | Snapshot |
| edge (proxies, CDNs) | Rand des Netzes (Edge) |
| time to live (of a cached response) | Lebensdauer |
| unique constraint (database) | Unique-Constraint |
