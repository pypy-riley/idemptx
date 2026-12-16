<!-- source: README.md sha256:99a3327da256cacaf1d00981b993e1ff63156f43c1f6f01b82809d2416695571 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | **Deutsch**

> Dieses Dokument ist eine Übersetzung der englischen [README.md](README.md). Bei Abweichungen gilt die englische Fassung. Die ausführliche Dokumentation (`docs/`) gibt es nur auf Englisch.

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> Ein minimaler Idempotenz-Dekorator für FastAPI mit austauschbaren Backends, entwickelt für Zahlungen und für APIs, bei denen Retries sicher sein müssen.

Unterstützt Redis als Backend für Deduplizierung, verteilte Locks und das Caching von Responses.

---

## ✨ Funktionen

- ✅ Unterstützt den `Idempotency-Key`-Header ohne weitere Konfiguration
- 🔒 Lock auf Redis-Basis gegen doppelte Ausführung
- ⚡️ Synchrone und asynchrone Backends mit automatischer Erkennung
- 🧠 Validierung der Request-Signatur (Methode + Pfad + sortierte Query + Body, standardmäßig dazu die Header `Authorization` und `Cookie`)
- 👥 Optionales `key_scope`, das die Schlüssel verschiedener Benutzer oder Mandanten voneinander trennt
- 🤝 Optionales `@coalesce`, mit dem sich gleichzeitige identische `GET`-Requests ohne `Idempotency-Key` eine Ausführung des Endpoints teilen, innerhalb jedes Workers oder, über ein Redis, das Lua-Skripte ausführt, über Worker und Pods hinweg
- ⏳ Konfigurierbares Verhalten von `wait_timeout`
- 🔁 Exakte Auslieferung der Response aus dem Cache (Body-Bytes, Statuscode und Header) für dict, list, Pydantic-Modelle, Routen mit `response_model` und jede `Response`, die nicht streamt
- 🚫 5xx-Responses werden standardmäßig nicht gecacht, sodass ein Retry nach einem vorübergehenden Fehler gelingen kann
- 🧵 Funktioniert mit `async def`- und einfachen `def`-Endpoints
- 🔢 In-Memory-Backend für Tests und lokale Nutzung

---

## 📦 Installation

```bash
pip install idemptx
```

Erfordert Python 3.10 oder neuer und installiert redis-py `>=4.5.5,<9`. Welche Redis-Server unterstützt werden und auf welche Client-Einstellungen es ankommt, steht unter [Redis-Kompatibilität](#-redis-kompatibilität).

---

## 🚀 Schnellstart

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

> ⚠️ Ihr Endpoint braucht einen Parameter mit der Annotation `Request`. Der Name ist beliebig (z. B. `req: Request`).

Clients senden im `Idempotency-Key`-Header für jeden Vorgang einen neuen, zufälligen Wert, etwa eine UUID v4, und bei jedem Retry dieses Vorgangs denselben Schlüssel mit demselben Request. Warum der Schlüssel nicht vorhersagbar sein darf, lesen Sie unter *Isolation zwischen Benutzern* in den Einschränkungen.

---

## 💡 Beispiele

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) ist eine Zahlungs-API, die mit Redis in Docker Compose läuft, mit den Einstellungen, die dieses Dokument für Zahlungen empfiehlt. Starten Sie sie mit `docker compose up --build` und führen Sie dann ihre Demo aus, `python3 client.py`: Die Demo wiederholt eine Zahlung, verwendet deren Idempotenzschlüssel für eine andere Zahlung, wiederholt eine Zahlung, die noch läuft, und sendet eine ohne Idempotenzschlüssel; dabei gibt sie jede Response aus und wie oft jede Zahlung abgebucht wurde. Die README des Beispiels erklärt jede Response und jede Einstellung.

---

## 🚦 Fehler-Responses

`@idempotent` meldet Probleme, indem es Exceptions auslöst. `install_exception_handlers(app)` registriert einen Handler, der darauf mit den Statuscodes antwortet, die der IETF-Entwurf [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) empfiehlt. Ohne ihn behandelt FastAPI sie als unbehandelte Fehler, und der Client erhält einen `500 Internal Server Error`.

| Situation | Exception | Status | Zusätzliche Header |
|---|---|---|---|
| `Idempotency-Key`-Header fehlt (und `required=True`) | `MissingKeyException` | `400` | |
| Schlüssel mit einem Request anderer Signatur wiederverwendet (und `validate_signature=True`) | `ConflictRequestException` | `422` | |
| Schlüssel wird noch von einem anderen Request verarbeitet | `RequestInProgressException` | `409` | `Retry-After: 1` |

Der Body hat das übliche Fehlerformat von FastAPI, z. B. `{"detail": "Missing Idempotency-Key"}`. Jede Exception stellt außerdem `status_code`, `detail` und `headers` bereit, sodass Sie daraus Ihre eigene Response bauen können.

