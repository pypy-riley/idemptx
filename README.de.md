<!-- source: README.md sha256:5465f5690550df8d84a6c557c3691a1e6659c1ebbb741ebf20f1da2fb8f16d2b -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | **Deutsch**

> Dieses Dokument ist eine Übersetzung der englischen [README.md](README.md). Bei Abweichungen gilt die englische Fassung.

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

- `key_ttl` (Standard `3600`, also 1 Stunde): Sekunden, die eine fertige Response im Cache bleibt, um erneut ausgeliefert zu werden. Muss > 0 sein. Siehe [`key_ttl` wählen](#key_ttl-wählen).
- `wait_timeout` (Standard `0`): Hält ein anderer Request den Lock für denselben Schlüssel, wird bis zu so viele Sekunden gewartet (geprüft alle 0,1 s): Dessen gecachte Response wird ausgeliefert, sobald sie vorliegt, und gibt jener Request den Schlüssel frei, ohne eine zu cachen (er ist fehlgeschlagen, oder seine Response wird nicht gecacht), übernimmt dieser Request den Schlüssel und führt den Endpoint aus. `0` antwortet sofort mit `RequestInProgressException` (409), und ebenso ein Warten, das endet, während der andere Request den Lock noch hält.
- `validate_signature` (Standard `True`): Vergleicht einen Hash des Requests mit dem für den Schlüssel gespeicherten und löst `ConflictRequestException` (422) aus, wenn sie sich unterscheiden. Der Hash umfasst die Methode, den Pfad, die nach Namen sortierten Query-Parameter, die rohen Bytes des Bodys und die in `signature_headers` aufgeführten Header. Mit `False` wird kein Hash berechnet, und jeder Request, der einen Schlüssel wiederverwendet, erhält die gecachte Response, egal wer ihn sendet (mit `key_scope`: jeder Request mit demselben Scope).
- `signature_headers` (Standard `('authorization', 'cookie')`): Request-Header (ohne Unterscheidung von Groß- und Kleinschreibung), die in die Signatur eingehen. Mit dem Standardwert erhält ein Request, der einen Schlüssel mit anderen Zugangsdaten (dem Token oder Session-Cookie eines anderen Benutzers) wiederverwendet, eine 422 statt der ersten Response, es sei denn, `key_scope` gibt den beiden Requests verschiedene Scopes: Der zweite läuft dann als neuer Request. Benutzer, die dieselben Zugangsdaten senden, etwa einen API-Schlüssel, den sich ein Team teilt, haben dieselbe Signatur. Lesen Sie *Isolation zwischen Benutzern* unter Einschränkungen weiter unten, bevor Sie die Liste verkleinern, und ergänzen Sie jeden weiteren Header, mit dem sich Ihre Clients authentifizieren. Es muss eine Sequenz von Namen sein, kein einzelner String.
- `cache_status_codes` (Standard `range(100, 500)`, also alles außer 5xx): Statuscodes, deren Responses gecacht und erneut ausgeliefert werden. Eine Response mit einem anderen Status wird trotzdem zurückgegeben, aber nicht gecacht, sodass ein Retry mit demselben Schlüssel den Endpoint erneut ausführt. Zum Beispiel cacht `range(200, 300)` nur Erfolge und `range(100, 600)` alles.
- `lock_ttl` (Standard `30`): Lebensdauer des Locks, den ein Request auf seinen Schlüssel hält, während der Endpoint läuft, in Sekunden (> 0). Der Lock wird alle `lock_ttl / 3` Sekunden erneuert, solange der Request daran arbeitet, sodass der Endpoint länger als `lock_ttl` laufen darf; `lock_ttl` begrenzt nur, wie lange ein abgestürzter oder hängender Prozess den Schlüssel blockiert. Danach führt ein Retry mit demselben Schlüssel den Endpoint erneut aus.
- `on_cache_error` (Standard `'hold_lock'`): Was mit dem Lock geschieht, wenn der Endpoint eine zu cachende Response zurückgegeben hat, deren Speicherung aber nicht bestätigt wurde, weil das Backend eine Exception ausgelöst hat oder der Request inzwischen abgebrochen wurde (siehe *Storage-Ausfälle* weiter unten). `'hold_lock'` versucht, den Lock bis zum Ablauf von `lock_ttl` zu halten, sodass Retries in diesem Zeitraum `RequestInProgressException` (409) erhalten, statt den Endpoint erneut auszuführen. `'release_lock'` versucht, ihn sofort freizugeben (fail-open: Sofern die Response nicht doch gespeichert wurde, führt ein Retry den Endpoint erneut aus). Beide wirken nur auf einen Lock, den dieser Request noch hält.
- `required` (Standard `True`): Mit `False` führt ein Request ohne `Idempotency-Key`-Header den Endpoint ganz normal aus, ohne Lock und ohne Caching, statt `MissingKeyException` (400) auszulösen.
- `key_scope` (Standard `None`, nur per Name): Eine Funktion, die den Request erhält und seinen Scope zurückgibt: einen String, der nicht leer ist, nicht nur aus Leerraum besteht und sich als UTF-8 kodieren lässt, etwa die ID des authentifizierten Benutzers oder Mandanten. Requests mit verschiedenen Scopes teilen nie einen Lock oder eine gecachte Response. Sie wird für jeden Request mit einem `Idempotency-Key` einmal aufgerufen. Mit `None` sind die Schlüssel dieselben wie ohne diese Option. Siehe [Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)](#schlüssel-pro-benutzer-oder-mandant-trennen-key_scope).

### `key_ttl` wählen

Ein Retry erhält die gespeicherte Response nur, solange sie im Cache liegt, also `key_ttl` Sekunden lang, nachdem der erste Request sie gespeichert hat. Ein später mit demselben `Idempotency-Key` gesendeter Request führt den Endpoint erneut aus, als neuer Request. Wählen Sie ein `key_ttl`, das länger ist als die Zeit, innerhalb derer Ihre Clients einen Request erneut senden können:

- Der Standard, 1 Stunde, deckt die automatischen Retries eines Clients ab und einen Request, der nach einem kurzen Ausfall erneut gesendet wird, z. B. von einem Client, der seine Verbindung für einige Minuten verloren hat.
- Für Operationen, die nicht zweimal laufen dürfen, wie Zahlungen und Bestellungen, verwenden Sie 24 Stunden und reservieren dafür Redis-Speicher, wie unten gezeigt. Zum Vergleich: Die API v1 von Stripe entfernt Idempotenzschlüssel, sobald sie mindestens 24 Stunden alt sind ([Idempotent requests](https://docs.stripe.com/api/idempotent_requests)), und das Idempotenz-Utility von Powertools for AWS Lambda bewahrt seine Datensätze standardmäßig 1 Stunde lang auf ([Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)).

`key_ttl` wird pro Endpoint gesetzt, sodass nur die Endpoints, die ein längeres brauchen, dafür mit Speicher bezahlen:

```python
@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60)  # 24 hours
async def create_payment(request: Request):
    return {'status': 'paid'}
```

**Speicher.** Redis hält jede in den letzten `key_ttl` Sekunden gecachte Response, sodass sie ungefähr Folgendes belegen:

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

Zählen Sie nur die Requests, die eine Response speichern: Aus dem Cache ausgelieferte Responses und Responses, die nicht gecacht werden (siehe `cache_status_codes`), belegen keinen Speicher. Wenn der Traffic schwankt, zählen Sie die Responses, die im geschäftigsten Zeitraum der Länge `key_ttl` gecacht werden, statt eine Rate mit `key_ttl` zu multiplizieren. Eine gecachte Response belegt mehr Speicher als ihr Body: idemptx speichert den Body Base64-kodiert, was ihn auf das 4/3-Fache vergrößert, in einem JSON-Datensatz mit dem Statuscode, den Headern und der Request-Signatur, und Redis fügt jedem Schlüssel seinen eigenen Overhead hinzu. Gemessen mit Redis 7.4 und 8.12 belegte eine Response mit einem Body von bis zu 4 KB 4/3 des Bodys plus bis zu etwa 1 KB, z. B. 3,6 bis 3,8 KB für einen JSON-Body von 2 KB. Größere Responses belegten darüber hinaus mehr, weil der Speicher-Allocator von Redis jeden Wert auf eine seiner Größenklassen (Size Classes) aufrundet: 4/3 des Bodys plus 2,1 KB für einen Body von 6 KB und plus 10,8 KB für einen Body von 64 KB. Um zu sehen, was Ihre Responses belegen, führen Sie `MEMORY USAGE` für einige der Schlüssel aus, die idemptx speichert (`idempotency:cache:{...}` mit dem Standardpräfix).

Mit Bodys von 2 KB, gezählt als je 4 KB (1 KB = 1024 Byte, 1 MB = 1024 KB, 1 GB = 1024 MB):

| Gecachte Responses pro Sekunde | `key_ttl=300` (5 min) | `key_ttl=3600` (1 h, Standard) | `key_ttl=86400` (24 h) |
|---|---|---|---|
| 1 | 1,2 MB | 14 MB | 338 MB |
| 10 | 12 MB | 141 MB | 3,3 GB |
| 100 | 117 MB | 1,4 GB | 33 GB |

Locks fügen wenig hinzu: einen kleinen Schlüssel für jeden laufenden Request. Geben Sie Redis reichlich Spielraum über der Schätzung und verhindern Sie, dass es die Schlüssel von idemptx verdrängt: siehe *Speicherlimit und Verdrängung* unter [Redis-Kompatibilität](#-redis-kompatibilität).

> ⚠️ Verhaltensänderung in 0.3.0: 0.2.x hat Responses standardmäßig 300 Sekunden lang aufbewahrt, ebenso der erste Release Candidate, 0.3.0rc1. Mit dem neuen Standard hält Redis innerhalb einer Stunde nach dem Upgrade bis zu 12-mal so viele gecachte Responses. Stellen Sie sicher, dass Redis Platz dafür hat, oder übergeben Sie `key_ttl=300`, um den alten Standard beizubehalten.

### Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)

Ohne `key_scope` wird ein Request unter seiner Methode, seinem Pfad und seinem `Idempotency-Key` gespeichert, sodass die Requests zweier Benutzer, die denselben Schlüssel senden, einen Lock und eine gecachte Response teilen: Nur die Prüfung der Signatur verhindert, dass der zweite Benutzer die Response des ersten erhält (siehe *Isolation zwischen Benutzern* unter Einschränkungen). Mit `key_scope` wird jeder Request zusätzlich unter seinem Scope gespeichert, einem String, den eine Funktion von Ihnen für ihn zurückgibt, etwa die ID des authentifizierten Benutzers oder Mandanten. Requests mit verschiedenen Scopes teilen nie einen Lock oder eine gecachte Response, unabhängig von ihren Signaturen: Jeder Benutzer oder Mandant führt den Endpoint für jeden seiner Schlüssel einmal aus und erhält seine eigenen Responses.

Die Funktion erhält den `Request` und sonst nichts. idemptx ruft sie für jeden Request mit einem `Idempotency-Key` einmal auf, nachdem die Middleware und die Abhängigkeiten des Endpoints gelaufen sind und bevor es den Cache liest oder den Lock erwirbt. FastAPI löst die Parameter der Funktion nicht auf, sodass sie keine eigenen Abhängigkeiten deklarieren kann: Sie liest eine Identität, die Ihre Authentifizierung bereits geprüft hat, aus `request.state` oder `request.user`. FastAPI gibt den Rückgabewert einer Abhängigkeit nur an den Endpoint weiter, also muss eine Abhängigkeit die Identität auch in `request.state` ablegen. Um Ihre Authentifizierungs-Abhängigkeit unverändert zu lassen, umhüllen Sie sie mit einer, die das tut:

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

`get_current_user` könnte `request.state` auch selbst setzen, aber Tests, die sie mit `app.dependency_overrides[get_current_user]` ersetzen, würden diesen Schritt dann überspringen, und ihre Requests mit einem Schlüssel erhielten eine `500`. Eine Abhängigkeit, die sie umhüllt, wie `payment_user`, funktioniert mit diesen Overrides weiter. Fordert der Endpoint den Benutzer mit `Security(get_current_user, scopes=[...])` an (OAuth2-Scopes, die mit `key_scope` nichts zu tun haben), lassen Sie die umhüllende Abhängigkeit `Security` mit denselben Scopes verwenden, und fügen Sie keine weitere Abhängigkeit von `get_current_user` ohne sie hinzu: FastAPI würde dann jeden Request zweimal authentifizieren.

Die Funktion muss den `Request` als einzigen Parameter nehmen (sie darf zusätzlich `*args` und `**kwargs` nehmen), sonst löst `@idempotent` beim Anwenden einen `TypeError` aus. Jeder andere Parameter wird abgelehnt, welchen Standardwert oder welche Annotation er auch hat, es sei denn, ein `functools.partial` bindet ihn: FastAPI löst ihn nicht auf, sodass ein `Depends(...)`, ein `Header()` oder ein `Field()` von Pydantic darin für jeden Request gleich bliebe, und damit auch der Scope. Dasselbe gilt für eine Funktion hinter `functools.wraps`, für eine gebundene Methode (bound method) und ihren `__call__` und für den `__call__` eines Objekts: idemptx folgt dem Aufruf bis zu der Funktion, die ausgeführt wird, und liest ihre Parameter aus ihrem Code, ohne Annotationen zu lesen oder auszuwerten und ohne anderen Code von Ihnen auszuführen, etwa eine `property` oder ein `__repr__`. Was es nicht verfolgen kann, lehnt es ab: eine Funktion oder ein anderes aufrufbares Objekt, das in C geschrieben ist, etwa `len`, einen `lru_cache`-Wrapper oder `operator.call` und `Context.run`, die den `Request` an Code weitergeben würden, den idemptx nicht prüfen kann (ausgenommen `operator.attrgetter`, `itemgetter` und `methodcaller`, die nur den `Request` nehmen); einen `__call__`, den eine `property` berechnet; eine Unterklasse von `partial`, die `__call__` überschreibt; ein `partial`, das als `__call__` einer Klasse gesetzt ist (schreiben Sie stattdessen `staticmethod(partial(...))`); und einen Aufruf, der zu sich selbst zurückführt, mehr als 64 Schritte braucht (jedes Partial, jede Methode, jedes Objekt und jeder Wrapper auf dem Weg sowie die Funktion, in der er endet) oder mehr als 256 Argumente bindet. Um eine Funktion über eines davon aufzurufen, machen Sie den Aufruf in einer eigenen Funktion. Um der Funktion einen anderen Wert zu geben, etwa ein Präfix, machen Sie ihn nicht zu einem Parameter mit Standardwert: `def user_scope(request, prefix='user-v1')` wird abgelehnt. Definieren Sie die Funktion stattdessen in einer Closure, z. B. in einem `def make_scope(prefix)`, das sie zurückgibt, oder binden Sie den Wert mit `functools.partial` so, dass eine einzige Position übrig bleibt, die des `Request`: per Schlüsselwort, etwa `partial(scope, prefix='user-v1')` für `def scope(request, prefix)`; positionell, etwa `partial(scope, 'user-v1')` für `def scope(prefix, request)` (ein Parameter vor dem `Request` lässt sich nur positionell binden); oder, ab Python 3.14, positionell nach einem `functools.Placeholder`, der den Platz des `Request` freihält, etwa `partial(scope, Placeholder, 'user-v1')` für `def scope(request, prefix)`. Das `partial` muss jeden Parameter außer dem `Request` binden, und keinen davon an ein `Depends(...)`, ein `Header()` oder einen anderen Wert, den FastAPI auflösen würde.

Mit der `AuthenticationMiddleware` von Starlette kann die Funktion `request.user` lesen. Prüfen Sie, dass der Benutzer authentifiziert ist und eine ID hat: Ein anonymer Request hat einen `UnauthenticatedUser`, dessen `display_name` `''` ist, sodass `f'user-v1:{request.user.display_name}'` jedem anonymen Request denselben Scope gäbe, `'user-v1:'`.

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

Mit der standardmäßigen Signaturprüfung (`validate_signature=True`) und `install_exception_handlers(app)` läuft ein Request so ab:

| Request | Was passiert |
|---|---|
| Kein `Idempotency-Key` | `key_scope` wird nicht aufgerufen. Mit `required=True` eine `400`; mit `required=False` läuft der Endpoint, ohne Lock und ohne Caching. |
| `key_scope` löst eine `HTTPException` aus | Die Response dieser Exception, z. B. eine `401` mit ihrem `WWW-Authenticate`-Header, und nichts im Log von idemptx. Der Request liest den Cache nicht, erwirbt den Lock nicht und führt den Endpoint nicht aus. |
| `key_scope` löst etwas anderes aus oder gibt keinen gültigen Scope zurück | Eine `500` (ein `RuntimeError`, ob `install_exception_handlers` verwendet wird oder nicht) und ein Fehler im Log. Der Request liest den Cache nicht, erwirbt den Lock nicht und führt den Endpoint nicht aus. |
| Abbruch, während `key_scope` läuft | Der Abbruch geht durch, und nichts im Log von idemptx. Der Request liest den Cache nicht, erwirbt den Lock nicht und führt den Endpoint nicht aus. |
| Derselbe Scope und Schlüssel wie bei einer gespeicherten Response | Die gespeicherte Response wird ausgeliefert (`X-Idempotency-Status: hit`), oder eine `422`, wenn die Signatur des Requests von der des gespeicherten abweicht. Während der erste Request läuft: eine `409` oder ein Warten mit `wait_timeout`. |
| Anderer Scope, derselbe Schlüssel | Ein neuer Request (`new`): Er wartet nicht auf den Request des anderen Scopes, kollidiert nicht mit ihm und liefert ihn nicht aus. |

Ein gültiger Scope ist ein String, der weder leer ist noch nur aus Leerraum besteht und sich als UTF-8 kodieren lässt: Ein String mit einem einzelnen Surrogat (lone surrogate) etwa ist keiner. Ohne `install_exception_handlers` werden die `400`, die `409` und die `422` zu `500` (siehe [Fehler-Responses](#-fehler-responses)). Mit `validate_signature=False` erhält ein Request mit demselben Scope und Schlüssel wie eine gespeicherte Response diese Response, unabhängig von seiner Signatur.

Was Sie beachten sollten:

- **Beim Ausliefern aus dem Cache läuft der Endpoint nicht**, also auch keine Prüfung in seinem Rumpf. Authentifizieren und autorisieren Sie jeden Request in einer Abhängigkeit oder einer Middleware, die auch beim Ausliefern laufen. Sonst erhält ein Request, dessen Berechtigungen inzwischen eingeschränkt wurden, z. B. einer mit einem Token, das keine Zahlungen mehr ausführen darf, und `signature_headers=()`, weiterhin die für seinen Scope gespeicherte Response.
- **Verwenden Sie eine authentifizierte und stabile Identität.** Der Scope entscheidet, wessen Responses ein Request erhalten kann. Leiten Sie ihn aus dem ab, was Ihre Authentifizierung geprüft hat, nie aus einem Header oder Parameter, den der Client nach Belieben setzen kann (ein Mandanten-Header ist in Ordnung, sobald Ihre Anwendung geprüft hat, dass der Benutzer zu diesem Mandanten gehört). Verwenden Sie weder das Token noch eine E-Mail-Adresse noch einen Anzeigenamen, die sich ändern oder wiederverwendet werden können: Verwenden Sie stabile IDs, die nie an jemand anderen vergeben werden.
- **Lieber scheitern als teilen.** Hat ein Request keine Identität, lösen Sie eine Exception aus. Formatieren Sie weder `None` noch eine leere ID in den String (`f'user-v1:{None}'` ist ein gültiger Scope, für jeden solchen Request derselbe), und weichen Sie nicht auf einen geteilten Wert wie `'anonymous'` aus.
- **Derselbe Scope für jeden Versuch.** Ein Retry muss den Scope des ersten Versuchs erhalten, sonst führt er den Endpoint erneut aus: Leiten Sie ihn aus nichts ab, was sich zwischen Versuchen ändert, etwa dem Token, einer Session-ID oder der Uhrzeit.
- **Sagen Sie, was der Scope identifiziert, mit einer Version.** Beginnen Sie ihn mit der Art der Identität und einer Version, etwa `user-v1:<id>` oder `tenant-v1:<id>`, damit IDs verschiedener Arten oder eines ID-Schemas, das Sie ersetzen, nie denselben Scope ergeben. Kombiniert der Scope mehrere Werte, prüfen Sie jeden einzeln und kombinieren Sie sie dann eindeutig, z. B. `json.dumps(['user-v1', tenant_id, user_id])`.
- **`request.state`, keine `ContextVar`.** Eine einfache `def`-Abhängigkeit läuft in einem Worker-Thread, und eine `ContextVar`, die sie setzt, geht verloren, wenn sie zurückkehrt. Übergeben Sie die Identität in `request.state`.
- **Lassen Sie den Body in Ruhe.** Lesen Sie den Request in der Funktion nicht mit `request.stream()` oder `request.form()`: idemptx könnte den Body für die Request-Signatur nicht noch einmal lesen.
- **Ein `Request`-Parameter.** Wie jeder Endpoint von `@idempotent` braucht der Endpoint einen Parameter, der als `Request` annotiert ist; die Funktion erhält diesen Request.
- **Gemountete Anwendungen.** Eine mit `app.mount(...)` gemountete Unteranwendung führt die Abhängigkeiten der Anwendung, in die sie gemountet ist (`FastAPI(dependencies=[...])`), nicht aus: Deklarieren Sie die Abhängigkeit, die `request.state` setzt, an der Unteranwendung oder an ihren Routen, sonst erhält jeder ihrer Requests mit einem Schlüssel eine `500`. Middleware erfasst gemountete Anwendungen dagegen.
- **`async def`, sofern sie nicht blockiert.** Eine `async def`-Funktion läuft auf dem Event-Loop, ebenso ein `partial` oder eine gebundene Methode einer solchen Funktion und ein Objekt, dessen `__call__` eine solche Funktion ist: idemptx liest das aus dem Code der Funktion, bei der der Aufruf endet. Eine einfache `def`-Funktion läuft in einem Worker-Thread, höchstens 40 gleichzeitig pro Event-Loop, getrennt vom Threadpool, der einfache `def`-Endpoints und -Abhängigkeiten ausführt. Sie lässt sich nicht unterbrechen: Sie behält ihren Thread, bis sie zurückkehrt, auch wenn ihr Request inzwischen abgebrochen wurde, und ein Request, den ein anyio-Cancel-Scope abbricht, endet erst dann. Eine Funktion, die nur `request.state` oder `request.user` liest, schreiben Sie am besten als `async def`. Gibt die Funktion ein Awaitable zurück, wartet idemptx es einmal ab. Ein `Task` oder ein `Future`, den sie zurückgibt, bleibt Sache der Anwendung: idemptx bricht ihn nie ab, auch wenn der Request abgebrochen wird. Eine Coroutine, die sie zurückgibt und die beim Abbruch des Requests noch nicht begonnen hat, wird geschlossen. Sie läuft für jeden Request mit einem Schlüssel, Auslieferungen aus dem Cache eingeschlossen, halten Sie sie also schnell und frei von Seiteneffekten.
- **Datenschutz.** idemptx hasht den Scope nur in den Schlüssel: Es protokolliert und speichert ihn nicht. Wenn die Funktion scheitert (etwas anderes als eine `HTTPException` auslöst, die den Client unverändert erreicht und nicht protokolliert wird, oder keinen gültigen Scope zurückgibt), protokolliert idemptx einen Fehler mit dem Namen der Funktion, der HTTP-Methode, der Pfadvorlage der Route selbst, dem, was schiefging, und dem Typ der Exception oder des zurückgegebenen Werts, z. B. `key_scope user_scope failed for POST /payments: raised (LookupError)`, aber nicht den Scope, den tatsächlichen Pfad des Requests, die Meldung der Exception oder ihren Traceback. Die Pfadvorlage ist die der Route in ihrer eigenen Anwendung: Bei einer Anwendung, die mit `app.mount('/tenants/{tenant}', ...)` gemountet ist, wird der Teil des Pfads, auf den das Mounten passte, etwa der Name des Mandanten, nicht protokolliert.

**`signature_headers` mit `key_scope`.** Innerhalb eines Scopes gilt die Prüfung der Signatur weiterhin, also behalten Sie den Standardwert `('authorization', 'cookie')`, es sei denn, Sie haben einen Grund, ihn zu ändern. Mit dem Standardwert erhält ein Retry, der mit einem erneuerten Access-Token gesendet wird, eine `422`, wie ohne `key_scope`. Ist der Scope der authentifizierte Benutzer, können Sie `authorization` weglassen, `signature_headers=('cookie',)`, damit ein solcher Retry stattdessen die gespeicherte Response erhält, aber nur, wenn eine Response an jedes Token und jede Session dieses Benutzers gehen darf: Der Retry erhält sie genau so, wie sie gespeichert wurde, samt Body und `Set-Cookie`-Headern, sodass eine Session mit weniger Berechtigungen oder auf einem anderen Gerät erhielte, was die erste bekommen hat. Lassen Sie `cookie` nur unter derselben Bedingung weg, und behalten Sie jeden weiteren Header, von dem Ihre Responses abhängen.

**`key_scope` einschalten, ändern oder ausschalten.** Bei einem Upgrade von 0.3.x oder 0.4.0 auf 0.4.1, ohne `key_scope` zu setzen oder andere Optionen zu ändern, behalten Requests, deren Header-Namen alle kleingeschrieben sind, ihre Speicherschlüssel und Signaturen: Prozesse mit und ohne das Upgrade teilen für solche Requests Locks und gespeicherte Responses, sodass Sie sie einzeln aktualisieren können. Vor 0.4.1 fand idemptx den `Idempotency-Key` und die Header in `signature_headers` nur unter kleingeschriebenen Namen: Wenn ein Server oder eine Middleware Ihrer Anwendung Namen in anderer Groß- und Kleinschreibung übergibt, lesen Sie die [Hinweise zum Upgrade von 0.4.0 im Changelog](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040), bevor Sie aktualisieren. Ein Upgrade von 0.2.x ist anders: 0.3.0 und spätere Versionen lesen die Responses und Locks nicht, die 0.2.x gespeichert hat, folgen Sie daher vor dem Deployment den [Upgrade-Schritten im Changelog](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x). `key_scope` an einem Endpoint zu setzen, zu ändern, was es zurückgibt, oder es zu entfernen, ändert die Schlüssel der Requests dieses Endpoints: Ein Versuch, der vor der Änderung gesendet wurde, und sein Retry danach teilen keinen Lock und keine gespeicherte Response mehr, sodass der Retry den Endpoint erneut ausführt, selbst während der erste Versuch noch läuft. idemptx sucht einen Request nie unter beiden Schlüsseln (keine doppelten Lesezugriffe): Es kann nicht beide atomar prüfen, und eine ohne Scope gespeicherte Response hält nicht fest, wem sie gehörte. Auch das Abwarten von `lock_ttl` oder `key_ttl` macht die Änderung nicht sicher: Ein Request behält seinen Lock, solange er läuft, und ein Client kann später als `key_ttl` einen Retry senden. Deshalb:

- Ändern Sie alle Prozesse, die den Endpoint bedienen, gemeinsam, oder routen Sie Requests so, dass alle Versuche einer Operation Prozesse mit derselben Einstellung erreichen: Prozesse mit verschiedenen Einstellungen sehen die Locks der anderen nicht.
- Nehmen Sie die Änderung vor, während kein Request des Endpoints in Bearbeitung ist, oder senden Sie die Requests von Operationen, die vor der Änderung begonnen haben, weiter an Prozesse mit der alten Einstellung, solange Clients sie wiederholen können.
- Schützen Sie, was nicht zweimal geschehen darf, auch in dem System, das es festhält, wie unter [Bekannte Einschränkungen des Locks](#bekannte-einschränkungen-des-locks) beschrieben, damit ein Retry, der den Endpoint erneut ausführt, seinen Seiteneffekt nicht wiederholen kann: Halten Sie eine eindeutige ID der Operation in derselben Datenbanktransaktion fest, oder geben Sie einem Zahlungsanbieter, der Idempotenzschlüssel unterstützt, eine ID der Operation. Reichen Sie ihm den `Idempotency-Key` nur dann unverändert weiter, wenn der Anbieter Schlüssel nach derselben Identität trennt wie Ihr Scope, z. B. weil jeder Mandant ein eigenes Konto beim Anbieter hat: Über ein Konto, das sich mehrere Mandanten teilen, würden zwei Mandanten, die denselben Schlüssel senden, das Ergebnis einer einzigen Operation erhalten. Andernfalls reichen Sie eine ID weiter, die sich zwischen Mandanten und zwischen Operationen unterscheidet und bei jedem Versuch dieselbe ist, etwa `json.dumps([tenant_id, idempotency_key])` oder die ID einer Bestellung, die der Client mit jedem Versuch sendet.
- Operationen, die vor der Änderung begonnen haben, behalten ihre ID beim nachgelagerten System: Ändert sich mit der Einstellung, was Sie an den Anbieter weiterreichen, so reichen Sie für die Retries dieser Operationen weiterhin die frühere ID weiter, ob Sie `key_scope` einschalten oder wieder ausschalten.

### Lock und Nebenläufigkeit

- Ein Request nimmt einen Lock auf seinen Schlüssel (die Methode, den Pfad und den `Idempotency-Key`, mit `key_scope` auch seinen Scope), bevor er den Endpoint ausführt, und prüft danach den Cache noch einmal, sodass eine inzwischen gespeicherte Response stattdessen ausgeliefert wird.
- Der Lock gehört dem Request, der ihn genommen hat: Ein Request, dessen Lock abgelaufen ist, kann den Lock des Requests, der den Schlüssel übernommen hat, weder freigeben noch erneuern und überschreibt nie die Response, die jener Request speichert.
- Stellt sich heraus, dass der Lock schon vor dem Start des Endpoints abgelaufen war, läuft der Endpoint nicht: Der Request liefert eine gespeicherte Response aus oder beansprucht, solange sein `wait_timeout` nicht verstrichen ist, den Schlüssel erneut, und antwortet andernfalls mit `RequestInProgressException` (409). Das wird erneut geprüft, wenn ein einfacher `def`-Endpoint seinen Worker-Thread bekommt, da er auf einen gewartet haben kann.
- Wird der Request abgebrochen, nachdem der Endpoint zurückgekehrt ist, aber bevor seine Response gespeichert wurde, gilt `on_cache_error` wie bei einem Speicherfehler. Ein `async def`-Endpoint, der während der Ausführung abgebrochen wird, wird unterbrochen, und der Lock wird freigegeben, sodass ein Retry ihn erneut ausführt. Ein einfacher `def`-Endpoint lässt sich in seinem Worker-Thread nicht unterbrechen: Der Request hält den Lock, bis der Endpoint zurückkehrt, versucht innerhalb einer Frist, seine Response zu speichern (siehe *Storage-Ausfälle*), und lässt erst dann den Abbruch durch. Ein Retry liefert diese Response nur aus, wenn sie gespeichert wurde; lässt sich das Speichern nicht bestätigen, gilt `on_cache_error`.
- Außer vom Server, der einen Request einmal abbricht (z. B. beim Herunterfahren), kann ein Request von einem anyio-Cancel-Scope abgebrochen werden, der ihn umschließt: von einer Request-Timeout-Middleware, die auf einem solchen aufbaut, oder von Starlettes `BaseHTTPMiddleware`, wenn deren `dispatch` das Warten auf `call_next` aufgibt (z. B. wenn `asyncio.wait_for(call_next(request), timeout)` `TimeoutError` auslöst). anyio unterbricht nichts, was in einem Worker-Thread läuft, `run_in_threadpool` eingeschlossen, aber sobald diese Arbeit erledigt ist, wird ein `async def`-Endpoint an seinem nächsten `await` unterbrochen, das auf einen Abbruch prüft. Gespeichert wird, wie oben beschrieben, nur die Response eines Endpoints, der seinen Wert zurückgibt. Eine Timeout-Middleware, die auf das Ende der ganzen Anwendung wartet, wie eine, die auf einem Cancel-Scope aufbaut, sendet ihre Response erst, wenn der Request fertig ist: bei einem `def`-Endpoint, sobald er zurückgekehrt ist und der Request seine Response gespeichert oder das Speichern aufgegeben hat. Wann andere Middleware ihre Response sendet, hängt davon ab, wie sie gebaut ist.
- Ein Client, der die Verbindung trennt, bricht den Request unter uvicorn nicht ab: Der Endpoint läuft bis zum Ende, und seine Response wird gespeichert, sodass der Retry des Clients `409` erhält, solange der Endpoint läuft, und danach die erneut ausgelieferte Response.
- Der Lock ist eine Lease, keine Garantie dafür, dass die Seiteneffekte des Endpoints genau einmal eintreten: siehe [Bekannte Einschränkungen des Locks](#bekannte-einschränkungen-des-locks).

### Storage-Ausfälle

Folgendes passiert, wenn das Storage-Backend eine Exception auslöst (z. B. weil Redis nicht erreichbar ist). Ein Aufruf, der eine Exception ausgelöst hat, kann trotzdem gewirkt haben: Die Verbindung kann abbrechen, nachdem Redis den Befehl ausgeführt hat, aber bevor seine Antwort angekommen ist. Deshalb behandelt idemptx das Ergebnis eines solchen Aufrufs als unbekannt, nicht als fehlgeschlagen:

- Schlägt das Lesen des Caches oder das Nehmen des Locks fehl, wird die Exception weitergereicht (ein `500`), und der Endpoint läuft nicht. Schlägt das Nehmen des Locks fehl, versucht der Request außerdem, ihn mit seinem eigenen Token freizugeben, falls das Backend ihn vor dem Fehler genommen hat; einen Lock, den ein anderer Request hält, kann das nicht freigeben.
- Schlägt das Speichern der Response fehl, wird der Fehler mit seinem Traceback protokolliert, und der Client erhält die Response trotzdem, mit `X-Idempotency-Status: new`. Ob die Response gespeichert wurde, ist nicht bestätigt: Sie kann gespeichert worden sein, und dann liefern Retries sie aus. Wurde sie nicht gespeichert, versucht der Request mit `on_cache_error='hold_lock'` (dem Standard), seinen Lock bis zum Ablauf von `lock_ttl` zu halten, sodass Retries in diesem Zeitraum `RequestInProgressException` (409) erhalten; danach, oder sofort mit `'release_lock'`, das stattdessen versucht, den Lock freizugeben, führt ein Retry mit demselben Schlüssel den Endpoint erneut aus. Halten wie Freigeben wirken nur auf einen Lock, den dieser Request noch hält.
- Eine Response, die ohnehin nicht gecacht wird (ihr Status liegt nicht in `cache_status_codes`, oder sie ist eine Streaming- oder File-Response), wird nie ins Backend geschrieben, und der Lock wird normal freigegeben. Dasselbe gilt für einen Rückgabewert, der sich nicht serialisieren lässt (z. B. weil er die Validierung durch `response_model` nicht besteht): Sein Fehler wird wie ein Fehler des Endpoints selbst weitergereicht.
- Schlägt das Erneuern des Locks fehl, wird der Fehler protokolliert und das Erneuern wiederholt. Schlägt das Freigeben des Locks fehl, wird der Fehler protokolliert und die Response wie gewohnt zurückgegeben; ein Lock, der noch gehalten wird, läuft nach `lock_ttl` ab.
- Ein Request wartet an seinem Ende höchstens 5 Sekunden auf das Abschließen des Locks (Freigeben oder Halten). Wurde er abgebrochen, während sein Endpoint lief, wartet er zuvor höchstens 5 Sekunden auf das Serialisieren und Speichern der Response des Endpoints, also insgesamt höchstens 10 Sekunden, nachdem der Endpoint zurückgekehrt ist, ohne die Zeit, die der Endpoint selbst läuft. Danach wartet der Request nicht weiter, auch wenn das Backend dem Abbruch nicht nachgibt, und macht weiter, als wäre das Speichern oder Abschließen fehlgeschlagen; ein Lock, der noch gehalten wird, läuft nach `lock_ttl` ab. Diese Fristen gelten, solange der Event-Loop andere Arbeit ausführen kann. Code, der den Event-Loop blockiert, etwa eine Response-Klasse, deren `render` lange läuft, verzögert sie: Der Request kann nicht aufhören zu warten, bevor dieser Code zurückkehrt, sodass die Response auch nach Ablauf der Zeit noch gespeichert werden kann und das Abschließen des Locks sich um ebenso viel verzögert. Das Aufgeben des Wartens nimmt einen bereits gesendeten Schreibvorgang nicht zurück: Er kann später noch abgeschlossen werden, überschreibt aber nie eine Response, die ein anderer Request gespeichert hat. Ein Aufruf eines synchronen Backends wie `RedisBackend`, der bis dahin nicht begonnen hat, beginnt nicht mehr, und einer, der begonnen hat, behält seinen Worker-Thread, bis er zurückkehrt: Er zählt weiter zu den 40 Worker-Threads pro Event-Loop, sodass, solange so viele hängen, andere Backend-Aufrufe, auch das Erneuern von Locks, auf einen Thread warten.

### Logging

idemptx meldet, was Aufmerksamkeit braucht, etwa `Lost idempotency lock ...`, eine Response, die es nicht speichern konnte, oder ein gescheitertes `key_scope`, als Warnungen und Fehler des Loggers `idemptx` und der Logger darunter (`idemptx.decorator`, ...). Wenn Ihre Anwendung das Logging nicht konfiguriert, gibt Python sie über seinen Last-Resort-Handler aus: nur die Meldung, ohne Zeit, Level oder Logger-Namen. Die Standard-Logging-Konfiguration von uvicorn erfasst nur die eigenen Logger von uvicorn. Eine minimale Konfiguration, die beim Start Ihrer Anwendung ausgeführt wird:

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🤝 Gleichzeitige Requests ohne Idempotency-Key zusammenführen

### Was es tut und was nicht

`@coalesce()` sorgt dafür, dass sich gleichzeitige identische `GET`- und `HEAD`-Requests ohne `Idempotency-Key` eine Ausführung des Endpoints teilen: Während einer von ihnen ihn ausführt, warten die anderen mit demselben Schlüssel, und jeder erhält eine Kopie seiner Response, statt den Endpoint erneut auszuführen. Das hilft einem Endpoint, der langsam oder teuer auszuführen ist, etwa einem Bericht oder einem Aufruf eines anderen Dienstes, wenn viele Clients gleichzeitig dasselbe anfragen. Es wird pro Route eingeschaltet (Opt-in).

- **Das ist keine Idempotenz.** Nichts wird gecacht: Ein Request, der ankommt, nachdem die Response verteilt wurde, führt den Endpoint erneut aus. Es kann nicht verhindern, dass ein Schreibvorgang, etwa eine Zahlung, zweimal geschieht; verwenden Sie dafür `@idempotent`.
- **Es arbeitet nach bestem Bemühen (Best Effort).** Wenn eine Response nicht geteilt werden kann, der Endpoint eine Exception auslöst, das `wait_timeout` eines Requests abläuft oder bereits für `max_in_flight` Schlüssel Requests zusammengeführt werden (Coalescing), führt der Request den Endpoint selbst aus. `@coalesce` antwortet nie mit einem eigenen Fehler.
- **Requests werden innerhalb jedes Event-Loops zusammengeführt**, das heißt in der Regel innerhalb jedes Worker-Prozesses: Ein Request, der bei einem anderen Worker ankommt, führt den Endpoint dort aus. Mit einem Redis-`storage_backend`, dessen Server Lua-Skripte ausführt, werden sie auch über Worker und Pods hinweg zusammengeführt: siehe [Über Worker und Pods hinweg](#über-worker-und-pods-hinweg).

Um zu sehen, wie viel es einspart, setzen Sie den Logger `idemptx.coalescing` auf `DEBUG`: Er protokolliert eine Zeile für jede Gruppe von Requests mit demselben Schlüssel (ein Request, dem sich kein anderer angeschlossen hat, bildet eine eigene Gruppe), sobald die Gruppe geschlossen wird, mit der Methode, der Pfadvorlage der Route, der Zahl der Requests, die gewartet haben, der Zahl derer, die die geteilte Response erhalten haben, und der Zahl der Starts des Endpoints für die Gruppe (mehr als einer, wenn der Request, der ihn ausführte, abgebrochen wurde), aber nichts von den Requests selbst. Mit einem Redis-`storage_backend` steht dort auch, wie oft die Gruppe versucht hat, ihre Ausführung in Redis zu beanspruchen, ob der Claim Redis erreicht hat oder nicht: Das ist nicht die Zahl der gesendeten Befehle. Der Anteil der Requests, die die geteilte Response erhalten haben, an denen, die zusammengeführt werden konnten, ist das, was es eingespart hat; beobachten Sie außerdem die p95- und p99-Latenz.

### Beispiel

```python
from fastapi import FastAPI, Request
from idemptx import coalesce

app = FastAPI()


@app.get('/reports/{report_id}')
@coalesce(ignore_headers=('traceparent', 'tracestate', 'x-request-id'))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

Gleichzeitige Requests für denselben Bericht, mit denselben Zugangsdaten und denselben Headern bis auf diese drei Tracing-Header, führen `build_report` einmal aus. Wie bei `@idempotent` braucht der Endpoint einen Parameter mit der Annotation `Request`, und er kann `async def` oder ein einfaches `def` sein.

### Welche Requests gleich sind

Nur `GET`- und `HEAD`-Requests werden zusammengeführt, und von ihnen nicht die, die:

- einen `Idempotency-Key`-Header haben, auch einen leeren;
- einen `Range`-Header haben oder einen bedingten: `If-Match`, `If-None-Match`, `If-Modified-Since`, `If-Unmodified-Since` oder `If-Range`;
- einen Body unbekannter Größe (`Transfer-Encoding`) oder einen größeren als 64 KiB haben, oder deren Body eine Abhängigkeit als Stream gelesen hat;
- deren Abhängigkeiten die temporäre `Response` von FastAPI geändert, z. B. ein Cookie oder einen Statuscode gesetzt haben: Jeder Request hat seine eigene, die eine geteilte Response nicht übernehmen würde (pro Endpoint wird einmal eine Warnung protokolliert);
- den Endpoint außerhalb seiner Route aufrufen.

Diese führen den Endpoint so aus, wie sie es ohne den Dekorator täten. Für sie wird weder `key_func` noch `key_scope` aufgerufen, außer wenn es der Body ist, der einen Request ausschließt: Der Body wird gelesen, nachdem beide aufgerufen wurden. Zwei Requests, die zusammengeführt werden können, sind gleich, wenn sie denselben Schlüssel haben: die Methode (`GET` und `HEAD` getrennt), das Schema, der Root-Pfad, der Pfad und der rohe Pfad der URL, der rohe Query-String, jeder Request-Header mit seinen Werten in ihrer Reihenfolge, der Scope, den `key_scope` zurückgibt, und der Body, innerhalb derselben Anwendung und Route. Standardmäßig teilen Requests mit verschiedenen Zugangsdaten (`Authorization`, `Cookie`, ein API-Schlüssel, ...) also nie eine Response, und ebenso wenig Requests, deren andere Header sich unterscheiden, etwa `User-Agent` oder `Accept-Language`.

**`ignore_headers`** lässt Header aus dem Schlüssel weg, etwa Tracing-Header, die sich bei jedem Request unterscheiden und je zwei Requests voneinander trennen würden: `traceparent`, `tracestate`, `baggage`, `x-request-id`, `x-amzn-trace-id`, `cf-ray`, `x-cloud-trace-context`, `sentry-trace`. Lassen Sie nur Header weg, von denen Ihre Responses nicht abhängen. `authorization`, `proxy-authorization`, `cookie`, `host` und `x-api-key` können nicht weggelassen werden (`ValueError` beim Anwenden des Dekorators).

**`key_scope`** erwartet eine Funktion mit demselben Vertrag wie `@idempotent(key_scope=...)`, beschrieben unter [Schlüssel pro Benutzer oder Mandant trennen (`key_scope`)](#schlüssel-pro-benutzer-oder-mandant-trennen-key_scope): Requests mit verschiedenen Scopes teilen nie eine Response. Der Scope unterteilt Requests; er autorisiert sie nicht. Authentifizieren und autorisieren Sie in einer Abhängigkeit, und lassen Sie `key_scope` die Identität lesen, die diese Abhängigkeit geprüft hat. Die Funktion wird für jeden Request, der zusammengeführt werden kann, einmal aufgerufen, nach `key_func`; eine `HTTPException`, die sie auslöst, erreicht den Client unverändert, und alles andere, was sie auslöst oder zurückgibt und kein gültiger Scope ist, lässt den Request mit einer `500` scheitern, wie bei `@idempotent`. Mit einem Scope bleiben die Header im Schlüssel: Benutzer eines Mandanten, deren Zugangsdaten sich unterscheiden, teilen dennoch keine Response.

**`key_func`** erwartet eine Funktion, die den `Request` erhält, synchron oder asynchron wie `key_scope`, und deren Ergebnis im Schlüssel für den rohen Query-String steht, z. B. die sortierten Query-Parameter ohne Tracking-Parameter wie `utm_source`. Sie ersetzt die Query und nichts anderes: Die Methode, der Pfad, die Header, der Scope und der Body bleiben im Schlüssel. Gibt sie `None` zurück, führt der Request den Endpoint selbst aus. Sie muss einen String von höchstens 4.096 Bytes in UTF-8 zurückgeben, der nicht leer ist und nicht nur aus Leerraum besteht, oder `None`; ihre Fehler werden wie die von `key_scope` behandelt. Werden Zugangsdaten in der Query übertragen (`?api_key=...`), muss das Ergebnis sie beibehalten.

**`public=True`** erklärt, dass die Response nicht davon abhängt, wer fragt: Der Schlüssel enthält nur die Header `Host`, `Accept`, `Accept-Encoding` und `Accept-Language`, sodass Requests verschiedener Benutzer und mit verschiedenen Zugangsdaten sie teilen. Damit gehen zwei Schutzmaßnahmen einher: Eine `3xx`-Response, deren `Location` sich zwischen Benutzern unterscheiden kann, und eine Response mit `Cache-Control: private` (pro Endpoint wird einmal eine Warnung protokolliert) werden nie geteilt. Es lässt sich nicht mit `key_scope` kombinieren, und mit `ignore_headers` nur, wenn es leer ist (`TypeError`). Verwenden Sie es nur für Responses, die für alle gleich sind, etwa einen öffentlichen Katalog.

**Identität, die nicht in den Headern steht.** Ein Client-Zertifikat (mTLS), die Adresse des Clients, ein Identitäts-Header, den ein Proxy hinzufügt und den Sie mit `ignore_headers` weggelassen haben, oder ein Token in der Query, das `key_func` verwirft: Requests, die sich nur darin unterscheiden, haben denselben Schlüssel und teilen eine Response. Nehmen Sie eine solche Identität mit `key_scope` in den Scope auf. idemptx kann nicht jede Art erkennen, auf die eine Anwendung ihre Clients identifiziert. Anonyme Requests, die in jeder Hinsicht gleich sind, werden zusammengeführt, wie beabsichtigt.

### Welche Responses geteilt werden

Der Request, der den Endpoint ausführt, erhält seine eigene Response, wie ohne den Dekorator. Die anderen erhalten nur dann eine Kopie davon, wenn sie jede der folgenden Prüfungen besteht; andernfalls führt jeder von ihnen den Endpoint selbst aus, alle gleichzeitig. Eine Response wird nur geprüft, wenn Requests auf sie warten: Eine, auf die niemand gewartet hat, wird unverändert gesendet, ohne Warnung.

| Response | Geteilt |
|---|---|
| Statuscode in `share_status_codes` (Standard: `2xx` außer `206`, und `5xx`) | Ja, wenn sie die übrigen Prüfungen besteht |
| `1xx` oder `206`, unabhängig von `share_status_codes`; `3xx` mit `public=True` | Nie |
| `StreamingResponse`, `FileResponse` oder eine Response-Klasse, die `__call__` überschreibt | Nein, mit einer Warnung |
| Ein Body, der weder `bytes` noch `bytearray` noch `memoryview` ist | Nein, mit einer Warnung |
| Ein `background`-Task, der an der Response selbst gesetzt ist | Nein, mit einer Warnung |
| `Set-Cookie` | Nein, mit einer Warnung |
| `Cache-Control: private` mit `public=True` | Nein, mit einer Warnung |
| `Vary: *` oder ein `Vary`-Header, der mehr als 16 Header nennt | Nein |
| Mehr als 64 Header-Zeilen | Nein |
| Ein wiederholter oder ungültiger `Content-Length`, oder bei `GET` einer, der nicht der Länge des Bodys entspricht | Nein |
| Body und Header größer als `max_response_bytes` (Standard: 256 KiB) | Nein |
| Eine Exception, `HTTPException` eingeschlossen | Nie |

Pro Endpoint und Grund wird einmal eine Warnung protokolliert. `Vary` und `Content-Length` werden nur geprüft, wenn die Response sie hat; ein `Content-Length` mit mehr als 18 Ziffern gilt als ungültig. Eine Response-Klasse, die nur `render` überschreibt, wird geteilt. Jeder Request erhält eine eigene `Response` mit demselben Statuscode, denselben Headern und demselben Body, sodass Middleware jede Response wie gewohnt behandelt; eine `HEAD`-Response behält ihren `Content-Length`. Hintergrund-Tasks, die der Endpoint über ein injiziertes `BackgroundTasks` hinzufügt, laufen einmal, mit seiner Ausführung; diejenigen, die die eigenen Abhängigkeiten jedes Requests hinzufügen, laufen für diesen Request. Hat die Response einen `Vary`-Header, der Header nennt, die aus dem Schlüssel weggelassen sind (mit `ignore_headers` oder `public=True`), erhält ein Request, dessen Werte dieser Header sich von denen des Requests unterscheiden, der den Endpoint ausgeführt hat, sie nicht und führt den Endpoint selbst aus.

Eine Exception wird nie geteilt: Jeder Request, der gewartet hat, führt den Endpoint selbst aus und erhält seine eigene Exception, wenn dieser erneut scheitert. Damit nicht jeder wartende Request einen ausfallenden Upstream-Dienst aufruft, fangen Sie dessen Fehler im Endpoint ab, und geben Sie die Fehler-Response selbst zurück: Eine `503` wird standardmäßig geteilt.

```python
@app.get('/rates')
@coalesce()
async def rates(request: Request) -> Response:
    try:
        return JSONResponse(await fetch_rates())
    except UpstreamUnavailable:
        return JSONResponse({'detail': 'Rates are unavailable'}, status_code=503)
```

### Warten, Deadlines und Abbruch

- **`wait_timeout`** (Standard `None`, unbegrenzt) gibt an, wie lange jeder Request auf die Response eines anderen wartet, gezählt ab dem Zeitpunkt, zu dem er sich den Requests mit seinem Schlüssel anschließt. Jeder Request hat seine eigene Deadline. Ein Request, dessen Deadline verstreicht, führt den Endpoint selbst aus, und seine Response geht an niemanden sonst. Das Ablaufen der Zeit erzeugt selbst keinen Fehler, etwa eine `503`: Der Request erhält, was seine eigene Ausführung zurückgibt. Die Deadline begrenzt nur das Warten: Sie hält einen laufenden Endpoint nie an. Sie wird erneut geprüft, wenn die Response verteilt wird, sodass ein Request, dessen Deadline kurz zuvor verstrichen ist, den Endpoint selbst ausführt, statt sie zu erhalten.
- **Der Request, der den Endpoint ausführt, kann abgebrochen werden**, vom Server oder von einem anyio-Cancel-Scope (einer Timeout-Middleware oder `BaseHTTPMiddleware`, die das Warten auf `call_next` aufgibt). Ein `async def`-Endpoint wird dann wie ohne den Dekorator unterbrochen, und der nächste wartende Request führt ihn aus, mit seinen eigenen Abhängigkeiten. Das geschieht höchstens dreimal, nachdem der Endpoint gestartet ist, sodass der Endpoint für eine Gruppe von Requests höchstens viermal läuft; danach führt jeder noch wartende Request ihn selbst aus, und mit einem Redis-`storage_backend` wird die Ausführung freigegeben, sodass die Prozesse, deren Requests auf sie gewartet haben, sie erneut beanspruchen. Ein Request, der abgebrochen wird, bevor der Endpoint gestartet ist, gibt seinen Platz weiter, ohne dass das mitzählt.
- **Ein einfacher `def`-Endpoint** lässt sich in seinem Worker-Thread nicht unterbrechen: Ein Request, der abgebrochen wird, nachdem der Thread gestartet ist, wartet, bis der Endpoint zurückkehrt, verteilt seine Response an die Requests, die auf sie warten (innerhalb von 5 Sekunden; danach führen diese den Endpoint selbst aus), und endet erst dann. Mit einem Redis-`storage_backend` geht die Response nur an die Requests seines Workers: siehe *Wenn Redis ausfällt oder langsam ist*. Ein Request, dessen Deadline verstreicht, während er auf einen Worker-Thread wartet, bevor der Endpoint gestartet ist, startet ihn nicht: Er gibt die Ausführung weiter und führt den Endpoint selbst aus.
- **`max_in_flight`** (Standard `1024`, pro Endpoint und Event-Loop) gibt an, für wie viele verschiedene Schlüssel gleichzeitig Requests zusammengeführt werden dürfen, eine Gruppe von Requests eingeschlossen, die ihre Response noch verteilt. Ein Request mit einem weiteren Schlüssel führt den Endpoint dann für sich allein aus; Requests mit einem Schlüssel, für den bereits Requests zusammengeführt werden, warten immer. Es begrenzt nicht, wie viele Requests auf einen Schlüssel warten.

### Mit `@idempotent`

Um Retries mit einem `Idempotency-Key` aus dem Cache auszuliefern und gleichzeitige Requests ohne ihn zusammenzuführen, stapeln Sie die beiden in dieser Reihenfolge, und nur in dieser: die Route, dann `@idempotent(..., required=False)`, dann `@coalesce(...)`, dann ein `async def`-Endpoint.

```python
async def tenant_scope(request: Request) -> str:
    return f'tenant-v1:{request.state.tenant_id}'


@app.get('/orders')
@idempotent(storage_backend=redis_backend, required=False, key_scope=tenant_scope)
@coalesce(key_scope=tenant_scope)
async def orders(request: Request) -> list[Order]:
    return await list_orders(request.state.tenant_id)
```

- Ein Request mit einem `Idempotency-Key` durchläuft nur `@idempotent`, genau wie ohne `@coalesce`: den Lock, den Cache, `key_scope` und die Responses `409` und `422`. Ein Request ohne ihn durchläuft nur `@coalesce`, ohne jede Lock- oder Cache-Operation. Für jeden Request wird höchstens eine der beiden `key_scope`-Funktionen aufgerufen.
- Mit `required=True` erhält jeder Request ohne Schlüssel eine `400`, sodass `@coalesce` keinen davon zusammenführt: Beim Anwenden der Dekoratoren wird eine Warnung protokolliert.
- Ein leerer `Idempotency-Key`-Header zählt für `@idempotent` als kein Schlüssel und für `@coalesce` als Schlüssel: Mit `required=True` erhält der Request eine `400`; mit `required=False` wird er weder gecacht noch zusammengeführt.
- `@coalesce` über `@idempotent`, ein anderer Dekorator zwischen ihnen oder ein einfacher `def`-Endpoint unter beiden lösen beim Anwenden einen `TypeError` aus. Ein Dekorator zwischen ihnen wird erkannt, wenn sein Wrapper die Funktion, die er umhüllt, als `__wrapped__` angibt, wie es `functools.wraps` tut; einer, der das nicht tut, lässt sich nicht erkennen und wird ebenfalls nicht unterstützt. Bei einer Methode wenden Sie beide Dekoratoren in der Klasse an oder beide auf die gebundene Methode (`obj.method`): `@idempotent`, angewendet auf eine von `@coalesce` gebundene Methode, löst ebenfalls einen `TypeError` aus, da es den Endpoint ohne das Objekt aufrufen würde, an das die Methode gebunden ist.

### Aktualität und Reichweite

| Fall | Was ein Request erhält |
|---|---|
| Innerhalb eines Event-Loops | Nie eine Response, die verteilt wurde, bevor der Request ankam |
| Über Prozesse hinweg, solange Redis funktioniert | Dasselbe, außer die Daten von Redis springen in der Zeit zurück (siehe unten) |
| Über Prozesse hinweg, wenn Redis ausfällt | Dasselbe innerhalb jedes Workers; über Worker hinweg wie ohne Redis |
| Auf einem Redis, das keine Lua-Skripte ausführt | Dasselbe innerhalb jedes Workers; über Worker hinweg wie ohne Redis |
| Ein Schreibvorgang, während ein identischer Lesevorgang läuft | Die Response dieses Lesevorgangs, der vor dem Schreibvorgang gelesen haben kann |

Eine Gruppe von Requests wird geschlossen, wenn die Response ihrer Ausführung verteilt wird: Ein Request, der ab dann ankommt, startet eine neue Ausführung. Eine Response ist also höchstens eine Ausführung des Endpoints alt. Ein Request, der ankommt, während ein identischer läuft, erhält dessen Response, auch wenn dazwischen ein Schreibvorgang stattgefunden hat: Das ist es, was Zusammenführen bedeutet. Um zu lesen, was ein Client gerade geschrieben hat, senden Sie einen Request, der nicht zusammengeführt wird, z. B. indem Sie `key_func` für ihn `None` zurückgeben lassen.

Ohne Redis-`storage_backend`, oder mit einem, dessen Server keine Lua-Skripte ausführt, werden Requests pro Event-Loop zusammengeführt. Mit mehreren Workern führt jeder Worker den Endpoint für jede Gruppe gleichzeitiger Requests, die ihn erreicht, einmal aus.

Mit einem, der sie ausführt, wird eine Gruppe von Requests in mehreren Prozessen in Redis in einem Skript geschlossen, bevor einer von ihnen die Response erhält: Ein Request, der ab dann ankommt, startet in jedem Prozess eine neue Ausführung. Die Ausführung veröffentlicht ihre Response in Redis erst, nachdem sie geschlossen ist und die Response verteilt hat, für 2 Sekunden, und nur, wenn sich ihr Requests anderer Prozesse angeschlossen haben, bevor sie geschlossen wurde: Nur diese erhalten sie. Schlägt das Schließen der Ausführung fehl oder dauert es insgesamt länger als 100 ms (jeder seiner Roundtrips eingeschlossen, zwei mehr, wenn Redis das Skript verloren hat), wird die Response trotzdem verteilt und nichts veröffentlicht: Die Requests anderer Prozesse, die auf die Ausführung gewartet haben, und ein Request, der sich ihr in Redis anschließt, bevor Redis weiß, dass sie geschlossen ist, gehen zu einer neuen Ausführung über. Das gilt, solange Redis seine Daten behält: Springt sein Zustand in der Zeit zurück, weil seine Uhr zurückgestellt wurde, während es den Zähler der Ausführungen einer Gruppe verlor, weil es aus einem älteren Snapshot wiederhergestellt wurde oder weil ein Failover bestätigte Schreibvorgänge verlor, kann eine bereits verteilte Ausführung in Redis erneut beginnen, und ein Request, der sich ihr anschließt, erhält diese Response. Verhindern Sie, dass die Uhr des Redis-Servers zurückspringt (lassen Sie NTP sie allmählich anpassen, per *Slew*), und stellen Sie das Redis, das das Zusammenführen nutzt, nicht aus einem alten Snapshot wieder her. Solange Redis ausfällt, führt jeder Worker nur seine eigenen Requests zusammen, und zwei Worker können den Endpoint für dieselbe Gruppe von Requests jeweils ausführen.

### Einschränkungen des Zusammenführens

- **Wartende Requests behalten ihre Abhängigkeiten.** FastAPI löst die Abhängigkeiten eines Endpoints auf, bevor der Dekorator läuft, sodass jeder wartende Request hält, was seine `yield`-Abhängigkeiten geöffnet haben, etwa eine Datenbankverbindung, bis er endet, und es auch dann noch hält, wenn er den Endpoint selbst ausführt, nachdem seine Deadline verstrichen ist. Viele wartende Requests können einen Connection-Pool aufbrauchen. Nimmt der Endpoint neben der Verbindung, die seine eigene Abhängigkeit hält, eine weitere aus diesem Pool, kann er auf eine warten, die die wartenden Requests halten, während sie auf ihn warten: Nichts geht voran, bis der Timeout des Pools oder ein `wait_timeout` abläuft. Begrenzen Sie, wie viele Requests den Worker gleichzeitig erreichen, setzen Sie `wait_timeout`, oder nehmen Sie die Verbindung im Endpoint statt in einer Abhängigkeit.
- **Abhängigkeiten, die die Response ändern.** Ein Request, dessen Abhängigkeiten auf der temporären `Response` von FastAPI einen Statuscode, einen Header oder ein Cookie setzen, wird nicht zusammengeführt.
- **Streaming- und File-Responses** werden nie geteilt.
- **`Range`- und bedingte Requests** werden nie zusammengeführt.
- **Request-Bodys.** Die 64 KiB entscheiden nur darüber, ob ein Request zusammengeführt werden kann; sie begrenzen den Speicherverbrauch nicht. Den Body eines Requests ohne `Content-Length` (etwa über HTTP/2) liest `request.body()` vollständig in den Speicher, bevor seine Größe bekannt ist. Begrenzen Sie die Größe von Request-Bodys dort, wo Requests hereinkommen, an einem Proxy, dem Sie vertrauen.
- **Mehrere Worker.** Ohne Redis-`storage_backend` führt jeder Worker nur seine eigenen Requests zusammen: Mit N Workern kann der Endpoint für eine Welle identischer Requests N-mal laufen.

### Über Worker und Pods hinweg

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

Mit einem `RedisBackend` oder `AsyncRedisBackend` als `storage_backend` werden Requests auch über die Worker und Pods hinweg zusammengeführt, die dieselbe Redis-Datenbank, dasselbe `prefix` des Backends, denselben `namespace` und dieselbe Route verwenden. Der Request, der den Endpoint ausführt, schließt die Ausführung in Redis, damit sich ihr kein weiterer Request anschließt, verteilt seine Response und veröffentlicht sie dann in Redis, und jeder Prozess, dessen Requests sich der Ausführung angeschlossen haben, bevor sie geschlossen wurde, verteilt sie an diese, nachdem er sie wie eine eigene Response mit seinen eigenen Einstellungen geprüft hat. Eine Response, die nicht geteilt werden kann, oder eine Exception erreicht die anderen Prozesse als Zeichen, den Endpoint selbst auszuführen. `namespace` ist mit `storage_backend` erforderlich und nur mit ihm erlaubt. Ein `InMemoryBackend` führt nur innerhalb jedes Event-Loops zusammen, wie ohne `storage_backend`.

**Lua-Skripte.** Jeder Schritt in Redis ist ein Lua-Skript, das Redis ohne einen anderen Befehl dazwischen ausführt: Das Zusammenführen über Prozesse hinweg hat keinen anderen Weg zu Redis. Ein Server, der antwortet, dass er `EVALSHA` oder `SCRIPT` nicht kennt (einer, auf dem sie umbenannt oder abgeschaltet sind), führt keine aus: Für das Backend-Objekt wird einmal eine Warnung protokolliert, und es führt seine Requests von da an nur innerhalb jedes Workers zusammen, wie ohne Redis, solange es verwendet wird; ein neues Backend-Objekt, etwa das eines Prozesses, der startet, versucht es erneut. Eine Berechtigung, die die ACL verweigert (`NOPERM`), oder jeder andere Fehler ist ein Ausfall wie jeder andere (siehe unten) und wird nie für einen Server ohne Skripte gehalten. Der Lock von `@idempotent` stellt selbst fest, ob dasselbe Backend Skripte ausführt, und keine der beiden Feststellungen ändert die andere.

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

idemptx kodiert ein Response-Modell nur aus dem, wovon es weiß, dass es in jedem Prozess gleich ist: eine Klasse anhand ihres Moduls und qualifizierten Namens, sofern dieses Modul unter diesem Namen genau diese Klasse hält (siehe unten); `None`, `Any`, `Union` und `Literal`; generische Aliase (Generic Alias) wie `list[Item]` oder `Item | None` sowie generische Modelle von Pydantic 2 anhand ihrer Teile; und `Annotated`, dessen Metadaten (Metadata) es kodieren kann: `None`, Booleans, Ganzzahlen und Strings sowie Listen, Tupel, Mengen und Dicts davon; die Constraints `Gt`, `Ge`, `Lt`, `Le`, `Interval`, `MultipleOf`, `MinLen`, `MaxLen` und `Len` von `annotated_types` mit solchen Werten; und pydantics `Field`, dessen Argumente solche Werte sind und dessen Constraints zu `gt`, `ge`, `lt`, `le`, `multiple_of`, `min_length` und `max_length` gehören (mit Pydantic 2 werden andere Constraints wie `pattern` oder `strict` nicht kodiert, ebenso wenig eine Gleitkommazahl, eine Funktion oder ein `AliasPath`). Eine Route, deren Response-Modell oder Einstellungen es so nicht kodieren kann, wird nur innerhalb jedes Event-Loops zusammengeführt, und eine Warnung wird einmal protokolliert: etwa eine, deren Response-Modell eine in einer Funktion definierte Klasse, ein Typalias (`TypeAliasType` oder `type Items = ...`), eine Typvariable, ein Verweis per Name (Forward Reference) oder ein generisches Modell von Pydantic 1 ist, oder die andere Metadaten in `Annotated` trägt, etwa einen Serializer oder einen Validator.

Eine Klasse wird danach gefunden, was ihr Modul hält, nicht danach, wie sie erzeugt wurde. Eine auf der obersten Ebene eines Moduls definierte Klasse wird gefunden, ebenso eine, die pydantics `create_model` erzeugt hat, wenn das Modul sie unter dem Namen hält, mit dem sie erzeugt wurde: `Page = create_model('Page', ...)`, oder `Page = make()`, wenn die Funktion `make` `create_model('Page', ...)` zurückgibt (mit Pydantic 1 übergeben Sie `__module__=__name__`, sonst nennen ihre Klassen `pydantic.main` als ihr Modul). Eine unter einem anderen Namen gehaltene Klasse, etwa `Rows = create_model('Page', ...)` oder `Rows = make()`, wird nicht gefunden, ebenso wenig eine Klasse, die eine `class`-Anweisung im Rumpf einer Funktion definiert (ihr qualifizierter Name enthält `<locals>`), auch wenn die Funktion sie zurückgegeben hat und das Modul sie unter ihrem Namen hält: Ihre Route wird nur innerhalb jedes Event-Loops zusammengeführt. idemptx prüft das bei jedem Request und vor jedem Claim in Redis erneut: Sobald das Modul unter diesem Namen eine andere Klasse hält oder keine, werden die Requests der Route nur innerhalb jedes Event-Loops zusammengeführt und schließen sich nie einer Gruppe von Requests an, die auf eine Ausführung eines anderen Prozesses wartet. Was es nicht prüfen kann, ist, dass ein Name in jedem Prozess für dieselbe Klasse steht: Jeder Prozess, der an einer Ausführung teilnimmt, muss vom Claim bis zur letzten verteilten Response unter diesem Namen dieselbe Klasse halten. Um die Klasse hinter einem Namen zu wechseln, während andere Prozesse noch die alte ausführen, etwa bei einem Rolling Deployment, ändern Sie `namespace` mit (siehe oben).

|  | `@idempotent` | `@coalesce` mit Redis |
|---|---|---|
| Zweck | Eine Ausführung pro Schlüssel, für Retries ausgeliefert | Eine Ausführung, geteilt von gleichzeitigen identischen Requests |
| Redis fällt aus | Der Request erhält eine `500` | Zusammenführen innerhalb jedes Workers, kein Fehler |
| Redis ist langsam | Der Request wartet darauf | Bis zu 100 ms pro Operation, dann wie ein Ausfall |
| Redis hält | Die Response (`key_ttl`) und einen Lock | Einen Claim (3 s, erneuert), einen Zähler, die Response (2 s) |
| Zusage | Keine zweite Ausführung für einen Schlüssel, solange Redis funktioniert | Nach bestem Bemühen (siehe *Aktualität und Reichweite*) |

**Wenn Redis ausfällt oder langsam ist.** Das Zusammenführen ist fail-open: Ein Redis-Fehler oder eine Operation, die länger als 100 ms dauert, lässt nie einen Request fehlschlagen, und der Request wird stattdessen innerhalb seines Workers zusammengeführt. Jede Operation hat ihre eigenen 100 ms, für alle ihre Roundtrips: ein Claim, eine Abfrage (Poll), der Schritt, der eine Ausführung schließt, bevor ihre Response verteilt wird, und, im Hintergrund, sobald sie verteilt ist, das Veröffentlichen dieser Response oder das Freigeben der Ausführung. Drei Dinge sind hier zu trennen. Die 100 ms sind, wie lange der Request auf die Operation wartet, die er danach aufgibt. Sobald er sie aufgegeben hat, oder sobald die Arbeit, zu der die Operation gehört, beendet ist, sendet idemptx keinen neuen Befehl mehr für sie, etwa das `SCRIPT LOAD` und das zweite `EVALSHA`, die auf eine `NOSCRIPT`-Antwort folgen. Sobald idemptx sieht, dass ein Request abgebrochen wurde, beginnt es von da an keinen Redis-Befehl mehr für ihn, außer der Freigabe einer Ausführung, die er beansprucht hat, oder dem Veröffentlichen der Response einer Ausführung, deren abschließenden Schritt er schon gesendet hatte, und es erneuert den Claim einer Ausführung nicht mehr, die kein anderer Request seiner Gruppe übernehmen kann: Es wartet innerhalb dieser 100 ms weiter auf die Antwort auf einen Befehl, den es für ihn gesendet hat, und wendet sie an, sodass eine Ausführung, die sein Claim begonnen hat, an einen anderen Request seiner Gruppe übergeht oder freigegeben wird. Einen Abbruch, der eintrifft, während idemptx selbst wartet, auf Redis, auf den Worker-Thread eines einfachen `def`-Endpoints oder darauf, eine Ausführung zu schließen oder zu übergeben, sieht es, bevor der Request weitergeht: Von da an beginnt kein Claim, keine Abfrage und kein abschließender Schritt mehr, auch nicht das `SCRIPT LOAD` und das zweite `EVALSHA`, die auf eine `NOSCRIPT`-Antwort folgen, ob der Abbruch den Request schon erreicht hat oder nicht. Der Claim einer Ausführung wird getrennt erneuert, in einem eigenen Task, der anhält, sobald idemptx den Abbruch sieht, nicht in dem Moment, in dem der Request abgebrochen wird: Eine Erneuerung, oder das `SCRIPT LOAD`, das sie braucht, die dieser Task dazwischen beginnt, kann Redis noch erreichen und den Claim erneuern, den der Request danach freigibt oder schließt, wie er es sonst getan hätte; die Prozesse, deren Requests auf die Ausführung warten, beanspruchen sie erneut oder erhalten ihre Response. Ein `async def`-Endpoint läuft im eigenen Task des Requests: Ein Abbruch gelangt in den Code des Endpoints, und idemptx sieht ihn erst, wenn er aus dem Endpoint herauskommt; bis dahin läuft der Endpoint noch, etwa ein Aufräumen in einem `finally`-Block, und sein Claim wird wie gewohnt erneuert. Zwei Fälle bleiben, wie sie sind: ein Endpoint, der seinen eigenen Task abbricht und danach normal zurückkehrt, dessen Ausführung dann noch geschlossen und veröffentlicht werden kann, und ein Endpoint, der den Abbruch abfängt und eine andere Exception auslöst, etwa eine `HTTPException`, die alles ist, was idemptx sieht, und die es wie jede Exception des Endpoints behandelt (ein Abbruch eines anyio-Cancel-Scopes, der noch aussteht, wird vor dem Schließen der Ausführung entgegengenommen). Ein einfacher `def`-Endpoint, den ein abgebrochener Request ausführte, läuft bis zu seinem Ende weiter, und seine Response geht weiterhin an die Requests seiner Gruppe in seinem Worker, aber nicht an andere Prozesse: Seine Ausführung wird weder geschlossen noch veröffentlicht, sein Claim wird nicht mehr erneuert, und sie wird freigegeben, sobald der Endpoint zurückgekehrt ist, falls sie bis dahin nicht abgelaufen ist. Die Prozesse, deren Requests auf sie gewartet haben, beanspruchen sie erneut, sobald sie abgelaufen ist oder freigegeben wurde, je nachdem, was zuerst eintritt: Ein anderer Worker kann den Endpoint dann ausführen, während der abgebrochene Request ihn noch ausführt. Ein Befehl, der schon an redis-py übergeben ist, gehört dem Client: Er geht über eine Verbindung aus dem Pool des Clients hinaus, kann erneut gesendet werden, wie es die `retry`-Einstellungen des Clients vorsehen, und kann Redis erreichen, nachdem der Request ihn aufgegeben hat, womit die Skripte rechnen (ein Claim, der spät ankommt, startet eine neue Ausführung, nie eine, die geschlossen ist, und ein Schreibvorgang eines Besitzers, dessen Ausführung beendet ist, ändert nichts). Ein Claim oder eine Abfrage, die fehlschlägt oder zu lange dauert, öffnet einen Circuit Breaker, der 5 Sekunden lang neue Claims und Abfragen von Redis fernhält (beim Öffnen wird eine Warnung protokolliert, beim erneuten Schließen eine Info-Meldung) und danach eine durchlässt, um Redis zu prüfen. Was eine Ausführung sendet, um ihren Claim zu erneuern, zu schließen, zu veröffentlichen oder freizugeben, öffnet ihn nie und erreicht Redis auch, solange er offen ist, damit die Prozesse, die auf die Ausführung warten, aufhören zu warten. Ein Prozess, der stirbt, während er den Endpoint ausführt, erneuert seinen Claim nicht mehr, den er jede Sekunde erneuert: 3 Sekunden nach der letzten Erneuerung, die Redis erreicht, was eine sein kann, die beim Tod des Prozesses noch unterwegs war, läuft der Claim ab, und ein Prozess, dessen Requests gewartet haben, beansprucht die Ausführung und führt den Endpoint aus. Eine Gruppe von Requests versucht höchstens 3-mal, eine Ausführung in Redis zu beanspruchen; danach führt sie den Endpoint innerhalb ihres Workers aus.

**Der Client.** Geben Sie dem Client eines synchronen `RedisBackend` ein `socket_timeout`: Ein Aufruf an ein Redis, das nicht mehr antwortet, belegt einen von 40 Worker-Threads pro Event-Loop, bis er in einen Timeout läuft, und eine Warnung wird protokolliert, wenn der Dekorator auf einen Client ohne `socket_timeout` angewendet wird. Das Backend darf das von `@idempotent` sein, dessen Connection-Pool das Zusammenführen dann mitbenutzt; die Schlüssel der beiden bleiben getrennt (`coalesce:` nach dem `prefix`). Mit einem `BlockingConnectionPool` warten die Abfragen des Zusammenführens und die Lock-Erneuerungen von `@idempotent` dann auf dieselben Verbindungen: Geben Sie dem Zusammenführen ein Backend auf einem eigenen Client.

**Wann es sich lohnt.** Ein Request, dem sich niemand anschließt, kostet zwei Roundtrips zu Redis (einen Claim und den Schritt, der die Ausführung schließt und auf den er wartet, bevor er seine Response erhält) und einen weiteren pro Sekunde, solange sein Endpoint läuft; eine Ausführung, der sich andere Prozesse angeschlossen haben, kostet einen weiteren, das Veröffentlichen ihrer Response, auf das die Requests ihres eigenen Prozesses nicht warten, die der anderen Prozesse aber schon: Sie erhalten sie bei ihrer ersten Abfrage danach; zwei mehr für jedes Skript, das Redis neu laden muss, nach einem Neustart oder einem `SCRIPT FLUSH`. Ein Request, der auf eine Ausführung in einem anderen Prozess wartet, fragt eine halbe Sekunde lang alle 10 ms ab, dann bis 5 Sekunden alle 50 ms, danach alle 100 ms. Ein Endpoint, der 50 bis 100 ms oder länger braucht, ist der Punkt, an dem man zu messen beginnt, keine Schwelle: Vergleichen Sie die Latenz mit und ohne Zusammenführen sowie den Anteil der Requests, die die geteilte Response erhielten, im `DEBUG`-Log.

**Ein langsamer Pod bremst die anderen.** Requests, die sich einer Ausführung in einem anderen Pod anschließen, warten auf diesen Pod. Geben Sie dem Endpoint eigene Deadlines für das, was er aufruft, denn einer, der nie zurückkehrt, hält seinen Claim am Leben und die anderen Prozesse wartend, und setzen Sie `wait_timeout`.

**Redis.** Das Zusammenführen braucht Redis 7 oder 8, und zwar eines, das Lua-Skripte ausführt: Das Claim-Skript liest `TIME`, bevor es schreibt, was Redis seit Redis 7 als die Effekte des Skripts repliziert. *Redis-Kompatibilität* listet die Berechtigungen auf, die es braucht. Für jede Gruppe von Requests hält Redis einige kurzlebige Schlüssel: den Claim der Ausführung (bis zu 3 Sekunden, erneuert, solange sie läuft), einen Zähler der Ausführungen (5 Sekunden nach seinem letzten Schreiben) und, sobald eine Ausführung, der sich andere Prozesse angeschlossen haben, geschlossen ist, eine Markierung, die ihre Response ersetzt (bis zu 3 Sekunden), dann die Response, etwa ein Drittel größer als ihr Body und ihre Header, für 2 Sekunden. Planen Sie den Speicher für die größten Responses Ihrer Routen, die gleichzeitig unterwegs sein können, und richten Sie wie bei `@idempotent` Alarme für Verdrängung ein.

Wenn Ihnen das Zusammenführen am Rand des Netzes (Edge) besser passt, bieten Proxys und CDNs es ebenfalls an, etwa `proxy_cache_lock` in nginx.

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

| Unterstützt | In der CI getestet |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, die neueste 5.x, 6.x und 7.x sowie das neueste Release, das der Bereich zulässt |
| Redis-Server 7.x, 8.x | `redis:7-alpine` und `redis:8-alpine`, Standalone |
| Backends | `RedisBackend` (synchron) und `AsyncRedisBackend` (`redis.asyncio`) |
| Client-Einstellungen | RESP2 und RESP3 (`protocol=2` / `3`), `decode_responses` an oder aus |

idemptx verwendet den Client, den Sie übergeben, so wie er ist: Es ändert nie sein Protokoll, seine Retries, seine Timeouts oder seinen Pool. Im Folgenden steht, was diese Einstellungen für idemptx bedeuten.

- **Warum 4.5.5**: idemptx bricht im normalen Betrieb laufende Redis-Befehle ab, z. B. eine Lock-Erneuerung, die noch auf ihre Antwort wartet, wenn der Request endet. In älteren redis-py-Versionen kann der Abbruch eines asynchronen Befehls dazu führen, dass ein späterer Befehl auf derselben Verbindung dessen Antwort liest, sodass ein Request die gecachte Response eines anderen Requests erhält (4.2.0 bis 4.4.3 und 4.5.0 bis 4.5.3, [CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) und [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)), oder die Verbindung unbrauchbar machen (4.4.4 und 4.5.4, beim unten beschriebenen `WATCH`/`MULTI`-Fallback des Locks).
- **Lua-Skripte**: Lock-Operationen laufen als Lua-Skripte (`EVALSHA`, und `SCRIPT LOAD`, wenn der Server mit `NOSCRIPT` antwortet, z. B. nach `SCRIPT FLUSH` oder einem Neustart). Nur ein Server, der diese Befehle überhaupt nicht kennt, bekommt den Fallback, und nur für den Lock: Einmalig wird eine Warnung protokolliert, und stattdessen laufen gleichwertige `WATCH`/`MULTI`/`EXEC`-Transaktionen. Eine ACL, die sie verweigert (`NOPERM`), wird nicht umgangen: Die Operation löst eine Exception aus. *ACL-Berechtigungen* weiter unten führt auf, was ein Redis-Benutzer braucht. `@coalesce` hat keinen Fallback: siehe seinen Punkt weiter unten.

  Der Fallback sendet die Lesezugriffe und Befehle jeder Transaktion über die Verbindung, über die ihr `WATCH` gesendet wurde, oder gar nicht. Muss sich diese Verbindung zwischendurch neu verbinden (etwa weil die Anwendung `disconnect()` auf dem Connection-Pool des Clients aufgerufen hat), lehnt idemptx das ab, sodass nichts Abgelehntes über eine neue Verbindung gesendet wird, und beginnt die Operation ab dem `WATCH` von vorn. Ebenso beginnt es sie von vorn, wenn die Verbindung während der Transaktion ausfällt (ein Verbindungsfehler oder ein Timeout, wofür redis-py während des Überwachens `WatchError` auslöst). Diese Verbindungsprobleme zählen zusammen, höchstens drei Neustarts: Das vierte lässt die Operation `redis.ConnectionError` auslösen, ein Storage-Ausfall (siehe *Storage-Ausfälle*). Ein geänderter überwachter Schlüssel oder ein `WatchError`, den ein Response-Callback der Anwendung ausgelöst hat, zählt nicht: Er lässt die Operation wie bisher so oft von vorn beginnen, wie er auftritt. Dieser `redis.ConnectionError` bedeutet nicht, dass nichts geschrieben wurde: Jedes zuvor gesendete `MULTI` ... `EXEC` kann unter seinem eigenen `WATCH` und über die Verbindung dieses `WATCH` gelaufen und nur seine Antwort verloren gegangen sein (bis zu vier, eines je `WATCH`, wenn jede Antwort verloren geht), das Ergebnis ist also unbekannt.

  Für die Dauer einer Transaktion setzt idemptx `connect`, `connect_check_health` und `retry` auf ihrem Verbindungsobjekt: Die Verbindung lehnt es ab, sich neu zu verbinden, und die Retry-Policy des Clients wirkt nicht mit, sodass redis-py keinen Befehl der Transaktion von sich aus erneut sendet (ab redis-py 5.0.2 sendet ein Client, der bei `WatchError` oder bei jeder Exception einen Retry macht, `MULTI` ... `EXEC` ohne das `WATCH` erneut, sobald `EXEC` festgestellt hat, dass sich ein überwachter Schlüssel geändert hat). Das ändert auch, welche Fehler redis-py während der Transaktion in einen `WatchError` umwandelt: einen Verbindungsfehler oder einen Timeout während des Überwachens, gleich welche Fehler die Policy des Clients aufführt, sodass eine dann verlorene Antwort ein Verbindungsproblem ist, das die Operation von vorn beginnen lässt, selbst wenn der Client etwa nur bei `TimeoutError` einen Retry macht. Wie andere Fehler herauskommen, liegt bei redis-py: Ein `ValueError`, den ein Response-Callback der Anwendung auslöst, nachdem `MULTI` ... `EXEC` gelaufen ist, kommt einmal heraus, und die Transaktion hat einmal gewirkt. Der Rest bleibt redis-py überlassen: die Befehle, die eine neue Verbindung einrichten, die der Connect-Callbacks der Anwendung, das `UNWATCH`, das die Transaktion beendet, und die Retry-Policy des Clients, sobald die Verbindung wieder im Pool ist. Eine eigene `connection_class` muss sich ausschließlich über `connect` und `connect_check_health` verbinden, wie es die Verbindungen von redis-py tun, und zulassen, dass diese und `retry` auf ihren Objekten gesetzt werden. Lassen sie sich nicht setzen, löst die Operation `TypeError` aus, bevor irgendetwas von der Transaktion gesendet wird; ein Request kann seinen Lock dann schon halten (mit `SET NX` genommen, das keine Transaktion braucht) und beim Bestätigen oder Freigeben scheitern, und der Lock bleibt dann bis zum Ende seiner `lock_ttl` bestehen, wie bei jedem Storage-Ausfall.

  Die Retry-Policy des Clients während einer Transaktion zu ändern, wird nicht unterstützt: Rufen Sie `set_retry()` auf dem Client auf, wenn keine Lock-Operation läuft. `set_retry()` setzt die Policy auch auf den Verbindungen, die gerade in Gebrauch sind, sodass ein Aufruf während einer Transaktion für deren Rest gilt und bestehen bleibt, wenn sie vorbei ist. Jede Ablehnung zählt weiterhin, auch wenn die neue Policy sie in einen `WatchError` umwandelt, und dann kann auch ein geänderter überwachter Schlüssel mitzählen: Die neue Policy kann auf mehrere Ablehnungen stoßen, bevor sie die Kontrolle zurückgibt, und jede davon zählt, sodass die Operation früher aufgeben kann. Ein Ausfall der Verbindung (ein Verbindungsfehler oder ein Timeout) während der Transaktion, in der sich die Policy geändert hat, zählt dagegen möglicherweise nicht, sodass die Operation öfter als dreimal von vorn beginnen kann: Die Grenze von drei Neustarts gilt nur, solange die Einstellungen des Clients unverändert bleiben. Eine neue Policy, die bei jeder Exception ohne Ende einen Retry macht, kann die Operation in den eigenen Retries des Clients festhalten, außerhalb der Reichweite von idemptx, wie es diese Einstellung bei jedem Befehl tut.
- **ACL-Berechtigungen**: idemptx verwendet nur Schlüssel, die mit seinem `prefix` beginnen (standardmäßig `idempotency:`). Es führt `GET`, `SET`, `DEL`, `PEXPIRE` und `EXISTS` aus, einige davon in seinen Lua-Skripten (Redis prüft auch die Befehle, die ein Skript ausführt, gegen die Berechtigungen des Benutzers), sowie `EVALSHA` und `SCRIPT LOAD`, um die Skripte auszuführen. Ein Redis-Benutzer für idemptx braucht diese Berechtigungen und keine weiteren (mit Ihrem eigenen Passwort und Ihrem `prefix` im Schlüsselmuster):

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  Auf einem Server ohne Lua-Skripting führt der Fallback des Locks statt der Skripte `WATCH`, `MULTI`, `EXEC` und `UNWATCH` aus und braucht daher `+watch +multi +exec +unwatch` anstelle von `+evalsha +script|load`. Das sind die Befehle von idemptx selbst. Für den Verbindungsaufbau braucht redis-py keine weitere Berechtigung (`AUTH` und `HELLO` brauchen keine). redis-py 5 und neuer senden außerdem `CLIENT SETINFO` und ignorieren es, wenn es abgelehnt wird; Redis vermerkt die Ablehnung dann in `ACL LOG`, was `+client|setinfo` vermeidet. Ein Client, der mit einer anderen Datenbank als 0, einem `client_name` oder einem `health_check_interval` erstellt wurde, braucht zusätzlich `+select`, `+client|setname` bzw. `+ping`. Alles andere, was Ihre Anwendung mit demselben Client tut, braucht eigene Berechtigungen.

  Eine fehlende Berechtigung zeigt sich nicht immer als Fehler-Response. Ohne `EVALSHA` (oder ohne `SCRIPT LOAD`, sobald der Server keine Skripte geladen hat, z. B. nach einem Neustart) nimmt ein Request den Lock, kann ihn aber weder erneuern noch freigeben: Er schlägt mit `500` fehl, bevor der Endpoint läuft, Retries mit demselben Schlüssel erhalten `409`, bis `lock_ttl` abläuft, und danach wieder `500`. Ohne `DEL` werden Responses wie gewohnt gespeichert und aus dem Cache ausgeliefert, aber jedes Speichern protokolliert einen Fehler (`Could not confirm storing the response ...`), und der Lock der Response bleibt, bis `lock_ttl` abläuft.
- **Server und Proxys ohne `HELLO`**: redis-py 8 spricht standardmäßig RESP3, das jede Verbindung mit `HELLO` eröffnet. Redis vor Version 6 sowie manche Proxys und Redis-kompatiblen Dienste unterstützen es nicht: redis-py 8.2 fällt dann mit einer Warnung auf RESP2 zurück, 8.0 und 8.1 scheitern aber mit `unknown command 'HELLO'`, und 8.1 ist das, was pip auf Python 3.10 installiert (8.2 braucht Python 3.11). Erstellen Sie den Client für einen solchen Server mit `protocol=2`: `redis.Redis(host='localhost', port=6379, protocol=2)` (redis-py 5+).
- **Verbindungslimit von redis-py 8**: Ein Client von redis-py 8 öffnet höchstens 100 Verbindungen (`max_connections`; frühere Versionen haben kein Limit), und ein Befehl, der eine weitere bräuchte, scheitert sofort mit `MaxConnectionsError`, für idemptx ein Storage-Ausfall (siehe *Storage-Ausfälle*). `AsyncRedisBackend` begrenzt nicht, wie viele Requests den Client gleichzeitig nutzen (`RedisBackend` führt seine Aufrufe in höchstens 40 Worker-Threads pro Event-Loop aus). Wenn auf einem Client mehr als 100 Befehle gleichzeitig laufen können, die Ihrer eigenen Anwendung eingeschlossen, erhöhen Sie `max_connections` oder verwenden Sie einen `BlockingConnectionPool`, damit zusätzliche Befehle auf eine Verbindung warten, mit einem `timeout`, damit sie nicht ewig warten:

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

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

  Retries lassen einen fehlschlagenden Befehl länger dauern, und die Timeouts begrenzen die Gesamtdauer nicht: Jeder gilt nur für einen Schritt. Ein Retry baut die Verbindung neu auf; das dauert bis zu `socket_connect_timeout` für den Verbindungsaufbau und bis zu `socket_timeout` für jeden Befehl, den redis-py zum Einrichten der Verbindung sendet (etwa `HELLO`, `CLIENT SETINFO`, `CLIENT MAINT_NOTIFICATIONS` oder `SELECT`, je nach redis-py-Version und Einstellungen des Clients), bevor der Befehl selbst erneut bis zu `socket_timeout` wartet. In einem Test mit den obigen Einstellungen, mit dem synchronen wie mit dem asynchronen Client und einem Server, der den Befehl nie beantwortete, schlug der Befehl mit jeder getesteten redis-py-Version (4.5.5, 4.6, 5.3, 6.4, 7.4, 8.1 und 8.2) nach 3,1 s fehl, wenn der Server die Einrichtungsbefehle sofort beantwortete. Beantwortete er jeden davon erst nach 0,9 s, schlug der Befehl mit redis-py 4.5.5 und 4.6 nach 3,1 s fehl, mit 5.3, 6.4 und 7.4 nach 8,5 s und mit 8.1 und 8.2 nach 14 s (16,7 s mit `db=1` statt des Standards `db=0`): länger als die 10 s zwischen Lock-Erneuerungen beim Standard `lock_ttl=30`. redis-py 8.1 und 8.2 senden standardmäßig außerdem `CLIENT MAINT_NOTIFICATIONS ON` und warten auf die Antwort, obwohl Redis 7.4 und 8.12 diesen Befehl mit einem Fehler beantworten; mit im Client abgeschalteten Wartungsbenachrichtigungen (Maintenance Notifications) oder einem Server, der diesen Fehler sofort sendete, schlug der Befehl nach 11,3 s fehl (14 s mit `db=1`). Messen Sie, wie lange ein fehlschlagender Befehl mit Ihrem Client, Ihrem Netzwerk und Ihrem Redis dauert, und wählen Sie die Timeouts, die Retries und `lock_ttl` so, dass er deutlich innerhalb von `lock_ttl / 3` endet, wie oben beschrieben.
- **Speicherlimit und Verdrängung**: Jeder Schlüssel, den idemptx speichert, hat eine TTL (`key_ttl` für eine gecachte Response, `lock_ttl` für einen Lock). Sobald Redis `maxmemory` erreicht, kann daher jede `maxmemory-policy` außer `noeviction` sie verdrängen, die `volatile-*`-Policies eingeschlossen. Eine verdrängte Response lässt einen Retry den Endpoint erneut ausführen. Ein verdrängter Lock lässt einen Retry den Endpoint ausführen, während der erste Request ihn noch ausführt; der erste Request protokolliert `Lost idempotency lock ...`, wenn sein Endpoint bei der nächsten Erneuerung noch läuft. In einem Test mit Redis 7.4 und 8.12, die über `maxmemory` hinaus gefüllt wurden, verdrängte jede verdrängende Policy gespeicherte Responses, und alle außer `allkeys-lfu` und `volatile-lfu` verdrängten auch den Lock eines Requests, dessen Endpoint lief, sodass ein Retry den Endpoint ein zweites Mal ausführte.

  Mit `noeviction` behält Redis jeden Schlüssel und lehnt stattdessen die Befehle ab, die mehr Speicher belegen können. Es antwortet `OOM command not allowed when used memory > 'maxmemory'`, was redis-py als `OutOfMemoryError` auslöst, eine Unterklasse von `ResponseError` (redis-py 4.5.5 löst direkt `ResponseError` aus):

  - Ein Request, der den Lock braucht, schlägt mit `500` fehl und führt den Endpoint nicht aus. Ebenso ein Retry eines Requests, der seinen Lock noch hält: Redis lehnt auch dessen `SET NX` ab, sodass er `500` statt `409` erhält.
  - Gespeicherte Responses werden weiterhin aus dem Cache ausgeliefert.
  - Ein Request, dessen Endpoint bereits läuft, behält seinen Lock (die Lock-Erneuerung funktioniert weiterhin), aber das Speichern seiner Response schlägt fehl. Das ist ein Storage-Ausfall (siehe *Storage-Ausfälle* oben): Der Client erhält die Response trotzdem, der Fehler wird protokolliert (`Could not confirm storing the response ...`) und `on_cache_error` greift, sodass ein Retry, der kommt, nachdem der Lock abgelaufen ist und Redis wieder Platz hat, den Endpoint erneut ausführt.

  Verwenden Sie daher `maxmemory-policy noeviction` für das Redis, das idemptx nutzt, idealerweise ein Redis nur für idemptx: Die Policy gilt für den ganzen Server und lässt sich daher nicht mit einem Cache teilen, der auf Verdrängung angewiesen ist. Setzen Sie `maxmemory` mit reichlich Spielraum über der Schätzung in [`key_ttl` wählen](#key_ttl-wählen) und lassen Sie lange bevor `used_memory` (in `INFO memory`) den Wert erreicht einen Alarm auslösen; `evicted_keys` (in `INFO stats`) muss bei 0 bleiben. Redis verwendet standardmäßig `noeviction`, ein als Cache eingerichteter Server aber womöglich nicht, und die Standard-Parametergruppe von Amazon ElastiCache verwendet `volatile-lru` ([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)): Prüfen Sie `CONFIG GET maxmemory-policy` oder die Einstellungen Ihres Dienstes.
- **`@coalesce` mit einem Redis-`storage_backend`** führt ebenfalls Lua-Skripte aus, und sonst nichts: keine Transaktion, und keinen Fallback auf einem Server ohne Lua-Skripting, wo es nur innerhalb jedes Workers zusammenführt (eine Warnung wird einmal protokolliert; siehe *Über Worker und Pods hinweg*). Es verwendet nur Schlüssel unter dem `prefix` des Backends und führt `EVALSHA`, `SCRIPT LOAD` (wenn der Server mit `NOSCRIPT` antwortet) und in seinen Skripten `GET`, `SET`, `DEL`, `PEXPIRE`, `EXISTS`, `TYPE`, `STRLEN`, `PTTL` und `TIME` aus: Ein Redis-Benutzer dafür braucht zusätzlich zu den obigen Berechtigungen `+type +strlen +pttl +time`. `INCR` braucht er nicht, ebenso wenig `WATCH`, `MULTI` oder `EXEC`. Ein abgelehnter Befehl lässt die Operation fehlschlagen, was das Zusammenführen wie jeden Redis-Ausfall behandelt, nie wie einen Server ohne Skripte: Ohne `SCRIPT LOAD` etwa funktioniert das Zusammenführen, bis der Server seine Skripte verliert (ein Neustart, ein `SCRIPT FLUSH`), und schlägt danach bei jeder Operation fehl, deren Skript es neu laden muss.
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

- **Request-Parameter**: Der Endpoint braucht einen Parameter mit der Annotation `Request`; sein Name spielt keine Rolle. Sowohl `async def`- als auch einfache `def`-Endpoints werden unterstützt (einfache Funktionen laufen im Threadpool, wie in FastAPI).
- **Rückgabewerte**: Eine `Response`, die Sie zurückgeben, wird unverändert gecacht. Jeden anderen Wert (dict, list, Pydantic-Modell) serialisiert der Dekorator so, wie FastAPI es tun würde, mit dem `response_model` der Route (samt seinen Optionen `response_model_include` / `exclude` / `by_alias` / `exclude_*`), `response_class` und `status_code`. Statuscode, Header und Cookies, die auf der temporären `Response` von FastAPI gesetzt werden, vom Endpoint (`response: Response`) oder von seinen Abhängigkeiten, werden genau so angewendet, wie FastAPI es tut, und ein dort gesetzter 5xx wird nicht gecacht. Um diese Response auch dann zu bekommen, wenn der Endpoint sie nicht deklariert, fügt der Dekorator der Signatur, die FastAPI auswertet, einen versteckten Keyword-only-Parameter hinzu (`_idemptx_response`, mit einem numerischen Suffix, falls der Endpoint schon einen Parameter dieses Namens hat); im OpenAPI-Schema erscheint er nicht. Wie in FastAPI werden Änderungen an dieser temporären Response ignoriert, wenn der Endpoint selbst eine `Response` zurückgibt. Die dekorierte Funktion ist immer eine Coroutine-Funktion, auch wenn der Endpoint ein einfaches `def` ist, sodass ein direkter Aufruf eine Coroutine zurückgibt. Deren `await` liefert die `Response`; wird die Funktion außerhalb ihrer eigenen Route aufgerufen, wird ein Wert, den der Endpoint zurückgibt und der keine `Response` ist, als einfaches JSON gerendert. Die Ausnahme ist `required=False` bei einem Request ohne `Idempotency-Key`: Der Endpoint läuft dann ohne Lock und ohne Caching (siehe `required`), und `await` liefert den eigenen Rückgabewert des Endpoints unverändert, z. B. ein `dict`.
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

Der Lock ist eine Lease: Er lebt `lock_ttl` lang, sofern der Request, der ihn hält, ihn nicht rechtzeitig erneuert. idemptx startet den Endpoint nur, solange die Lease seines Requests gültig ist, aber eine Lease kann nicht dafür sorgen, dass die Seiteneffekte des Endpoints genau einmal eintreten. Wenn etwas auf keinen Fall zweimal passieren darf (eine Karte belasten, eine Bestellung versenden), erzwingen Sie das zusätzlich in dem System, das diesen Seiteneffekt speichert, zum Beispiel mit einem Unique-Constraint auf den Idempotenzschlüssel (mit `key_scope` auf den Schlüssel zusammen mit der Identität im Scope, etwa der Mandanten-ID) in derselben Datenbanktransaktion oder mit Fencing Tokens, die dieses System prüft.

- **Ein verlorener Lock lässt einen zweiten Request laufen.** Verschwindet der Lock, während der Endpoint läuft, führt ein Retry mit demselben Schlüssel den Endpoint erneut aus, und zwar gleichzeitig. Das passiert, wenn Redis den Lock verliert (ein Neustart ohne Persistenz, ein Failover auf ein Replica, das ihn noch nicht erhalten hatte, Verdrängung unter `maxmemory`), wenn Redis länger nicht erreichbar ist, als der Lock noch zu leben hat, wenn etwas anderes den Lock löscht oder wenn der Prozess so lange hängt (eine lange Pause, ein blockierter Event-Loop, eine hängende Redis-Verbindung), dass er die Lease nicht mehr rechtzeitig erneuern kann. idemptx protokolliert den verlorenen Lock (`Lost idempotency lock ...`), und der Request, der ihn verloren hat, speichert seine Response nicht, solange ein anderer Request den Lock hält oder eine Response gespeichert hat. Damit Redis keine Locks verdrängt, siehe *Speicherlimit und Verdrängung* unter [Redis-Kompatibilität](#-redis-kompatibilität).
- **Die letzte Prüfung vor dem Start des Endpoints ist lokal.** Ein Request bestätigt seinen Lock beim Backend, bevor er den Endpoint startet. Ein einfacher `def`-Endpoint, der danach auf einen Worker-Thread wartet, wird erneut geprüft, wenn er einen bekommt, aber nur anhand dessen, was der Request selbst weiß: wann seine letzte Erneuerung erfolgreich war und ob eine Erneuerung festgestellt hat, dass der Lock weg ist. Ein zwischenzeitlich aus Redis gelöschter Lock fällt dort nicht auf.
- **`wait_timeout=0` (der Standard) beansprucht einen Schlüssel nie ein zweites Mal.** Geht die Lease vor dem Start des Endpoints verloren, liefert der Request eine gespeicherte Response aus oder antwortet mit `409`. `wait_timeout` begrenzt nur, wie lange ein Request auf einen anderen wartet; es bricht keinen Backend-Aufruf ab (siehe *Retries und Timeouts* unter [Redis-Kompatibilität](#-redis-kompatibilität)).
- **Eine verlorene Antwort lässt das Ergebnis offen.** Ein Cache-Schreibvorgang oder eine Freigabe, die eine Exception auslöst oder meldet, nichts geändert zu haben, beweist nicht, dass nichts geändert wurde: Die Response kann gespeichert oder der Lock freigegeben worden sein, durch den Befehl, dessen Antwort verloren ging. Das Freigeben oder Halten des Locks am Ende eines Requests geschieht nach bestem Bemühen (Best Effort), und der Request wartet höchstens 5 Sekunden darauf.
- **`key_ttl` zählt ab dem letzten erfolgreichen Schreibvorgang.** Wiederholt ein Redis-Client einen Cache-Schreibvorgang, dessen Antwort verloren ging, und erreicht diese Wiederholung Redis erst, nachdem die vom ersten Versuch gespeicherte Response abgelaufen ist, speichert sie die Response erneut für ein volles `key_ttl`, sofern bis dahin nicht ein anderer Request den Schlüssel hält oder eine Response gespeichert hat. Dafür genügt eine Wiederholung, die durch die Retries und das Backoff des Clients oder durch einen hängenden Prozess um mehr als die verbleibende Zeit von `key_ttl` verzögert wird; es kann also mit jedem `key_ttl` passieren, auch mit dem Standard von 3600 s: idemptx begrenzt nicht, wie lange ein Cache-Schreibvorgang dauert.
- **Eigene Backends** müssen den Lock-Vertrag in `idemptx.backend.base` ([Quellcode](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)) einhalten: das Token des Besitzers atomar vergleichen und `acquire_lock` `True` zurückgeben lassen, ohne den Lock zu verlängern, wenn dasselbe Token ihn bereits hält. Andernfalls erhält ein Request, dessen `acquire_lock`-Befehl nach dem Verlust seiner Antwort wiederholt wurde, `409` für seinen eigenen Lock.

---

## 📄 Lizenz

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
