<!-- source: README.md sha256:c45a7d0b7d49583acb9ea4fe5dc7b3f3a062fed1e5a1dbd0d9127a66229d0af6 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | **Deutsch**

> Dieses Dokument ist eine Übersetzung der englischen [README.md](README.md). Bei Abweichungen gilt die englische Fassung. Die ausführliche Dokumentation (`docs/`) gibt es nur auf Englisch.

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> Idempotenzschlüssel und das Zusammenführen von Requests (Request Coalescing) für FastAPI: `@idempotent` liefert Retries mit demselben `Idempotency-Key` die gespeicherte Response eines Schreibvorgangs, etwa einer Zahlung, aus, und `@coalesce` lässt gleichzeitige identische `GET`-Requests sich eine Ausführung des Endpoints teilen.

Beide können Redis als Backend nutzen, auf einem Server, der Lua-Skripte ausführt: `@idempotent` legt dort seine Locks und gecachten Responses ab, und `@coalesce` führt mit Redis Requests über Worker und Pods hinweg zusammen. Ohne Redis, oder wenn Redis ausfällt, führt `@coalesce` Requests innerhalb jedes Workers zusammen.

---

## ✨ Funktionen

- ✅ Unterstützt den `Idempotency-Key`-Header ohne weitere Konfiguration
- 🤝 Optionales `@coalesce`, mit dem sich gleichzeitige identische `GET`-Requests ohne `Idempotency-Key` eine Ausführung des Endpoints teilen, innerhalb jedes Workers oder, über ein Redis, das Lua-Skripte ausführt, über Worker und Pods hinweg
- 🔒 Lock auf Redis-Basis gegen doppelte Ausführung
- ⚡️ Synchrone und asynchrone Backends mit automatischer Erkennung
- 🧠 Validierung der Request-Signatur (Methode + Pfad + sortierte Query + Body, standardmäßig dazu die Header `Authorization` und `Cookie`)
- 👥 Optionales `key_scope`, das die Schlüssel verschiedener Benutzer oder Mandanten voneinander trennt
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