Eine `HTTPException`, die `key_scope` auslöst, erreicht den Client unverändert. Löst es eine andere Exception aus oder gibt es einen Wert zurück, der kein gültiger Scope ist (ein String, der nicht leer ist, nicht nur aus Leerraum besteht und sich als UTF-8 kodieren lässt), scheitert der Request mit einem `RuntimeError`, einer `500`, ob der Handler installiert ist oder nicht: siehe [Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)](#schlüssel-pro-benutzer-oder-mandant-trennen-key_scope).

Ein Request wird mit der Response verglichen, die für seinen Schlüssel gespeichert ist. Ein anderer Request, der gesendet wird, während der erste mit diesem Schlüssel noch läuft, erhält daher `409` (oder wartet, mit `wait_timeout`), nicht `422`. `422` erhält er, sobald die erste Response gespeichert ist; wird diese Response nicht gecacht (siehe `cache_status_codes`), läuft er stattdessen als neuer Request.

> ⚠️ Verhaltensänderung in 0.3.0: Ein Schlüssel, der mit einem anderen Request wiederverwendet wird, ergibt eine **422**. 0.2.x brachte keinen Handler mit, und die eigenen Tests dieses Projekts bildeten den Fall auf 409 ab. Um bei 409 zu bleiben, registrieren Sie einen eigenen Handler für `ConflictRequestException`.

Ein Handler, den Sie selbst für eine dieser Exceptions registrieren, hat Vorrang vor dem aus `install_exception_handlers`. Ein Handler für ihre Basisklasse `IdempotencyException` hat nur dann Vorrang, wenn Sie ihn nach dem Aufruf von `install_exception_handlers(app)` registrieren: Vorher registriert, wird er ersetzt. Um den Wert von `Retry-After` zu ändern, setzen Sie `RequestInProgressException.default_retry_after` (in Sekunden).

---

## 🔧 Fortgeschrittene Verwendung

Siehe [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) (auf Englisch).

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

Das Beispiel führt alle Optionen in der Reihenfolge der Parameter von `idempotent()` auf. Die letzte, `key_scope`, kann nur per Name übergeben werden; `user_scope` steht für eine Funktion wie die in [Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)](#schlüssel-pro-benutzer-oder-mandant-trennen-key_scope).

### `key_ttl` wählen

Siehe [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) (auf Englisch).

Ein Retry erhält die gespeicherte Response nur, solange sie im Cache liegt, also `key_ttl` Sekunden lang, nachdem der erste Request sie gespeichert hat. Ein später mit demselben `Idempotency-Key` gesendeter Request führt den Endpoint erneut aus, als neuer Request. Wählen Sie ein `key_ttl`, das länger ist als die Zeit, innerhalb derer Ihre Clients einen Request erneut senden können:

- Der Standard, 1 Stunde, deckt die automatischen Retries eines Clients ab und einen Request, der nach einem kurzen Ausfall erneut gesendet wird, z. B. von einem Client, der seine Verbindung für einige Minuten verloren hat.
- Für Operationen, die nicht zweimal laufen dürfen, wie Zahlungen und Bestellungen, verwenden Sie 24 Stunden und reservieren dafür Redis-Speicher, wie unten gezeigt. Zum Vergleich: Die API v1 von Stripe entfernt Idempotenzschlüssel, sobald sie mindestens 24 Stunden alt sind ([Idempotent requests](https://docs.stripe.com/api/idempotent_requests)), und das Idempotenz-Utility von Powertools for AWS Lambda bewahrt seine Datensätze standardmäßig 1 Stunde lang auf ([Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)).

**Speicher.** Redis hält jede in den letzten `key_ttl` Sekunden gecachte Response, sodass sie ungefähr Folgendes belegen:

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

### Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)

Siehe [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (auf Englisch).

Was Sie beachten sollten:

- **Beim Ausliefern aus dem Cache läuft der Endpoint nicht**, also auch keine Prüfung in seinem Rumpf. Authentifizieren und autorisieren Sie jeden Request in einer Abhängigkeit oder einer Middleware, die auch beim Ausliefern laufen. Sonst erhält ein Request, dessen Berechtigungen inzwischen eingeschränkt wurden, z. B. einer mit einem Token, das keine Zahlungen mehr ausführen darf, und `signature_headers=()`, weiterhin die für seinen Scope gespeicherte Response.
- **Verwenden Sie eine authentifizierte und stabile Identität.** Der Scope entscheidet, wessen Responses ein Request erhalten kann. Leiten Sie ihn aus dem ab, was Ihre Authentifizierung geprüft hat, nie aus einem Header oder Parameter, den der Client nach Belieben setzen kann (ein Mandanten-Header ist in Ordnung, sobald Ihre Anwendung geprüft hat, dass der Benutzer zu diesem Mandanten gehört). Verwenden Sie weder das Token noch eine E-Mail-Adresse noch einen Anzeigenamen, die sich ändern oder wiederverwendet werden können: Verwenden Sie stabile IDs, die nie an jemand anderen vergeben werden.
- **Lieber scheitern als teilen.** Hat ein Request keine Identität, lösen Sie eine Exception aus. Formatieren Sie weder `None` noch eine leere ID in den String (`f'user-v1:{None}'` ist ein gültiger Scope, für jeden solchen Request derselbe), und weichen Sie nicht auf einen geteilten Wert wie `'anonymous'` aus.

**`signature_headers` mit `key_scope`.** Innerhalb eines Scopes gilt die Prüfung der Signatur weiterhin, also behalten Sie den Standardwert `('authorization', 'cookie')`, es sei denn, Sie haben einen Grund, ihn zu ändern. Mit dem Standardwert erhält ein Retry, der mit einem erneuerten Access-Token gesendet wird, eine `422`, wie ohne `key_scope`. Ist der Scope der authentifizierte Benutzer, können Sie `authorization` weglassen, `signature_headers=('cookie',)`, damit ein solcher Retry stattdessen die gespeicherte Response erhält, aber nur, wenn eine Response an jedes Token und jede Session dieses Benutzers gehen darf: Der Retry erhält sie genau so, wie sie gespeichert wurde, samt Body und `Set-Cookie`-Headern, sodass eine Session mit weniger Berechtigungen oder auf einem anderen Gerät erhielte, was die erste bekommen hat. Lassen Sie `cookie` nur unter derselben Bedingung weg, und behalten Sie jeden weiteren Header, von dem Ihre Responses abhängen.

**`key_scope` einschalten, ändern oder ausschalten.** Bei einem Upgrade von 0.3.x oder 0.4.0 auf 0.4.1, ohne `key_scope` zu setzen oder andere Optionen zu ändern, behalten Requests, deren Header-Namen alle kleingeschrieben sind, ihre Speicherschlüssel und Signaturen: Prozesse mit und ohne das Upgrade teilen für solche Requests Locks und gespeicherte Responses, sodass Sie sie einzeln aktualisieren können. Vor 0.4.1 fand idemptx den `Idempotency-Key` und die Header in `signature_headers` nur unter kleingeschriebenen Namen: Wenn ein Server oder eine Middleware Ihrer Anwendung Namen in anderer Groß- und Kleinschreibung übergibt, lesen Sie die [Hinweise zum Upgrade von 0.4.0 im Changelog](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040), bevor Sie aktualisieren. Ein Upgrade von 0.2.x ist anders: 0.3.0 und spätere Versionen lesen die Responses und Locks nicht, die 0.2.x gespeichert hat, folgen Sie daher vor dem Deployment den [Upgrade-Schritten im Changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x). `key_scope` an einem Endpoint zu setzen, zu ändern, was es zurückgibt, oder es zu entfernen, ändert die Schlüssel der Requests dieses Endpoints: Ein Versuch, der vor der Änderung gesendet wurde, und sein Retry danach teilen keinen Lock und keine gespeicherte Response mehr, sodass der Retry den Endpoint erneut ausführt, selbst während der erste Versuch noch läuft. idemptx sucht einen Request nie unter beiden Schlüsseln (keine doppelten Lesezugriffe): Es kann nicht beide atomar prüfen, und eine ohne Scope gespeicherte Response hält nicht fest, wem sie gehörte. Auch das Abwarten von `lock_ttl` oder `key_ttl` macht die Änderung nicht sicher: Ein Request behält seinen Lock, solange er läuft, und ein Client kann später als `key_ttl` einen Retry senden. Deshalb:

- Ändern Sie alle Prozesse, die den Endpoint bedienen, gemeinsam, oder routen Sie Requests so, dass alle Versuche einer Operation Prozesse mit derselben Einstellung erreichen: Prozesse mit verschiedenen Einstellungen sehen die Locks der anderen nicht.
- Nehmen Sie die Änderung vor, während kein Request des Endpoints in Bearbeitung ist, oder senden Sie die Requests von Operationen, die vor der Änderung begonnen haben, weiter an Prozesse mit der alten Einstellung, solange Clients sie wiederholen können.
- Schützen Sie, was nicht zweimal geschehen darf, auch in dem System, das es festhält, wie unter [Bekannte Einschränkungen des Locks](#bekannte-einschränkungen-des-locks) beschrieben, damit ein Retry, der den Endpoint erneut ausführt, seinen Seiteneffekt nicht wiederholen kann: Halten Sie eine eindeutige ID der Operation in derselben Datenbanktransaktion fest, oder geben Sie einem Zahlungsanbieter, der Idempotenzschlüssel unterstützt, eine ID der Operation. Reichen Sie ihm den `Idempotency-Key` nur dann unverändert weiter, wenn der Anbieter Schlüssel nach derselben Identität trennt wie Ihr Scope, z. B. weil jeder Mandant ein eigenes Konto beim Anbieter hat: Über ein Konto, das sich mehrere Mandanten teilen, würden zwei Mandanten, die denselben Schlüssel senden, das Ergebnis einer einzigen Operation erhalten. Andernfalls reichen Sie eine ID weiter, die sich zwischen Mandanten und zwischen Operationen unterscheidet und bei jedem Versuch dieselbe ist, etwa `json.dumps([tenant_id, idempotency_key])` oder die ID einer Bestellung, die der Client mit jedem Versuch sendet.
- Operationen, die vor der Änderung begonnen haben, behalten ihre ID beim nachgelagerten System: Ändert sich mit der Einstellung, was Sie an den Anbieter weiterreichen, so reichen Sie für die Retries dieser Operationen weiterhin die frühere ID weiter, ob Sie `key_scope` einschalten oder wieder ausschalten.

### Lock und Nebenläufigkeit

Siehe [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency) (auf Englisch).

### Storage-Ausfälle

Siehe [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures) (auf Englisch).

### Logging

Siehe [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging) (auf Englisch).

---

## 🤝 Gleichzeitige Requests ohne Idempotency-Key zusammenführen

Siehe [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md) (auf Englisch).

### Was es tut und was nicht

Siehe [What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not) (auf Englisch).

`@coalesce()` sorgt dafür, dass sich gleichzeitige identische `GET`- und `HEAD`-Requests ohne `Idempotency-Key` eine Ausführung des Endpoints teilen: Während einer von ihnen ihn ausführt, warten die anderen mit demselben Schlüssel, und jeder erhält eine Kopie seiner Response, statt den Endpoint erneut auszuführen. Das hilft einem Endpoint, der langsam oder teuer auszuführen ist, etwa einem Bericht oder einem Aufruf eines anderen Dienstes, wenn viele Clients gleichzeitig dasselbe anfragen. Es wird pro Route eingeschaltet (Opt-in).

- **Das ist keine Idempotenz.** Nichts wird gecacht: Ein Request, der ankommt, nachdem die Response verteilt wurde, führt den Endpoint erneut aus. Es kann nicht verhindern, dass ein Schreibvorgang, etwa eine Zahlung, zweimal geschieht; verwenden Sie dafür `@idempotent`.
- **Es arbeitet nach bestem Bemühen (Best Effort).** Wenn eine Response nicht geteilt werden kann, der Endpoint eine Exception auslöst, das `wait_timeout` eines Requests abläuft oder bereits für `max_in_flight` Schlüssel Requests zusammengeführt werden (Coalescing), führt der Request den Endpoint selbst aus. `@coalesce` antwortet nie mit einem eigenen Fehler.
- **Requests werden innerhalb jedes Event-Loops zusammengeführt**, das heißt in der Regel innerhalb jedes Worker-Prozesses: Ein Request, der bei einem anderen Worker ankommt, führt den Endpoint dort aus. Mit einem Redis-`storage_backend`, dessen Server Lua-Skripte ausführt, werden sie auch über Worker und Pods hinweg zusammengeführt: siehe [Über Worker und Pods hinweg](#über-worker-und-pods-hinweg).

- <a name="beispiel"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example) (auf Englisch)

### Welche Requests gleich sind

Siehe [Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same) (auf Englisch).

**`ignore_headers`** lässt Header aus dem Schlüssel weg, etwa Tracing-Header, die sich bei jedem Request unterscheiden und je zwei Requests voneinander trennen würden: `traceparent`, `tracestate`, `baggage`, `x-request-id`, `x-amzn-trace-id`, `cf-ray`, `x-cloud-trace-context`, `sentry-trace`. Lassen Sie nur Header weg, von denen Ihre Responses nicht abhängen. `authorization`, `proxy-authorization`, `cookie`, `host` und `x-api-key` können nicht weggelassen werden (`ValueError` beim Anwenden des Dekorators).

**`key_scope`** erwartet eine Funktion mit demselben Vertrag wie `@idempotent(key_scope=...)`, beschrieben unter [Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)](#schlüssel-pro-benutzer-oder-mandant-trennen-key_scope): Requests mit verschiedenen Scopes teilen nie eine Response. Der Scope unterteilt Requests; er autorisiert sie nicht. Authentifizieren und autorisieren Sie in einer Abhängigkeit, und lassen Sie `key_scope` die Identität lesen, die diese Abhängigkeit geprüft hat. Die Funktion wird für jeden Request, der zusammengeführt werden kann, einmal aufgerufen, nach `key_func`; eine `HTTPException`, die sie auslöst, erreicht den Client unverändert, und alles andere, was sie auslöst oder zurückgibt und kein gültiger Scope ist, lässt den Request mit einer `500` scheitern, wie bei `@idempotent`. Mit einem Scope bleiben die Header im Schlüssel: Benutzer eines Mandanten, deren Zugangsdaten sich unterscheiden, teilen dennoch keine Response.

**`key_func`** erwartet eine Funktion, die den `Request` erhält, synchron oder asynchron wie `key_scope`, und deren Ergebnis im Schlüssel für den rohen Query-String steht, z. B. die sortierten Query-Parameter ohne Tracking-Parameter wie `utm_source`. Sie ersetzt die Query und nichts anderes: Die Methode, der Pfad, die Header, der Scope und der Body bleiben im Schlüssel. Gibt sie `None` zurück, führt der Request den Endpoint selbst aus. Sie muss einen String von höchstens 4.096 Bytes in UTF-8 zurückgeben, der nicht leer ist und nicht nur aus Leerraum besteht, oder `None`; ihre Fehler werden wie die von `key_scope` behandelt. Werden Zugangsdaten in der Query übertragen (`?api_key=...`), muss das Ergebnis sie beibehalten.

**`public=True`** erklärt, dass die Response nicht davon abhängt, wer fragt: Der Schlüssel enthält nur die Header `Host`, `Accept`, `Accept-Encoding` und `Accept-Language`, sodass Requests verschiedener Benutzer und mit verschiedenen Zugangsdaten sie teilen. Damit gehen zwei Schutzmaßnahmen einher: Eine `3xx`-Response, deren `Location` sich zwischen Benutzern unterscheiden kann, und eine Response mit `Cache-Control: private` (pro Endpoint wird einmal eine Warnung protokolliert) werden nie geteilt. Es lässt sich nicht mit `key_scope` kombinieren, und mit `ignore_headers` nur, wenn es leer ist (`TypeError`). Verwenden Sie es nur für Responses, die für alle gleich sind, etwa einen öffentlichen Katalog.

**Identität, die nicht in den Headern steht.** Ein Client-Zertifikat (mTLS), die Adresse des Clients, ein Identitäts-Header, den ein Proxy hinzufügt und den Sie mit `ignore_headers` weggelassen haben, oder ein Token in der Query, das `key_func` verwirft: Requests, die sich nur darin unterscheiden, haben denselben Schlüssel und teilen eine Response. Nehmen Sie eine solche Identität mit `key_scope` in den Scope auf. idemptx kann nicht jede Art erkennen, auf die eine Anwendung ihre Clients identifiziert. Anonyme Requests, die in jeder Hinsicht gleich sind, werden zusammengeführt, wie beabsichtigt.

- <a name="welche-responses-geteilt-werden"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared) (auf Englisch)
- <a name="warten-deadlines-und-abbruch"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation) (auf Englisch)
- <a name="mit-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent) (auf Englisch)

### Aktualität und Reichweite

Siehe [Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope) (auf Englisch).

Eine Gruppe von Requests wird geschlossen, wenn die Response ihrer Ausführung verteilt wird: Ein Request, der ab dann ankommt, startet eine neue Ausführung. Eine Response ist also höchstens eine Ausführung des Endpoints alt. Ein Request, der ankommt, während ein identischer läuft, erhält dessen Response, auch wenn dazwischen ein Schreibvorgang stattgefunden hat: Das ist es, was Zusammenführen bedeutet. Um zu lesen, was ein Client gerade geschrieben hat, senden Sie einen Request, der nicht zusammengeführt wird, z. B. indem Sie `key_func` für ihn `None` zurückgeben lassen.

Ohne Redis-`storage_backend`, oder mit einem, dessen Server keine Lua-Skripte ausführt, werden Requests pro Event-Loop zusammengeführt. Mit mehreren Workern führt jeder Worker den Endpoint für jede Gruppe gleichzeitiger Requests, die ihn erreicht, einmal aus.

Mit einem, der sie ausführt, wird eine Gruppe von Requests in mehreren Prozessen in Redis in einem Skript geschlossen, bevor einer von ihnen die Response erhält: Ein Request, der ab dann ankommt, startet in jedem Prozess eine neue Ausführung. Die Ausführung veröffentlicht ihre Response in Redis erst, nachdem sie geschlossen ist und die Response verteilt hat, für 2 Sekunden, und nur, wenn sich ihr Requests anderer Prozesse angeschlossen haben, bevor sie geschlossen wurde: Nur diese erhalten sie. Schlägt das Schließen der Ausführung fehl oder dauert es insgesamt länger als 100 ms (jeder seiner Roundtrips eingeschlossen, zwei mehr, wenn Redis das Skript verloren hat), wird die Response trotzdem verteilt und nichts veröffentlicht: Die Requests anderer Prozesse, die auf die Ausführung gewartet haben, und ein Request, der sich ihr in Redis anschließt, bevor Redis weiß, dass sie geschlossen ist, gehen zu einer neuen Ausführung über. Das gilt, solange Redis seine Daten behält: Springt sein Zustand in der Zeit zurück, weil seine Uhr zurückgestellt wurde, während es den Zähler der Ausführungen einer Gruppe verlor, weil es aus einem älteren Snapshot wiederhergestellt wurde oder weil ein Failover bestätigte Schreibvorgänge verlor, kann eine bereits verteilte Ausführung in Redis erneut beginnen, und ein Request, der sich ihr anschließt, erhält diese Response. Verhindern Sie, dass die Uhr des Redis-Servers zurückspringt (lassen Sie NTP sie allmählich anpassen, per *Slew*), und stellen Sie das Redis, das das Zusammenführen nutzt, nicht aus einem alten Snapshot wieder her. Solange Redis ausfällt, führt jeder Worker nur seine eigenen Requests zusammen, und zwei Worker können den Endpoint für dieselbe Gruppe von Requests jeweils ausführen.

- <a name="einschränkungen-des-zusammenführens"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing) (auf Englisch)

### Über Worker und Pods hinweg

Siehe [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods) (auf Englisch).

**Was in `namespace` gehört.** idemptx unterscheidet Routen anhand ihres Pfads, wie er deklariert ist (`/{x:int}` und `/{x:str}` sind zwei Routen), des Moduls und des qualifizierten Namens (Qualified Name) des Endpoints sowie des Response-Modells (ein generisches wie `Page[Item]` mit Pydantic 2 anhand seines Modells und des Moduls und Namens jedes Arguments) und der Einstellungen der Route. Den Rest dessen, was zwei Responses unterscheidet, sieht es nicht: die logische App, ihre Datenquelle, die Region und Umgebung des Deployments, die Version des Response-Formats. Schreiben Sie das in `namespace` (höchstens 1.024 Bytes in UTF-8; es geht gehasht in die Redis-Schlüssel ein), und ändern Sie ihn, wenn alte und neue Prozesse eines Rolling Deployments keine Responses teilen dürfen. Zwei Apps, die eine Factory mit denselben Routen baut, brauchen je einen eigenen Namespace, wenn sie unterschiedliche Daten lesen:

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

## 🔀 Asynchrones Redis-Backend

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis-Kompatibilität

Siehe [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) (auf Englisch).

| Unterstützt | In der CI getestet |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, die neueste 5.x, 6.x und 7.x sowie das neueste Release, das der Bereich zulässt |
| Redis-Server 7.x, 8.x | `redis:7-alpine` und `redis:8-alpine`, Standalone |
| Backends | `RedisBackend` (synchron) und `AsyncRedisBackend` (`redis.asyncio`) |
| Client-Einstellungen | RESP2 und RESP3 (`protocol=2` / `3`), `decode_responses` an oder aus |

idemptx verwendet den Client, den Sie übergeben, so wie er ist: Es ändert nie sein Protokoll, seine Retries, seine Timeouts oder seinen Pool. Im Folgenden steht, was diese Einstellungen für idemptx bedeuten.

- **Retries und Timeouts** hängen von der redis-py-Version ab und davon, wie der Client erstellt wird (synchron wie asynchron; die Timeouts sind `socket_connect_timeout` und `socket_timeout`):

  | redis-py | Retries, `Redis(...)` | Retries, `Redis.from_url(...)` | Verbindungs- und Lese-Timeout |
  |---|---|---|---|
  | 4.5.5–5.x | keine (1 mit `retry_on_timeout=True`) | keine | keiner (wartet unbegrenzt) |
  | 6.x, 7.x | 3 | keine | keiner (wartet unbegrenzt) |
  | 8.x | 10 | keine | 5 s |

  Ein Request erneuert seinen Lock alle `lock_ttl / 3` Sekunden (10 s mit dem Standard `lock_ttl=30`). Wählen Sie `socket_timeout` so, dass ein Befehl samt aller Retries deutlich innerhalb dieser Zeit endet: Sonst kann eine hängende Verbindung die Erneuerungen aufhalten, bis der Lock abläuft, und ein Retry mit demselben Schlüssel führt den Endpoint dann ein zweites Mal aus. Retries verlängern auch die Zeit, bis ein Aufruf an ein nicht erreichbares Redis fehlschlägt, und `wait_timeout` bricht keinen Aufruf ab. Statt sich auf Standardwerte zu verlassen, die sich zwischen Versionen ändern, setzen Sie `retry` und `socket_timeout` selbst am Client.

  Retries sind auch wichtig, wenn Redis neu startet oder ein Failover stattfindet: Die Verbindungen im Connection-Pool des Clients werden dann geschlossen, und ohne Retries kann der erste Befehl auf jeder von ihnen mit `ConnectionError` fehlschlagen. Für idemptx ist das ein Storage-Ausfall (siehe *Storage-Ausfälle*): Der Request erhält `500`, bevor der Endpoint läuft, sodass nichts zweimal läuft, aber jeder Prozess beantwortet einige Requests mit `500`, bis seine Verbindungen ersetzt sind. In einem Test geschah das mit dem asynchronen Client von redis-py 4.5.5, 4.6 und 5.3 (5.3 nur, wenn er mit `Redis(...)` erstellt wurde) und mit `redis.asyncio.Redis.from_url(...)` von redis-py 8.1; der synchrone Client verband sich von selbst neu. Retries bei `ConnectionError` und `TimeoutError` verhinderten das mit jeder getesteten redis-py-Version, z. B. zwei Retries im Abstand von 20 bis 100 ms:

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

  Der asynchrone Client braucht die `Retry`-Klasse aus `redis.asyncio.retry`, der synchrone die aus `redis.retry`, und `Redis.from_url(...)` nimmt dieselben Argumente. Behalten Sie `retry_on_error` bei: Mit redis-py 4.x verhinderte `retry` allein den Fehler nicht. Setzen Sie auch `socket_connect_timeout`: Sonst wartet redis-py 8 bis zu 5 s auf den Verbindungsaufbau.

- **Speicherlimit und Verdrängung**: Jeder Schlüssel, den idemptx speichert, hat eine TTL (`key_ttl` für eine gecachte Response, `lock_ttl` für einen Lock). Sobald Redis `maxmemory` erreicht, kann daher jede `maxmemory-policy` außer `noeviction` sie verdrängen, die `volatile-*`-Policies eingeschlossen. Eine verdrängte Response lässt einen Retry den Endpoint erneut ausführen. Ein verdrängter Lock lässt einen Retry den Endpoint ausführen, während der erste Request ihn noch ausführt; der erste Request protokolliert `Lost idempotency lock ...`, wenn sein Endpoint bei der nächsten Erneuerung noch läuft. In einem Test mit Redis 7.4 und 8.12, die über `maxmemory` hinaus gefüllt wurden, verdrängte jede verdrängende Policy gespeicherte Responses, und alle außer `allkeys-lfu` und `volatile-lfu` verdrängten auch den Lock eines Requests, dessen Endpoint lief, sodass ein Retry den Endpoint ein zweites Mal ausführte.

  Verwenden Sie daher `maxmemory-policy noeviction` für das Redis, das idemptx nutzt, idealerweise ein Redis nur für idemptx: Die Policy gilt für den ganzen Server und lässt sich daher nicht mit einem Cache teilen, der auf Verdrängung angewiesen ist. Setzen Sie `maxmemory` mit reichlich Spielraum über der Schätzung in [`key_ttl` wählen](#key_ttl-wählen) und lassen Sie lange bevor `used_memory` (in `INFO memory`) den Wert erreicht einen Alarm auslösen; `evicted_keys` (in `INFO stats`) muss bei 0 bleiben. Redis verwendet standardmäßig `noeviction`, ein als Cache eingerichteter Server aber womöglich nicht, und die Standard-Parametergruppe von Amazon ElastiCache verwendet `volatile-lru` ([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)): Prüfen Sie `CONFIG GET maxmemory-policy` oder die Einstellungen Ihres Dienstes.
- **Nicht getestet und nicht unterstützt**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), der hiredis-Parser und clientseitiges Caching, für `@coalesce` wie für `@idempotent`. Insbesondere funktioniert auf Redis Cluster der `WATCH`/`MULTI`-Fallback des Locks nicht, und die Lock-Skripte brauchen den Cache-Eintrag und den Lock eines Requests im selben Slot: Dafür setzen die Schlüssel den Idempotenzschlüssel in einen `{...}`-Hash-Tag, was ein `prefix` mit `{` oder `}` zunichtemacht. Verwenden Sie keine geschweiften Klammern in `prefix`.

---

## 🔖 In-Memory-Backend (nur für Tests)

```python
from idemptx.backend import InMemoryBackend

backend = InMemoryBackend()

@app.post('/example')
@idempotent(storage_backend=backend)
async def create_something(request: Request):
    return {'ok': True}
```

> Hinweis: Nicht geeignet für Umgebungen mit mehreren Prozessen oder für die Produktion.

---

## 🔐 Response-Header

| Header | Beschreibung |
|---|---|
| `Idempotency-Key` | Wird an den Client zurückgegeben |
| `X-Idempotency-Signature` | Hash des Requests zur Konflikterkennung (wird mit `validate_signature=False` nicht gesetzt) |
| `X-Idempotency-Status` | `"hit"` (aus dem Cache ausgeliefert) oder `"new"` |

Eine aus dem Cache ausgelieferte Response hat die Header, mit denen sie gespeichert wurde, und kann daher `X-Idempotency-Signature` enthalten, wenn sie gespeichert wurde, bevor `validate_signature` ausgeschaltet wurde.

---

## ❗️Einschränkungen

Siehe [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (auf Englisch).

- **Was ausgeliefert wird**: die exakten Body-Bytes, der Statuscode und die Header, in ihrer ursprünglichen Reihenfolge (auch wiederholte Header wie mehrere `Set-Cookie`). Nur `Content-Length` wird nicht gespeichert: Er wird aus dem Body neu berechnet und folgt auf die gespeicherten Header. `StreamingResponse` und `FileResponse` werden nie gecacht: Sie werden durchgereicht, und pro Endpoint wird einmal eine Warnung protokolliert, sodass Retries den Endpoint erneut ausführen. Ausgelöste Exceptions (z. B. `HTTPException`) werden ebenfalls nicht gecacht.
- **Statuscodes**: 5xx-Responses werden standardmäßig nicht gecacht, sodass ein Retry erneut läuft. Mit `cache_status_codes` wählen Sie, was gecacht wird, z. B. `cache_status_codes=range(200, 300)` oder `range(100, 600)`, um alles zu cachen. Ein Retry nach einer Response, die nicht gecacht wurde, oder nachdem der Endpoint eine Exception ausgelöst hat, führt den Endpoint erneut aus und wiederholt damit, was der erste Versuch vor seinem Fehlschlag getan hat, z. B. eine Abbuchung, deren Bestätigung verloren ging: Geben Sie den `Idempotency-Key` an den Dienst weiter, der eine solche Änderung vornimmt, sofern er Idempotenzschlüssel unterstützt, oder entfernen Sie Duplikate dort, wo die Änderung festgehalten wird. Mit `key_scope` geben Sie den Schlüssel nur dann unverändert weiter, wenn dieser Dienst Schlüssel nach derselben Identität trennt wie der Scope (siehe *`key_scope` einschalten, ändern oder ausschalten*).
- **Request-Signatur**: die Methode, der Pfad, die Query-Parameter (nach Namen sortiert), der rohe Body und die in `signature_headers` aufgeführten Header (Standard: `('authorization', 'cookie')`). Andere Header (`User-Agent`, Tracing-IDs, ...) können sich zwischen Retries ändern. Mit `validate_signature=False` wird keine Signatur berechnet, und neue Responses erhalten keinen `X-Idempotency-Signature`-Header.
- **Isolation zwischen Benutzern**: Ohne `key_scope` besteht der Cache-Schlüssel nur aus der Methode, dem Pfad und dem `Idempotency-Key`; der Benutzer gehört nicht dazu. Was dann verhindert, dass ein Benutzer die gecachte Response eines anderen Benutzers erhält (samt Body und `Set-Cookie`, unverändert ausgeliefert), wenn beide denselben Schlüssel senden, ist die Prüfung der Signatur, und die funktioniert nur, wenn die Zugangsdaten in `signature_headers` stehen. Mit `key_scope` teilen Requests mit verschiedenen Scopes nie eine gecachte Response, und das Folgende gilt nur für Requests mit demselben Scope (siehe [Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)](#schlüssel-pro-benutzer-oder-mandant-trennen-key_scope)):
  - `Cookie` gehört zum Standard, damit Cookie-basierte Sessions genauso isoliert sind wie mit `Authorization`: Ein anderer Benutzer, der den Schlüssel wiederverwendet, erhält `ConflictRequestException` (eine 422 mit `install_exception_handlers`) statt der Response des ersten Benutzers.
  - Der Preis: Ein Retry, dessen `Cookie`-Header sich geändert hat (etwa weil die erste Response ein neues Cookie gesetzt hat oder sich ein Tracking-Cookie geändert hat), erhält ebenfalls `ConflictRequestException` (422). Sie können die Liste verkleinern, z. B. `signature_headers=('authorization',)`, müssen dann aber sicherstellen, dass ein `Idempotency-Key` nie zwischen Benutzern geteilt wird (z. B. indem Clients zufällige Schlüssel erzeugen und nicht wiederverwenden), oder dass verschiedene Benutzer mit `key_scope` immer verschiedene Scopes haben.
  - `Authorization` hat denselben Preis: Ein Client, der sein Access-Token zwischen zwei Versuchen eines Requests erneuert, wie es OAuth- und JWT-Clients tun, wenn ein Token abläuft, sendet den Retry mit einem anderen `Authorization`-Header, und auch dieser Retry erhält `ConflictRequestException` (422), obwohl er vom selben Benutzer kommt. Um das zu vermeiden, senden Sie alle Versuche eines Requests mit demselben Token, solange es gültig ist, z. B. indem Sie ein Token, das bald abläuft, vor dem ersten Versuch erneuern statt zwischen zwei Versuchen. Nimmt man `authorization` aus `signature_headers` heraus, vermeidet das es ebenfalls, aber dann müssen Sie, wie bei `Cookie`, sicherstellen, dass ein `Idempotency-Key` nie zwischen Benutzern geteilt wird. Ist `key_scope` der authentifizierte Benutzer, teilen verschiedene Benutzer nie einen Schlüssel, und Sie können `authorization` weglassen, wenn eine gespeicherte Response an jedes Token und jede Session desselben Benutzers gehen darf: Der Retry erhält sie genau so, wie sie gespeichert wurde, samt `Set-Cookie`, unabhängig von den Berechtigungen seines eigenen Tokens oder seiner eigenen Session (siehe *`signature_headers` mit `key_scope`*).
  - Authentifizieren sich Clients mit einem anderen Header (einem API-Schlüssel, einem Mandanten-Header, ...), fügen Sie ihn zu `signature_headers` hinzu. Ohne `key_scope` bieten eine leere Liste oder `validate_signature=False` überhaupt keine Isolation.
  - Clients sollten für jeden Vorgang einen zufälligen, nicht vorhersagbaren Schlüssel erzeugen, etwa eine UUID v4. Einen vorhersagbaren Schlüssel, etwa eine Bestellnummer, kann auch ein anderer Client mit derselben Methode und demselben Pfad verwenden. Mit dem Standardwert `wait_timeout=0` erhält der zweite von zwei Requests mit demselben Schlüssel `409`, solange der erste läuft. Sobald die Response des ersten gespeichert ist, und bis sie abläuft (`key_ttl`), erhält der zweite `422`, wenn sich ihre Signaturen unterscheiden und `validate_signature` aktiviert ist (der Standard); andernfalls wird ihm die Response des ersten aus dem Cache ausgeliefert. In keinem der beiden Fälle läuft der zweite Request. Ein anderer Client, der den Schlüssel zuerst verwendet, verhindert also, dass der Request läuft, für den der Schlüssel gedacht war, und einer, der ihn später verwendet, kann dessen Response erhalten, wenn ihre Signaturen übereinstimmen, wie wenn ein Schlüssel zwischen Benutzern geteilt wird. Mit `key_scope` kann das nur ein Client mit demselben Scope: Ein Client mit einem anderen Scope, der den Schlüssel verwendet, führt einen eigenen Request aus.
  - Für eine Isolation, die nicht von der Signatur abhängt, setzen Sie `key_scope` auf eine Identität, die Ihre Anwendung authentifiziert, etwa den Benutzer oder den Mandanten: Requests mit verschiedenen Scopes teilen dann nie einen Lock oder eine gecachte Response, auch nicht mit leerem `signature_headers` oder `validate_signature=False`.
- **Upgrade von 0.2.x**: 0.3.0 liest die Responses und Locks nicht, die 0.2.x gespeichert hat, daher dürfen die beiden Versionen nicht gleichzeitig dieselben Requests bedienen. Folgen Sie den [Upgrade-Schritten im Changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x).

### Bekannte Einschränkungen des Locks

Siehe [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock) (auf Englisch).

Der Lock ist eine Lease: Er lebt `lock_ttl` lang, sofern der Request, der ihn hält, ihn nicht rechtzeitig erneuert. idemptx startet den Endpoint nur, solange die Lease seines Requests gültig ist, aber eine Lease kann nicht dafür sorgen, dass die Seiteneffekte des Endpoints genau einmal eintreten. Wenn etwas auf keinen Fall zweimal passieren darf (eine Karte belasten, eine Bestellung versenden), erzwingen Sie das zusätzlich in dem System, das diesen Seiteneffekt speichert, zum Beispiel mit einem Unique-Constraint auf den Idempotenzschlüssel (mit `key_scope` auf den Schlüssel zusammen mit der Identität im Scope, etwa der Mandanten-ID) in derselben Datenbanktransaktion oder mit Fencing Tokens, die dieses System prüft.

---

## 📄 Lizenz

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