Erfordert Python 3.11 oder neuer und FastAPI 0.130.0 oder neuer (und damit Pydantic 2) und installiert redis-py `>=4.5.5,<9` und AnyIO `>=4.10.0,<5`. Welche Redis-Server unterstützt werden und auf welche Client-Einstellungen es ankommt, steht unter [Redis-Kompatibilität](#-redis-kompatibilität).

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

Clients senden im `Idempotency-Key`-Header für jeden Vorgang einen neuen, zufälligen Wert, etwa eine UUID v4, und bei jedem Retry dieses Vorgangs denselben Schlüssel mit demselben Request. Warum der Schlüssel nicht vorhersagbar sein darf, lesen Sie unter *Isolation between users* in [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (auf Englisch).

Der Client oben wird mit den Standardwerten von redis-py erstellt. Setzen Sie in der Produktion seinen Verbindungs-Timeout, seinen Lese-Timeout und eine Obergrenze für seine Retries selbst: siehe [Redis-Kompatibilität](#-redis-kompatibilität).

---

## 💡 Beispiele

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) ist eine Zahlungs-API, die mit Redis in Docker Compose läuft, mit den Einstellungen, die die Dokumentation für Zahlungen empfiehlt. Starten Sie sie mit `docker compose up --build` und führen Sie dann ihre Demo aus, `python3 client.py`: Die Demo wiederholt eine Zahlung, verwendet deren Idempotenzschlüssel für eine andere Zahlung, wiederholt eine Zahlung, die noch läuft, und sendet eine ohne Idempotenzschlüssel; dabei gibt sie jede Response aus und wie oft jede Zahlung abgebucht wurde. Die README des Beispiels erklärt jede Response und jede Einstellung.

---

## 📚 Dokumentation

Diese README ist ein Überblick. Die Einzelheiten stehen auf den Seiten von [`docs/`](https://github.com/pypy-riley/idemptx/blob/main/docs/README.md) (auf Englisch), die es nur auf Englisch gibt:

| Seite | Inhalt |
|---|---|
| [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) (auf Englisch) | Alle Optionen von `@idempotent`, `key_ttl` wählen, der Lock, Storage-Ausfälle, Logging |
| [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (auf Englisch) | Die Schlüssel verschiedener Benutzer oder Mandanten getrennt halten |
| [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md) (auf Englisch) | `@coalesce`: eine Ausführung des Endpoints unter gleichzeitigen identischen Requests teilen |
| [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) (auf Englisch) | Unterstützte Versionen, ACL-Berechtigungen, Timeouts und Retries des Clients, Speicher und Verdrängung |
| [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (auf Englisch) | Was gecacht und aus dem Cache ausgeliefert wird, Isolation zwischen Benutzern, was der Lock nicht garantiert |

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

Das Beispiel führt alle Optionen in der Reihenfolge der Parameter von `idempotent()` auf. Die letzte, `key_scope`, kann nur per Name übergeben werden; `user_scope` steht für eine Funktion wie die in [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (auf Englisch).

`storage_backend` ist erforderlich. Die übrigen Optionen, jeweils mit ihrem Standardwert (das Beispiel oben setzt einige davon auf andere Werte):

| Option | Standardwert | Was sie steuert |
|---|---|---|
| `key_ttl` | `3600` | Die Lebensdauer einer gecachten Response, in Sekunden. |
| `required` | `True` | Ob ein Request einen `Idempotency-Key` haben muss. Mit `False` nimmt `@idempotent` für einen Request ohne Schlüssel keinen Lock und cacht seine Response nicht. |
| `wait_timeout` | `0` | Wie lange ein Request höchstens auf einen anderen Request wartet, der den Lock für seinen Schlüssel hält, in Sekunden. `0` wartet nicht. |
| `validate_signature` | `True` | Ob ein Hash des Requests (Methode, Pfad, Query-Parameter, Body und `signature_headers`) mit dem für seinen Schlüssel gespeicherten verglichen wird. |
| `signature_headers` | `('authorization', 'cookie')` | Die Request-Header, die in den Hash eingehen. |
| `cache_status_codes` | `range(100, 500)` | Die Statuscodes, deren Responses für das Caching infrage kommen. Der Standardwert schließt 5xx aus. |
| `lock_ttl` | `30` | Die Lebensdauer des Locks, den ein Request auf seinen Schlüssel hält, in Sekunden. Der Request versucht, ihn zu erneuern, sodass der Endpoint länger als `lock_ttl` laufen kann. |
| `on_cache_error` | `'hold_lock'` | Was ein Request mit seinem Lock tut, wenn das Speichern seiner Response nicht bestätigt wurde: `'hold_lock'` versucht, ihn bis zum Ablauf von `lock_ttl` zu halten, `'release_lock'` versucht, ihn sofort freizugeben. |
| `key_scope` | `None` | Eine Funktion, die den Scope eines Requests zurückgibt, etwa die ID des authentifizierten Benutzers oder Mandanten. Mit `None` haben Requests keinen Scope. |

[Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) (auf Englisch) beschreibt jede Option ausführlich.

### `key_ttl` wählen

`key_ttl` ist die Lebensdauer einer gecachten Response. Ein Request, der den `Idempotency-Key` wiederverwendet, wenn die Response nicht mehr im Cache liegt, kann den Endpoint erneut ausführen; wählen Sie daher ein `key_ttl`, das länger ist als die Zeit, innerhalb derer Ihre Clients einen Request erneut senden können. Der Standardwert ist 1 Stunde; für Vorgänge, die nicht zweimal ausgeführt werden dürfen, etwa Zahlungen und Bestellungen, werden 24 Stunden empfohlen. [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) (auf Englisch) nennt die Gründe und schätzt den Redis-Speicher, den ein `key_ttl` belegt.

### Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)

Ohne `key_scope` teilen sich Requests mit derselben Methode, demselben Pfad und demselben `Idempotency-Key` einen Lock und eine gecachte Response, gleich wer sie sendet. `key_scope` nimmt eine Funktion entgegen, die den Scope eines Requests zurückgibt, einen String wie `user-v1:<id>` für den authentifizierten Benutzer: Requests mit verschiedenen Scopes teilen sich nie einen Lock oder eine gecachte Response.

- **Geben Sie eine authentifizierte und stabile Identität zurück.** Leiten Sie den Scope aus dem ab, was Ihre Authentifizierung geprüft hat, nie aus etwas, das der Client nach Belieben setzen kann, und verwenden Sie eine ID, die bei jedem Retry dieselbe ist und nie an jemand anderen vergeben wird. Hat ein Request keine Identität, lösen Sie eine Exception aus: Weichen Sie nicht auf einen geteilten Wert aus.
- **Authentifizieren und autorisieren Sie jeden Request in einer Abhängigkeit oder einer Middleware**, nicht im Rumpf des Endpoints: Der Endpoint läuft nicht für einen Request, der eine aus dem Cache ausgelieferte Response erhält, und auch nicht für einen, der eine von `@coalesce` geteilte Response erhält. Ein Scope gruppiert Requests nur; er autorisiert sie nicht.

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (auf Englisch) enthält ein Beispiel, alle Regeln für die Funktion und was zu tun ist, bevor Sie `key_scope` einschalten, ändern oder ausschalten.

### Lock und Nebenläufigkeit

Ein Request nimmt einen Lock auf seinen Schlüssel, bevor er den Endpoint ausführt, und versucht, ihn regelmäßig zu erneuern, während der Endpoint läuft, sodass der Endpoint länger als `lock_ttl` laufen kann. [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency) (auf Englisch) beschreibt, was geschieht, wenn der Lock abläuft, wenn ein Request abgebrochen wird und wenn sein Client die Verbindung trennt. Der Lock ist eine Lease, keine Garantie, dass die Seiteneffekte des Endpoints genau einmal eintreten: siehe [Bekannte Einschränkungen des Locks](#bekannte-einschränkungen-des-locks).

### Storage-Ausfälle

Wenn ein Aufruf des Storage-Backends eine Exception auslöst, behandelt idemptx sein Ergebnis als unbekannt, nicht als fehlgeschlagen: Der Befehl kann ausgeführt worden sein, bevor seine Antwort verloren ging. Wird das Speichern einer Response nicht bestätigt, kann der Client die Response trotzdem erhalten, und `on_cache_error` steuert nur, was der Request mit seinem Lock zu tun versucht, sofern er ihn noch hält. [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures) (auf Englisch) beschreibt jeden Fall.

### Logging

idemptx meldet, was Aufmerksamkeit braucht, etwa einen Lock, dessen Verlust es bemerkt hat, einen Cache-Schreibvorgang, den es nicht bestätigen konnte, oder einen ungültigen Scope, als Warnungen und Fehler des Loggers `idemptx` und der Logger darunter: [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging) (auf Englisch) enthält eine minimale Einrichtung für eine Anwendung, die Logging nicht konfiguriert.

---

## 🤝 Gleichzeitige Requests ohne Idempotency-Key zusammenführen

Mit `@coalesce()` können sich gleichzeitige identische `GET`- und `HEAD`-Requests ohne `Idempotency-Key` eine Ausführung des Endpoints teilen: Während einer von ihnen ihn ausführt, können andere mit demselben Schlüssel auf ihn warten und eine Kopie seiner Response erhalten, statt den Endpoint erneut auszuführen. Gedacht ist es für einen Endpoint, der langsam oder teuer auszuführen ist, etwa einen Bericht oder einen Aufruf eines anderen Dienstes, wenn viele Clients gleichzeitig dasselbe anfragen. Es wird pro Route eingeschaltet (Opt-in).

- **Es ist weder ein Cache noch ein Mittel, um Schreibvorgänge zu deduplizieren.** Es kann nicht verhindern, dass ein Schreibvorgang, etwa eine Zahlung, zweimal geschieht: Verwenden Sie für Retries eines Schreibvorgangs `@idempotent`.
- **Es arbeitet nach bestem Bemühen (Best Effort).** Ein wartender Request führt den Endpoint möglicherweise selbst aus, wenn die Response nicht geteilt werden kann, wenn die Ausführung, auf die er gewartet hat, eine Exception ausgelöst hat oder wenn sein `wait_timeout` abläuft. In keinem dieser Fälle erzeugt `@coalesce` einen eigenen Fehler.
- **Es wirkt innerhalb jedes Event-Loops**, das heißt in der Regel innerhalb jedes Worker-Prozesses. Mit einem Redis-`storage_backend`, dessen Server Lua-Skripte ausführt, kann sich das Zusammenführen (Coalescing) auf mehrere Worker und Pods erstrecken: siehe [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods) (auf Englisch).
- **Ein Lesezugriff kann einen Schreibvorgang verpassen, der sich mit ihm überschneidet.** Um zu lesen, was ein Client gerade geschrieben hat, senden Sie einen Request, der nicht zusammengeführt wird.
- **Behalten Sie alles im Schlüssel, was die Response verändert.** Standardmäßig enthält der Schlüssel jeden Request-Header und den Query-String. Lassen Sie keinen Header (`ignore_headers`) und keinen Query-Parameter (`key_func`) weg, von dem Ihre Responses abhängen, Zugangsdaten in der Query eingeschlossen; nehmen Sie eine Identität, die nicht in den Headern steht, mit `key_scope` in den Schlüssel auf; und verwenden Sie `public=True` nur für Responses, die für alle gleich sind, Fehler-Responses eingeschlossen.
- **Über Prozesse hinweg muss `namespace` unterscheiden, was idemptx nicht sehen kann**: die Anwendung, ihre Datenquelle, Region und Umgebung des Deployments und die Version des Response-Formats.

[Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md) (auf Englisch) enthält den Rest, Abschnitt für Abschnitt:

- <a name="was-es-tut-und-was-nicht"></a>[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not) (auf Englisch)
- <a name="beispiel"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example) (auf Englisch)
- <a name="welche-requests-gleich-sind"></a>[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same) (auf Englisch)
- <a name="welche-responses-geteilt-werden"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared) (auf Englisch)
- <a name="warten-deadlines-und-abbruch"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation) (auf Englisch)
- <a name="mit-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent) (auf Englisch)
- <a name="aktualität-und-reichweite"></a>[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope) (auf Englisch)
- <a name="einschränkungen-des-zusammenführens"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing) (auf Englisch)
- <a name="über-worker-und-pods-hinweg"></a>[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods) (auf Englisch)

---

## 🔀 Asynchrones Redis-Backend

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

Auch dieser Client wird mit den Standardwerten von redis-py erstellt: Was in der Produktion zu setzen ist, steht unter [Redis-Kompatibilität](#-redis-kompatibilität).

---

## 🧩 Redis-Kompatibilität

| Unterstützt | In der CI getestet |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, die neueste 5.x, 6.x und 7.x sowie das neueste Release, das der Bereich zulässt |
| Redis-Server 7.x, 8.x, der Lua-Skripte ausführt | `redis:7-alpine` und `redis:8-alpine`, Standalone |
| Backends | `RedisBackend` (synchron) und `AsyncRedisBackend` (`redis.asyncio`) |
| Client-Einstellungen | RESP2 und RESP3 (`protocol=2` / `3`), `decode_responses` an oder aus |

idemptx konfiguriert den Client, den Sie übergeben, nicht: Protokoll, Retries, Timeouts und Pool sind Ihre Sache. Das Folgende müssen Sie daher selbst einrichten:

- **Timeouts und Retries.** Setzen Sie `socket_connect_timeout`, `socket_timeout` und ein `retry` mit einer begrenzten Zahl von Retries selbst am Client, und wählen Sie die Werte so, dass ein fehlschlagender Befehl samt aller Retries deutlich innerhalb von `lock_ttl / 3` endet (10 s mit dem Standard-`lock_ttl`): Die Standardwerte von redis-py unterscheiden sich zwischen den Versionen, und mit manchen davon kann ein Befehl unbegrenzt warten. Die Clients in *Schnellstart* und *Asynchrones Redis-Backend* verwenden diese Standardwerte.
- **Speicher.** Verwenden Sie `maxmemory-policy noeviction` für das Redis, das idemptx nutzt: Jede andere Policy kann Locks und gecachte Responses verdrängen, sobald Redis `maxmemory` erreicht. Setzen Sie `maxmemory` mit reichlich Spielraum und lassen Sie lange bevor der Speicher ausgeht einen Alarm auslösen: Mit `noeviction` lehnt ein volles Redis stattdessen neue Locks und Responses ab.
- **Nicht getestet und nicht unterstützt**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), der hiredis-Parser und clientseitiges Caching. Verwenden Sie weder `{` noch `}` im `prefix` des Backends.

Redis speichert Bodys und Header von Responses, und darunter kann `Set-Cookie` sein; beschränken Sie daher den Zugriff auf Redis. [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) (auf Englisch) enthält die Einzelheiten zu jedem Punkt, ein Beispiel für einen solchen Client und die ACL-Berechtigungen, die idemptx braucht; [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) (auf Englisch) schätzt den Speicher, der zu reservieren ist; und [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock) (auf Englisch) enthält den Vertrag für ein eigenes Storage-Backend.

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

- **Nicht jeder Retry erhält die erste Response.** 5xx-Responses werden standardmäßig nicht gecacht, und eine ausgelöste Exception, eine `StreamingResponse` oder eine `FileResponse` wird nie gecacht, gleich was `cache_status_codes` besagt. Wurde keine Response gecacht, müssen Sie darauf vorbereitet sein, dass ein Retry den Vorgang und seine Seiteneffekte wiederholt.
- **Ohne `key_scope` teilen sich Requests mit derselben Methode, demselben Pfad und demselben `Idempotency-Key` einen Lock und eine gecachte Response, gleich wer sie sendet.** Lassen Sie die Prüfung der Signatur eingeschaltet (`validate_signature=True`, der Standard) und führen Sie in `signature_headers` jeden Header auf, der angibt, wer anfragt, oder von dem die Response abhängt: Der Standard enthält nur `authorization` und `cookie`.
- **Ein Upgrade oder eine Änderung an `key_scope` kann Speicherschlüssel oder Signaturen ändern.** 0.2.x darf nicht gleichzeitig mit einer späteren Version dieselben Requests bedienen: Folgen Sie den [Upgrade-Schritten im Changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x). Übergibt ein Server oder eine Middleware Ihrer Anwendung Header-Namen, die nicht durchgehend kleingeschrieben sind, lesen Sie die [Hinweise zum Upgrade von 0.4.0 im Changelog](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040), bevor Sie von einer Version vor 0.4.1 aktualisieren. Und bevor Sie `key_scope` an einem Endpoint setzen, ändern, was es zurückgibt, oder es entfernen, lesen Sie [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (auf Englisch).

[Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (auf Englisch) enthält den Rest.

### Bekannte Einschränkungen des Locks

Ein `Idempotency-Key` sorgt nicht dafür, dass die Seiteneffekte eines Endpoints genau einmal eintreten. Der Lock ist eine Lease: Er lebt `lock_ttl` lang, sofern der Request, der ihn hält, ihn nicht rechtzeitig erneuert, und er kann verloren gehen, während der Endpoint läuft (wenn Redis neu startet, einen Failover ausführt oder ihn verdrängt, oder wenn der Prozess oder seine Verbindung hängt). Ein Retry kann den Endpoint dann erneut ausführen, auch während der erste Request noch läuft. Wenn etwas auf keinen Fall zweimal passieren darf (eine Karte belasten, eine Bestellung versenden), erzwingen Sie das zusätzlich in dem System, das es festhält, zum Beispiel mit einem Unique-Constraint auf der ID des Vorgangs in derselben Datenbanktransaktion. [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock) (auf Englisch) führt die Fälle auf.

---

## 📄 Lizenz

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
