<!-- source: README.md sha256:5465f5690550df8d84a6c557c3691a1e6659c1ebbb741ebf20f1da2fb8f16d2b -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | **Español** | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> Este documento es una traducción del [README.md](README.md) en inglés. En caso de discrepancia, prevalece la versión en inglés.

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> Un decorador de idempotencia para FastAPI, mínimo y con backends intercambiables, diseñado para pagos y para APIs que deben poder reintentarse de forma segura.

Admite Redis como backend para la deduplicación, el bloqueo distribuido y el almacenamiento en caché de respuestas.

---

## ✨ Características

- ✅ Admite el encabezado `Idempotency-Key` sin configuración adicional
- 🔒 Bloqueo respaldado por Redis para evitar la doble ejecución
- ⚡️ Backends síncronos y asíncronos, con detección automática
- 🧠 Validación de la firma de la solicitud (método + ruta + consulta ordenada + cuerpo, además de los encabezados `Authorization` y `Cookie` por defecto)
- 👥 `key_scope` opcional, que mantiene separadas las claves de distintos usuarios o inquilinos
- 🤝 `@coalesce` opcional, que permite que solicitudes `GET` idénticas y concurrentes sin `Idempotency-Key` compartan una sola ejecución del endpoint, dentro de cada proceso de trabajo o, a través de un Redis que ejecute scripts de Lua, entre procesos de trabajo y pods
- ⏳ Comportamiento configurable de `wait_timeout`
- 🔁 Reproducción exacta de la respuesta desde la caché (bytes del cuerpo, código de estado y encabezados) para dict, list, modelos de Pydantic, rutas con `response_model` y cualquier `Response` que no sea de streaming
- 🚫 Las respuestas 5xx no se almacenan en caché por defecto, de modo que un reintento puede tener éxito tras un error transitorio
- 🧵 Funciona con endpoints `async def` y `def` normales
- 🔢 Backend en memoria para pruebas y uso local

---

## 📦 Instalación

```bash
pip install idemptx
```

Requiere Python 3.10 o posterior e instala redis-py `>=4.5.5,<9`. Consulte [Compatibilidad con Redis](#-compatibilidad-con-redis) para ver los servidores Redis compatibles y la configuración del cliente que importa.

---

## 🚀 Inicio rápido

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

> ⚠️ Su endpoint necesita un parámetro anotado como `Request`. Cualquier nombre sirve (p. ej., `req: Request`).

Los clientes envían en el encabezado `Idempotency-Key` un valor nuevo y aleatorio para cada operación, como un UUID v4, y la misma clave con la misma solicitud cada vez que reintentan esa operación. Consulte *Aislamiento entre usuarios* en Limitaciones para saber por qué la clave no debe ser predecible.

---

## 💡 Ejemplos

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) es una API de pagos que se ejecuta con Redis en Docker Compose, con la configuración que este documento recomienda para pagos. Iníciela con `docker compose up --build` y luego ejecute su demostración, `python3 client.py`: la demostración reintenta un pago, reutiliza su clave de idempotencia para un pago distinto, reintenta un pago que todavía está en curso y envía uno sin clave, y muestra cada respuesta y cuántas veces se cobró cada pago. El README del ejemplo explica cada respuesta y cada ajuste.

---

## 🚦 Respuestas de error

`@idempotent` informa de los problemas lanzando excepciones. `install_exception_handlers(app)` registra un manejador que las responde con los códigos de estado que recomienda el borrador de la IETF [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/). Sin él, FastAPI las trata como errores no controlados y el cliente recibe un `500 Internal Server Error`.

| Situación | Excepción | Estado | Encabezados adicionales |
|---|---|---|---|
| Falta el encabezado `Idempotency-Key` (y `required=True`) | `MissingKeyException` | `400` | |
| Clave reutilizada con una solicitud de otra firma (y `validate_signature=True`) | `ConflictRequestException` | `422` | |
| Clave que otra solicitud todavía está procesando | `RequestInProgressException` | `409` | `Retry-After: 1` |

El cuerpo tiene la forma de error habitual de FastAPI, p. ej., `{"detail": "Missing Idempotency-Key"}`. Cada excepción expone además `status_code`, `detail` y `headers`, para que pueda construir su propia respuesta a partir de ellos.

Una `HTTPException` que lance `key_scope` llega al cliente tal cual. Cualquier otra excepción que lance, o un valor que devuelva y que no sea un ámbito válido (una cadena que no esté en blanco y que se pueda codificar en UTF-8), hace que la solicitud falle con un `RuntimeError`, un `500` tanto si el manejador está instalado como si no: consulte [Aislar las claves por usuario o inquilino (`key_scope`)](#aislar-las-claves-por-usuario-o-inquilino-key_scope).

Una solicitud se compara con la respuesta almacenada para su clave, de modo que una solicitud distinta enviada mientras la primera con esa clave todavía se está ejecutando recibe `409` (o espera, con `wait_timeout`), no `422`. Recibe `422` una vez que la primera respuesta se ha almacenado; si esa respuesta no se almacena en caché (véase `cache_status_codes`), se ejecuta en cambio como una solicitud nueva.

> ⚠️ Cambio de comportamiento en 0.3.0: una clave reutilizada con una solicitud distinta es un **422**. La 0.2.x no incluía ningún manejador, y las propias pruebas de este proyecto lo asignaban a 409. Para mantener el 409, registre su propio manejador para `ConflictRequestException`.

Un manejador que usted mismo registre para una de estas excepciones tiene prioridad sobre el de `install_exception_handlers`. Un manejador para su clase base, `IdempotencyException`, solo tiene prioridad si lo registra después de llamar a `install_exception_handlers(app)`: si lo registra antes, queda reemplazado. Para cambiar el valor de `Retry-After`, establezca `RequestInProgressException.default_retry_after` (en segundos).

---

## 🔧 Uso avanzado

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

El ejemplo enumera todas las opciones en el orden de los parámetros de `idempotent()`. La última, `key_scope`, solo se puede pasar por nombre; `user_scope` representa una función como la de [Aislar las claves por usuario o inquilino (`key_scope`)](#aislar-las-claves-por-usuario-o-inquilino-key_scope).

- `key_ttl` (por defecto `3600`, es decir, 1 hora): segundos que una respuesta completada permanece en caché para reproducirla. Debe ser > 0. Véase [Cómo elegir `key_ttl`](#cómo-elegir-key_ttl).
- `wait_timeout` (por defecto `0`): cuando otra solicitud tiene el bloqueo de la misma clave, espera como máximo esta cantidad de segundos (comprobando cada 0.1 s): la respuesta en caché de esa solicitud se reproduce en cuanto aparece, y si esa solicitud libera la clave sin almacenar ninguna (falló, o su respuesta no se almacena en caché), esta solicitud se hace cargo de la clave y ejecuta el endpoint. `0` responde de inmediato con `RequestInProgressException` (409), y lo mismo ocurre cuando la espera termina mientras la otra solicitud todavía tiene el bloqueo.
- `validate_signature` (por defecto `True`): compara un hash de la solicitud con el almacenado para la clave y lanza `ConflictRequestException` (422) cuando difieren. El hash abarca el método, la ruta, los parámetros de consulta ordenados por nombre, los bytes sin procesar del cuerpo y los encabezados enumerados en `signature_headers`. Con `False`, no se calcula ningún hash y cualquier solicitud que reutilice una clave recibe la respuesta en caché, la envíe quien la envíe (con `key_scope`, cualquier solicitud con el mismo ámbito).
- `signature_headers` (por defecto `('authorization', 'cookie')`): encabezados de la solicitud (sin distinguir mayúsculas de minúsculas) incluidos en la firma. Con el valor por defecto, una solicitud que reutilice una clave con otras credenciales (el token o la cookie de sesión de otro usuario) recibe un 422 en lugar de la primera respuesta, salvo que `key_scope` dé ámbitos distintos a las dos solicitudes: la segunda se ejecuta entonces como una solicitud nueva. Los usuarios que envían las mismas credenciales, como una clave de API que comparte un equipo, tienen la misma firma. Lea *Aislamiento entre usuarios*, en Limitaciones más abajo, antes de reducir la lista, y añada cualquier otro encabezado con el que se autentiquen sus clientes. Debe ser una secuencia de nombres, no una sola cadena.
- `cache_status_codes` (por defecto `range(100, 500)`, es decir, todo salvo 5xx): códigos de estado cuyas respuestas se almacenan en caché y se reproducen. Una respuesta con otro estado se devuelve igualmente, pero no se almacena en caché, de modo que un reintento con la misma clave vuelve a ejecutar el endpoint. Por ejemplo, `range(200, 300)` almacena en caché solo los éxitos y `range(100, 600)` lo almacena todo.
- `lock_ttl` (por defecto `30`): vida, en segundos (> 0), del bloqueo que una solicitud mantiene sobre su clave mientras se ejecuta el endpoint. El bloqueo se renueva cada `lock_ttl / 3` segundos mientras la solicitud siga trabajando con él, así que el endpoint puede ejecutarse durante más tiempo que `lock_ttl`; `lock_ttl` solo limita cuánto tiempo un proceso caído o atascado mantiene bloqueada la clave. Pasado ese tiempo, un reintento con la misma clave vuelve a ejecutar el endpoint.
- `on_cache_error` (por defecto `'hold_lock'`): qué ocurre con el bloqueo cuando el endpoint devolvió una respuesta que debía almacenarse en caché, pero no se confirmó que se almacenara, porque el backend lanzó una excepción o la solicitud se canceló entretanto (véase *Fallos del almacenamiento* más abajo). `'hold_lock'` intenta mantener el bloqueo hasta que expire `lock_ttl`, de modo que los reintentos en ese intervalo reciben `RequestInProgressException` (409) en lugar de volver a ejecutar el endpoint. `'release_lock'` intenta liberarlo de inmediato (fail-open: salvo que la respuesta sí se haya almacenado, un reintento vuelve a ejecutar el endpoint). Cualquiera de las dos solo actúa sobre un bloqueo que esta solicitud todavía tenga.
- `required` (por defecto `True`): con `False`, una solicitud sin encabezado `Idempotency-Key` ejecuta el endpoint con normalidad, sin bloqueo ni caché, en lugar de lanzar `MissingKeyException` (400).
- `key_scope` (por defecto `None`, solo por nombre): una función que recibe la solicitud y devuelve su ámbito: una cadena que no esté en blanco y que se pueda codificar en UTF-8, como el ID del usuario o del inquilino autenticado. Las solicitudes con ámbitos distintos nunca comparten un bloqueo ni una respuesta en caché. Se llama una vez para cada solicitud con una `Idempotency-Key`. Con `None`, las claves son las mismas que sin esta opción. Consulte [Aislar las claves por usuario o inquilino (`key_scope`)](#aislar-las-claves-por-usuario-o-inquilino-key_scope).

### Cómo elegir `key_ttl`

Un reintento obtiene la respuesta almacenada solo mientras está en caché, durante `key_ttl` segundos después de que la primera solicitud la almacenara. Una solicitud enviada más tarde con la misma `Idempotency-Key` vuelve a ejecutar el endpoint, como una solicitud nueva. Elija un `key_ttl` más largo que el tiempo dentro del cual sus clientes pueden volver a enviar una solicitud:

- El valor por defecto, 1 hora, cubre los reintentos automáticos de un cliente y una solicitud enviada de nuevo tras una interrupción breve, p. ej., por un cliente que perdió la conexión durante unos minutos.
- Para operaciones que no deben ejecutarse dos veces, como pagos y pedidos, use 24 horas y reserve memoria de Redis para ello como se muestra más abajo. A modo de comparación, la API v1 de Stripe elimina las claves de idempotencia cuando tienen al menos 24 horas de antigüedad ([Idempotent requests](https://docs.stripe.com/api/idempotent_requests)), y la utilidad de idempotencia de Powertools for AWS Lambda conserva sus registros durante 1 hora por defecto ([Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)).

`key_ttl` se configura por endpoint, de modo que solo los endpoints que necesitan uno más largo lo pagan en memoria:

```python
@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60)  # 24 hours
async def create_payment(request: Request):
    return {'status': 'paid'}
```

**Memoria.** Redis guarda cada respuesta almacenada en caché en los últimos `key_ttl` segundos, por lo que ocupan aproximadamente:

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

Cuente solo las solicitudes que almacenan una respuesta: las reproducciones y las respuestas que no se almacenan en caché (véase `cache_status_codes`) no ocupan memoria. Si el tráfico varía, cuente las respuestas almacenadas en caché en el periodo de duración `key_ttl` con más actividad, en lugar de multiplicar una tasa por `key_ttl`. Una respuesta en caché ocupa más memoria que su cuerpo: idemptx almacena el cuerpo codificado en base64, lo que multiplica su tamaño por 4/3, en un registro JSON con el código de estado, los encabezados y la firma de la solicitud, y Redis añade su propia sobrecarga a cada clave. Medido con Redis 7.4 y 8.12, una respuesta con un cuerpo de hasta 4 KB ocupó 4/3 del cuerpo más hasta 1 KB aproximadamente, p. ej., de 3.6 a 3.8 KB para un cuerpo JSON de 2 KB. Las respuestas más grandes ocuparon más aún, porque el asignador de memoria de Redis redondea cada valor hacia arriba a una de sus clases de tamaño (size classes): 4/3 del cuerpo más 2.1 KB para un cuerpo de 6 KB, y más 10.8 KB para un cuerpo de 64 KB. Para ver cuánto ocupan sus respuestas, ejecute `MEMORY USAGE` sobre algunas de las claves que almacena idemptx (`idempotency:cache:{...}` con el prefijo por defecto).

Con cuerpos de 2 KB, contados como 4 KB cada uno (1 KB = 1024 bytes, 1 MB = 1024 KB, 1 GB = 1024 MB):

| Respuestas almacenadas en caché por segundo | `key_ttl=300` (5 min) | `key_ttl=3600` (1 h, por defecto) | `key_ttl=86400` (24 h) |
|---|---|---|---|
| 1 | 1.2 MB | 14 MB | 338 MB |
| 10 | 12 MB | 141 MB | 3.3 GB |
| 100 | 117 MB | 1.4 GB | 33 GB |

Los bloqueos añaden poco: una clave pequeña por cada solicitud en curso. Deje a Redis margen de sobra por encima de la estimación y evite que desaloje las claves de idemptx: véase *Límite de memoria y desalojo* en [Compatibilidad con Redis](#-compatibilidad-con-redis).

> ⚠️ Cambio de comportamiento en 0.3.0: 0.2.x conservaba las respuestas durante 300 segundos por defecto, al igual que la primera versión candidata, 0.3.0rc1. Con el nuevo valor por defecto, Redis guarda hasta 12 veces más respuestas en caché, a más tardar una hora después de la actualización. Asegúrese de que tenga espacio para ellas, o pase `key_ttl=300` para mantener el valor por defecto anterior.

### Aislar las claves por usuario o inquilino (`key_scope`)

Sin `key_scope`, una solicitud se almacena bajo su método, su ruta y su `Idempotency-Key`, de modo que las solicitudes de dos usuarios que envían la misma clave comparten un bloqueo y una respuesta en caché: solo la comprobación de la firma impide que el segundo usuario reciba la respuesta del primero (consulte *Aislamiento entre usuarios* en Limitaciones). Con `key_scope`, cada solicitud se almacena también bajo su ámbito (scope), una cadena que una función suya devuelve para ella, como el ID del usuario o del inquilino autenticado. Las solicitudes con ámbitos distintos nunca comparten un bloqueo ni una respuesta en caché, sean cuales sean sus firmas: cada usuario o inquilino ejecuta el endpoint una vez por cada una de sus claves y recibe sus propias respuestas.

La función recibe la `Request` y nada más. idemptx la llama una vez para cada solicitud con una `Idempotency-Key`, después de que se ejecuten el middleware y las dependencias del endpoint, y antes de leer la caché o adquirir el bloqueo. FastAPI no resuelve los parámetros de la función, así que esta no puede declarar dependencias propias: lee una identidad que su autenticación ya ha verificado, de `request.state` o de `request.user`. FastAPI entrega lo que devuelve una dependencia solo al endpoint, por lo que una dependencia tiene que guardar la identidad también en `request.state`. Para dejar su dependencia de autenticación tal como está, envuélvala en una que lo haga:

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

`get_current_user` podría establecer `request.state` por sí misma, pero las pruebas que la sustituyen con `app.dependency_overrides[get_current_user]` se saltarían entonces ese paso, y sus solicitudes con una clave recibirían un `500`. Una dependencia que la envuelve, como `payment_user`, sigue funcionando con esas sustituciones. Si el endpoint pide el usuario con `Security(get_current_user, scopes=[...])` (scopes de OAuth2, que no tienen nada que ver con `key_scope`), haga que la dependencia que la envuelve use `Security` con los mismos scopes, y no añada otra dependencia de `get_current_user` sin ellos: FastAPI autenticaría entonces cada solicitud dos veces.

La función debe recibir la `Request` como único parámetro (también puede recibir `*args` y `**kwargs`), o `@idempotent` lanza `TypeError` al aplicarse. Cualquier otro parámetro se rechaza, sea cual sea su valor por defecto o su anotación, salvo que un `functools.partial` lo vincule: FastAPI no lo resuelve, así que un `Depends(...)`, un `Header()` o un `Field()` de Pydantic en él mantendría el mismo valor en todas las solicitudes, y el ámbito también. Lo mismo vale para una función detrás de `functools.wraps`, para un método enlazado (bound method) y su `__call__`, y para el `__call__` de un objeto: idemptx sigue la llamada hasta la función que se ejecuta y lee sus parámetros de su código, sin leer ni evaluar las anotaciones ni ejecutar ningún otro código suyo, como una `property` o un `__repr__`. Rechaza lo que no puede seguir: una función u otro objeto invocable escrito en C, como `len`, un envoltorio de `lru_cache`, o `operator.call` y `Context.run`, que pasarían la `Request` a código que idemptx no puede comprobar (salvo `operator.attrgetter`, `itemgetter` y `methodcaller`, que reciben solo la `Request`); un `__call__` que calcula una `property`; una subclase de `partial` que redefine `__call__`; un `partial` asignado como `__call__` de una clase (escriba `staticmethod(partial(...))` en su lugar); y una llamada que vuelve a sí misma, que da más de 64 pasos (cada partial, método, objeto y envoltorio del camino, y la función en la que termina) o que vincula más de 256 argumentos. Para llamar a una función a través de uno de ellos, haga la llamada en una función propia. Para dar a la función otro valor, como un prefijo, no lo convierta en un parámetro con un valor por defecto: `def user_scope(request, prefix='user-v1')` se rechaza. En su lugar, defina la función en una clausura (closure), por ejemplo dentro de un `def make_scope(prefix)` que la devuelva, o vincule el valor con `functools.partial`, de modo que quede una sola posición, la de la `Request`: por palabra clave, como `partial(scope, prefix='user-v1')` para `def scope(request, prefix)`; por posición, como `partial(scope, 'user-v1')` para `def scope(prefix, request)` (un parámetro anterior a la `Request` solo puede vincularse por posición); o, en Python 3.14 y posteriores, por posición después de un `functools.Placeholder` que ocupa el lugar de la `Request`, como `partial(scope, Placeholder, 'user-v1')` para `def scope(request, prefix)`. El `partial` debe vincular todos los parámetros salvo la `Request`, y ninguno de ellos a un `Depends(...)`, un `Header()` ni ningún otro valor que FastAPI resolvería.

Con el `AuthenticationMiddleware` de Starlette, la función puede leer `request.user`. Compruebe que el usuario está autenticado y tiene un ID: una solicitud anónima tiene un `UnauthenticatedUser`, cuyo `display_name` es `''`, así que `f'user-v1:{request.user.display_name}'` daría a todas las solicitudes anónimas el mismo ámbito, `'user-v1:'`.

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

Con la comprobación de la firma por defecto (`validate_signature=True`) y `install_exception_handlers(app)`, una solicitud transcurre así:

| Solicitud | Qué ocurre |
|---|---|
| Sin `Idempotency-Key` | No se llama a `key_scope`. Con `required=True`, un `400`; con `required=False`, el endpoint se ejecuta, sin bloqueo ni caché. |
| `key_scope` lanza una `HTTPException` | La respuesta de esa excepción, p. ej., un `401` con su encabezado `WWW-Authenticate`, y nada en el registro de idemptx. La solicitud no lee la caché, no adquiere el bloqueo ni ejecuta el endpoint. |
| `key_scope` lanza cualquier otra cosa, o no devuelve un ámbito válido | Un `500` (un `RuntimeError`, se use `install_exception_handlers` o no) y un error en el registro. La solicitud no lee la caché, no adquiere el bloqueo ni ejecuta el endpoint. |
| Cancelada mientras se ejecuta `key_scope` | La cancelación sigue su curso, y nada en el registro de idemptx. La solicitud no lee la caché, no adquiere el bloqueo ni ejecuta el endpoint. |
| Mismo ámbito y misma clave que una respuesta almacenada | Se reproduce la respuesta almacenada (`X-Idempotency-Status: hit`), o un `422` si la firma de la solicitud difiere de la de la almacenada. Mientras se ejecuta la primera solicitud: un `409`, o una espera con `wait_timeout`. |
| Otro ámbito, la misma clave | Una solicitud nueva (`new`): no espera a la solicitud del otro ámbito, no entra en conflicto con ella ni la reproduce. |

Un ámbito válido es una cadena que no está vacía ni consta solo de espacios en blanco, y que se puede codificar en UTF-8: una cadena con un sustituto suelto (lone surrogate), por ejemplo, no lo es. Sin `install_exception_handlers`, el `400`, el `409` y el `422` son `500` (consulte [Respuestas de error](#-respuestas-de-error)). Con `validate_signature=False`, una solicitud con el mismo ámbito y la misma clave que una respuesta almacenada recibe esa respuesta, sea cual sea su firma.

Lo que debe tener en cuenta:

- **El endpoint no se ejecuta en una reproducción**, así que tampoco una comprobación que esté en su cuerpo. Autentique y autorice cada solicitud en una dependencia o en un middleware, que también se ejecutan en las reproducciones. De lo contrario, una solicitud cuyos permisos se hayan reducido desde entonces, p. ej., una con un token que ya no puede hacer pagos y `signature_headers=()`, sigue recibiendo la respuesta almacenada para su ámbito.
- **Use una identidad autenticada y estable.** El ámbito decide de quién son las respuestas que puede recibir una solicitud. Derívelo de lo que su autenticación verificó, nunca de un encabezado o un parámetro que el cliente pueda fijar a su antojo (un encabezado de inquilino sirve una vez que su aplicación ha comprobado que el usuario pertenece a ese inquilino). No use el token, una dirección de correo electrónico ni un nombre visible, que cambian o se pueden reutilizar: use ID estables que nunca se asignen a otra persona.
- **Mejor fallar que compartir.** Si una solicitud no tiene identidad, lance una excepción. No incluya `None` ni un ID vacío en la cadena (`f'user-v1:{None}'` es un ámbito válido, el mismo para todas esas solicitudes), y no recurra a un valor compartido como `'anonymous'`.
- **El mismo ámbito en cada intento.** Un reintento debe obtener el ámbito del primer intento, o ejecutará el endpoint de nuevo: no lo derive de nada que cambie entre intentos, como el token, un ID de sesión o la hora.
- **Indique qué identifica el ámbito, con una versión.** Empiécelo con el tipo de identidad y una versión, como `user-v1:<id>` o `tenant-v1:<id>`, para que ID de distintos tipos, o de un esquema de ID que usted sustituya, nunca den el mismo ámbito. Si el ámbito combina varios valores, valide cada uno y luego combínelos sin ambigüedad, p. ej., `json.dumps(['user-v1', tenant_id, user_id])`.
- **`request.state`, no una `ContextVar`.** Una dependencia `def` normal se ejecuta en un hilo de trabajo, y una `ContextVar` que establezca se pierde cuando retorna. Pase la identidad en `request.state`.
- **No toque el cuerpo.** No lea la solicitud con `request.stream()` ni con `request.form()` en la función: idemptx no podría volver a leer el cuerpo para la firma de la solicitud.
- **Un parámetro `Request`.** Como cualquier endpoint de `@idempotent`, el endpoint necesita un parámetro anotado como `Request`; la función recibe esa solicitud.
- **Aplicaciones montadas.** Una subaplicación montada con `app.mount(...)` no ejecuta las dependencias de la aplicación en la que está montada (`FastAPI(dependencies=[...])`): declare la dependencia que establece `request.state` en la subaplicación o en sus rutas, o cada una de sus solicitudes con una clave recibirá un `500`. El middleware sí abarca las aplicaciones montadas.
- **`async def`, salvo que bloquee.** Una función `async def` se ejecuta en el bucle de eventos, y también un `partial` o un método enlazado de una de ellas y un objeto cuyo `__call__` sea una de ellas: idemptx lo lee del código de la función en la que termina la llamada. Una función `def` normal se ejecuta en un hilo de trabajo, como máximo 40 a la vez por bucle de eventos, aparte del pool de hilos que ejecuta los endpoints y las dependencias `def` normales. No se puede interrumpir: conserva su hilo hasta que termina, aunque su solicitud ya se haya cancelado, y una solicitud cancelada por un ámbito de cancelación de anyio no termina hasta entonces. Una función que solo lee `request.state` o `request.user` conviene escribirla como `async def`. Si la función devuelve un awaitable, idemptx lo espera una vez. Un `Task` o un `Future` que devuelva sigue siendo de la aplicación: idemptx nunca lo cancela, aunque se cancele la solicitud. Una corrutina que devuelva y que no haya empezado cuando se cancela la solicitud se cierra. Se ejecuta para cada solicitud con una clave, reproducciones incluidas, así que manténgala rápida y sin efectos secundarios.
- **Privacidad.** idemptx solo incorpora el ámbito a la clave mediante el hash: no lo registra ni lo almacena. Cuando la función falla (lanza cualquier cosa salvo una `HTTPException`, que llega al cliente tal cual y no se registra, o no devuelve un ámbito válido), idemptx registra un error con el nombre de la función, el método HTTP, la plantilla de ruta de la propia ruta, qué salió mal y el tipo de la excepción o del valor devuelto, p. ej., `key_scope user_scope failed for POST /payments: raised (LookupError)`, pero no el ámbito, la ruta real de la solicitud, el mensaje de la excepción ni su traceback. La plantilla de ruta es la de la ruta en su propia aplicación: en una aplicación montada con `app.mount('/tenants/{tenant}', ...)`, la parte de la ruta que coincidió con el montaje, como el nombre del inquilino, no se registra.

**`signature_headers` con `key_scope`.** Dentro de un ámbito, la comprobación de la firma sigue aplicándose, así que mantenga el valor por defecto, `('authorization', 'cookie')`, salvo que tenga un motivo para cambiarlo. Con el valor por defecto, un reintento enviado con un token de acceso renovado recibe un `422`, como sin `key_scope`. Si el ámbito es el usuario autenticado, puede omitir `authorization`, `signature_headers=('cookie',)`, para que ese reintento reciba en su lugar la respuesta almacenada, pero solo si una respuesta puede ir a todos los tokens y sesiones de ese usuario: el reintento la recibe exactamente como se almacenó, con su cuerpo y sus encabezados `Set-Cookie` incluidos, de modo que una sesión con menos permisos, o en otro dispositivo, recibiría lo que recibió la primera. Omita `cookie` solo con la misma condición, y mantenga cualquier otro encabezado del que dependan sus respuestas.

**Activar `key_scope`, cambiarlo o desactivarlo.** Al actualizar de 0.3.x o 0.4.0 a 0.4.1 sin definir `key_scope` y sin cambiar otras opciones, las solicitudes cuyos nombres de encabezado están todos en minúsculas conservan sus claves de almacenamiento y sus firmas: los procesos con y sin la actualización comparten bloqueos y respuestas almacenadas para esas solicitudes, así que puede actualizarlos de uno en uno. Antes de 0.4.1, idemptx buscaba el `Idempotency-Key` y los encabezados de `signature_headers` solo con nombres en minúsculas: si un servidor o un middleware le da a su aplicación nombres con otra combinación de mayúsculas y minúsculas, lea [la actualización desde 0.4.0 en el registro de cambios](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040) antes de actualizar. Actualizar desde 0.2.x es distinto: 0.3.0 y las versiones posteriores no leen las respuestas ni los bloqueos que almacenó 0.2.x, así que siga los [pasos de actualización del registro de cambios](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x) antes de desplegar. Definir `key_scope` en un endpoint, cambiar lo que devuelve o quitarlo cambia las claves de las solicitudes de ese endpoint: un intento enviado antes del cambio y su reintento después de él ya no comparten un bloqueo ni una respuesta almacenada, de modo que el reintento ejecuta el endpoint de nuevo, incluso mientras el primer intento todavía se está ejecutando. idemptx nunca busca una solicitud bajo ambas claves (no hay lecturas dobles): no puede comprobar ambas de forma atómica, y una respuesta almacenada sin ámbito no registra de quién era. Esperar a que pasen `lock_ttl` o `key_ttl` tampoco hace que el cambio sea seguro: una solicitud conserva su bloqueo mientras se ejecuta, y un cliente puede reintentar más tarde que `key_ttl`. Por lo tanto:

- Cambie a la vez todos los procesos que sirven el endpoint, o enrute las solicitudes de modo que todos los intentos de una operación lleguen a procesos con la misma configuración: los procesos con configuraciones distintas no ven los bloqueos de los demás.
- Haga el cambio cuando no haya ninguna solicitud del endpoint en curso, o siga enviando las solicitudes de las operaciones iniciadas antes del cambio a procesos con la configuración anterior, mientras los clientes puedan reintentarlas.
- Proteja lo que no debe ocurrir dos veces también en el sistema que lo registra, como se describe en [Limitaciones conocidas del bloqueo](#limitaciones-conocidas-del-bloqueo), para que un reintento que ejecute el endpoint de nuevo no pueda repetir su efecto secundario: registre un ID único de la operación en la misma transacción de base de datos, o dé un ID de la operación a un proveedor de pagos que admita claves de idempotencia. Transmítale la `Idempotency-Key` tal cual solo si el proveedor separa las claves según la misma identidad que su ámbito, p. ej., si cada inquilino tiene su propia cuenta en el proveedor: a través de una cuenta que comparten varios inquilinos, dos inquilinos que envíen la misma clave recibirían el resultado de una sola operación. Si no, transmita un ID que difiera entre inquilinos y entre operaciones y que sea el mismo en cada intento, como `json.dumps([tenant_id, idempotency_key])` o el ID de un pedido que el cliente envía con cada intento.
- Las operaciones iniciadas antes del cambio conservan su ID en el sistema posterior: si lo que transmite al proveedor cambia con la configuración, siga transmitiendo el ID anterior en los reintentos de esas operaciones, tanto si activa `key_scope` como si vuelve a desactivarlo.

### Bloqueo y concurrencia

- Una solicitud adquiere un bloqueo sobre su clave (el método, la ruta y la `Idempotency-Key`, y su ámbito con `key_scope`) antes de ejecutar el endpoint, y vuelve a consultar la caché después de adquirirlo, de modo que, si entretanto se almacenó una respuesta, se reproduce esa respuesta.
- El bloqueo pertenece a la solicitud que lo adquirió: una solicitud cuyo bloqueo expiró no puede liberar ni renovar el bloqueo de la solicitud que se hizo cargo de la clave, y nunca sobrescribe la respuesta que esa solicitud almacena.
- Si resulta que el bloqueo expiró antes de que empezara el endpoint, el endpoint no se ejecuta: la solicitud reproduce una respuesta almacenada o, mientras no haya pasado su `wait_timeout`, vuelve a reclamar la clave, y en caso contrario responde con `RequestInProgressException` (409). Esto se comprueba de nuevo cuando un endpoint `def` normal obtiene su hilo de trabajo, ya que puede haber tenido que esperar uno.
- Si la solicitud se cancela después de que el endpoint haya devuelto su respuesta, pero antes de que esta se almacene, `on_cache_error` se aplica igual que ante un error de almacenamiento. Un endpoint `async def` cancelado mientras se ejecuta se interrumpe y el bloqueo se libera, de modo que un reintento lo vuelve a ejecutar. Un endpoint `def` normal no se puede interrumpir en su hilo de trabajo: la solicitud mantiene el bloqueo hasta que el endpoint termina, intenta almacenar su respuesta dentro de un tiempo límite (véase *Fallos del almacenamiento*) y solo entonces deja pasar la cancelación. Un reintento reproduce esa respuesta solo si se almacenó; si no se puede confirmar que se haya almacenado, se aplica `on_cache_error`.
- Además del servidor, que cancela una solicitud una sola vez (p. ej., cuando se detiene), puede cancelarla un ámbito de cancelación (cancel scope) de anyio que envuelva la solicitud: un middleware de tiempo de espera de solicitudes construido sobre uno, o el `BaseHTTPMiddleware` de Starlette cuando su `dispatch` deja de esperar a `call_next` (p. ej., si `asyncio.wait_for(call_next(request), timeout)` lanza `TimeoutError`). anyio no interrumpe lo que se ejecuta en un hilo de trabajo, `run_in_threadpool` incluido, pero, una vez terminado ese trabajo, un endpoint `async def` se interrumpe en su siguiente `await` que compruebe la cancelación. Solo se almacena, como se describe arriba, la respuesta de un endpoint que devuelve su valor. Un middleware de tiempo de espera que espera a que termine toda la aplicación, como uno construido sobre un ámbito de cancelación, responde solo cuando la solicitud ha terminado: en el caso de un endpoint `def`, cuando este ha terminado y la solicitud ha almacenado su respuesta o ha desistido de hacerlo. Cuándo responde otro middleware depende de cómo esté construido.
- Con uvicorn, un cliente que se desconecta no cancela la solicitud: el endpoint se ejecuta hasta el final y su respuesta se almacena, de modo que el reintento del cliente recibe `409` mientras el endpoint se ejecuta y, después, la respuesta reproducida.
- El bloqueo es una concesión temporal (lease), no una garantía de que los efectos secundarios del endpoint ocurran exactamente una vez: véase [Limitaciones conocidas del bloqueo](#limitaciones-conocidas-del-bloqueo).

### Fallos del almacenamiento

Esto es lo que ocurre cuando el backend de almacenamiento lanza una excepción (p. ej., Redis no está accesible). Una llamada que lanzó una excepción puede haber surtido efecto igualmente: la conexión puede cortarse después de que Redis ejecutara el comando, pero antes de que llegara su respuesta. Por eso idemptx considera desconocido, y no fallido, el resultado de una llamada así:

- Si falla la lectura de la caché o la adquisición del bloqueo, la excepción se propaga (un `500`) y el endpoint no se ejecuta. Cuando falla la adquisición del bloqueo, la solicitud intenta además liberarlo con su propio token, por si el backend lo adquirió antes del error; esto no puede liberar un bloqueo que tenga otra solicitud.
- Si falla el almacenamiento de la respuesta, el error se registra con su traceback y el cliente recibe igualmente la respuesta con `X-Idempotency-Status: new`. No se confirma si la respuesta se almacenó: puede que sí, y entonces los reintentos la reproducen. Si no se almacenó, con `on_cache_error='hold_lock'` (el valor por defecto) la solicitud intenta mantener su bloqueo hasta que expire `lock_ttl`, de modo que los reintentos en ese intervalo reciben `RequestInProgressException` (409); después de eso, o de inmediato con `'release_lock'`, que en su lugar intenta liberar el bloqueo, un reintento con la misma clave vuelve a ejecutar el endpoint. Mantener o liberar solo actúa sobre un bloqueo que esta solicitud todavía tenga.
- Una respuesta que de todos modos no se almacena en caché (su estado no está en `cache_status_codes`, o es una respuesta en streaming o de archivo) nunca se escribe en el backend, y el bloqueo se libera con normalidad. Lo mismo ocurre con un valor devuelto que no se puede serializar (p. ej., porque no supera la validación de `response_model`): su error se propaga como lo haría uno del propio endpoint.
- Si falla la renovación del bloqueo, el error se registra y la renovación se reintenta. Si falla la liberación del bloqueo, el error se registra y la respuesta se devuelve como de costumbre; un bloqueo que siga activo expira tras `lock_ttl`.
- Una solicitud espera como máximo 5 segundos a que se resuelva el bloqueo cuando termina (liberarlo o mantenerlo). Si se canceló mientras su endpoint se ejecutaba, antes espera como máximo 5 segundos a que se serialice y se almacene la respuesta del endpoint, es decir, como máximo 10 segundos en total una vez que el endpoint ha terminado, sin contar el tiempo que se ejecuta el propio endpoint. Después, la solicitud deja de esperar, aunque el backend no ceda ante la cancelación, y continúa como si el almacenamiento o la resolución del bloqueo hubieran fallado; un bloqueo que siga activo expira tras `lock_ttl`. Estos límites se cumplen mientras el bucle de eventos pueda ejecutar otro trabajo. El código que bloquea el bucle de eventos, como una clase de respuesta cuyo `render` tarda mucho, los retrasa: la solicitud no puede dejar de esperar antes de que ese código termine, así que la respuesta todavía puede almacenarse una vez agotado el tiempo, y el bloqueo se resuelve otro tanto más tarde. Dejar de esperar no deshace una escritura ya enviada: puede completarse más tarde, pero nunca sobrescribe una respuesta que otra solicitud haya almacenado. Una llamada de un backend síncrono como `RedisBackend` que para entonces no haya empezado ya no empieza, y una que haya empezado conserva su hilo de trabajo hasta que termina: sigue contando para los 40 hilos por bucle de eventos, así que, mientras haya tantas atascadas, las demás llamadas al backend, renovaciones del bloqueo incluidas, esperan a que quede un hilo libre.

### Registro

idemptx informa de lo que requiere atención, como `Lost idempotency lock ...`, una respuesta que no pudo almacenar o un `key_scope` que falló, mediante advertencias y errores del logger `idemptx` y de los loggers que cuelgan de él (`idemptx.decorator`, ...). Si su aplicación no configura el registro (logging), Python los imprime mediante su manejador de último recurso (last-resort handler): solo el mensaje, sin hora, nivel ni nombre del logger. La configuración de registro por defecto de uvicorn solo abarca los loggers propios de uvicorn. Una configuración mínima, que se ejecuta al iniciar su aplicación:

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🤝 Agrupar solicitudes concurrentes sin Idempotency-Key

### Qué hace y qué no hace

`@coalesce()` hace que las solicitudes `GET` y `HEAD` idénticas y concurrentes sin `Idempotency-Key` compartan una sola ejecución del endpoint: mientras una de ellas lo ejecuta, las demás con la misma clave esperan, y cada una recibe una copia de su respuesta, en lugar de volver a ejecutar el endpoint. Es útil para un endpoint lento o costoso de ejecutar, como un informe o una llamada a otro servicio, cuando muchos clientes piden lo mismo al mismo tiempo. Se activa expresamente, ruta por ruta.

- **No es idempotencia.** No se almacena nada en caché: una solicitud que llega una vez entregada la respuesta vuelve a ejecutar el endpoint. No puede impedir que una escritura, como un pago, ocurra dos veces; para eso, use `@idempotent`.
- **Funciona en la medida de lo posible (best effort).** Cuando una respuesta no se puede compartir, el endpoint lanza una excepción, se agota el `wait_timeout` de una solicitud o ya se están agrupando `max_in_flight` claves, la solicitud ejecuta el endpoint por su cuenta. `@coalesce` nunca responde con un error propio.
- **Las solicitudes se agrupan dentro de cada bucle de eventos**, es decir, por lo general, dentro de cada proceso de trabajo (worker): una solicitud que llega a otro proceso de trabajo ejecuta el endpoint allí. Con un `storage_backend` de Redis cuyo servidor ejecute scripts de Lua, también se agrupan entre procesos de trabajo y pods: consulte [Entre procesos de trabajo y pods](#entre-procesos-de-trabajo-y-pods).

Para ver cuánto ahorra, establezca el nivel del logger `idemptx.coalescing` en `DEBUG`: registra una línea por cada grupo de solicitudes con la misma clave (una solicitud a la que no se unió ninguna otra forma un grupo por sí sola), cuando el grupo se cierra, con el método, la plantilla de ruta de la ruta, cuántas solicitudes esperaron, cuántas recibieron la respuesta compartida y cuántas veces se inició el endpoint para el grupo (más de una si se canceló la solicitud que lo ejecutaba), pero nada de las propias solicitudes. Con un `storage_backend` de Redis, también indica cuántas veces el grupo intentó reservar su ejecución en Redis, haya llegado la reserva a Redis o no: no es el número de comandos enviados. La proporción de solicitudes que recibieron la respuesta compartida, entre las que podían agruparse, es lo que ahorró; vigile también la latencia p95 y p99.

### Ejemplo

```python
from fastapi import FastAPI, Request
from idemptx import coalesce

app = FastAPI()


@app.get('/reports/{report_id}')
@coalesce(ignore_headers=('traceparent', 'tracestate', 'x-request-id'))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

Las solicitudes concurrentes del mismo informe, con las mismas credenciales y los mismos encabezados salvo esos tres encabezados de trazas, ejecutan `build_report` una sola vez. Como con `@idempotent`, el endpoint necesita un parámetro anotado como `Request`, y puede ser `async def` o `def` normal.

### Qué solicitudes son iguales

Solo se agrupan las solicitudes `GET` y `HEAD`, y entre ellas no las que:

- tienen un encabezado `Idempotency-Key`, aunque esté vacío;
- tienen un encabezado `Range`, o uno condicional: `If-Match`, `If-None-Match`, `If-Modified-Since`, `If-Unmodified-Since` o `If-Range`;
- tienen un cuerpo de tamaño desconocido (`Transfer-Encoding`) o de más de 64 KiB, o cuyo cuerpo leyó una dependencia en streaming;
- cuyas dependencias cambiaron el `Response` temporal de FastAPI, p. ej., establecieron una cookie o un código de estado: cada solicitud tiene el suyo, que una respuesta compartida no llevaría (se registra una advertencia una vez por endpoint);
- llaman al endpoint fuera de su ruta.

Estas ejecutan el endpoint como lo harían sin el decorador. No se llama a `key_func` ni a `key_scope` para ellas, salvo cuando es el cuerpo lo que impide agrupar una solicitud: el cuerpo se lee después de llamar a ambas. Dos solicitudes que pueden agruparse son iguales cuando tienen la misma clave: el método (`GET` y `HEAD` se distinguen), el esquema, la ruta raíz, la ruta y la ruta sin procesar de la URL, la cadena de consulta sin procesar, todos los encabezados de la solicitud con sus valores en su orden, el ámbito que devuelve `key_scope` y el cuerpo, dentro de la misma aplicación y la misma ruta. Así, por defecto, las solicitudes con credenciales distintas (`Authorization`, `Cookie`, una clave de API, ...) nunca comparten una respuesta, ni tampoco las solicitudes que difieren en otros encabezados, como `User-Agent` o `Accept-Language`.

**`ignore_headers`** deja encabezados fuera de la clave, como los encabezados de trazas, que difieren en cada solicitud e impedirían agrupar dos solicitudes cualesquiera: `traceparent`, `tracestate`, `baggage`, `x-request-id`, `x-amzn-trace-id`, `cf-ray`, `x-cloud-trace-context`, `sentry-trace`. Deje fuera solo los encabezados de los que no dependen sus respuestas. `authorization`, `proxy-authorization`, `cookie`, `host` y `x-api-key` no se pueden dejar fuera (`ValueError` al aplicar el decorador).

**`key_scope`** recibe una función con el mismo contrato que `@idempotent(key_scope=...)`, descrito en [Aislar las claves por usuario o inquilino (`key_scope`)](#aislar-las-claves-por-usuario-o-inquilino-key_scope): las solicitudes con ámbitos distintos nunca comparten una respuesta. El ámbito divide las solicitudes; no las autoriza. Autentique y autorice en una dependencia, y haga que `key_scope` lea la identidad que esa dependencia verificó. Se llama una vez para cada solicitud que puede agruparse, después de `key_func`; una `HTTPException` que lance llega al cliente tal cual, y cualquier otra cosa que lance, o que devuelva y que no sea un ámbito válido, hace que la solicitud falle con un `500`, como con `@idempotent`. Con un ámbito, los encabezados siguen en la clave: los usuarios de un mismo inquilino cuyas credenciales difieren siguen sin compartir una respuesta.

**`key_func`** recibe una función de la `Request`, síncrona o asíncrona como `key_scope`, cuyo resultado sustituye en la clave a la cadena de consulta sin procesar, p. ej., los parámetros de consulta ordenados, sin parámetros de seguimiento como `utm_source`. Sustituye la consulta y nada más: el método, la ruta, los encabezados, el ámbito y el cuerpo siguen en la clave. Si devuelve `None`, la solicitud ejecuta el endpoint por su cuenta. Debe devolver una cadena que no esté en blanco y que ocupe como máximo 4096 bytes en UTF-8, o `None`; sus errores se tratan como los de `key_scope`. Si las credenciales viajan en la consulta (`?api_key=...`), el resultado debe conservarlas.

**`public=True`** declara que la respuesta no depende de quién la pide: de los encabezados, la clave solo contiene `Host`, `Accept`, `Accept-Encoding` y `Accept-Language`, de modo que las solicitudes de distintos usuarios y con credenciales distintas comparten la respuesta. Incluye dos protecciones: una respuesta `3xx`, cuyo `Location` puede diferir entre usuarios, y una respuesta con `Cache-Control: private` (se registra una advertencia una vez por endpoint) nunca se comparten. No se puede combinar con `key_scope`, ni con `ignore_headers` salvo que esté vacío (`TypeError`). Úselo solo para respuestas que son iguales para todos, como un catálogo público.

**Identidad que no está en los encabezados.** Un certificado de cliente (mTLS), la dirección del cliente, un encabezado de identidad que añade un proxy y que usted dejó fuera con `ignore_headers`, o un token en la consulta que `key_func` descarta: las solicitudes que solo difieren en eso tienen la misma clave y comparten una respuesta. Incluya esa identidad en el ámbito con `key_scope`. idemptx no puede conocer todas las formas en que una aplicación identifica a sus clientes. Las solicitudes anónimas que son iguales en todos los aspectos se agrupan, como se pretende.

### Qué respuestas se comparten

La solicitud que ejecuta el endpoint recibe su propia respuesta, como sin el decorador. Las demás reciben una copia de ella solo si supera todas las comprobaciones siguientes; de lo contrario, cada una de ellas ejecuta el endpoint por su cuenta, todas a la vez. Una respuesta solo se comprueba cuando hay solicitudes esperándola: una que nadie esperaba se envía tal cual, sin advertencia.

| Respuesta | Se comparte |
|---|---|
| Código de estado en `share_status_codes` (por defecto: `2xx` salvo `206`, y `5xx`) | Sí, si supera el resto |
| `1xx` o `206`, diga lo que diga `share_status_codes`; `3xx` con `public=True` | Nunca |
| `StreamingResponse`, `FileResponse` o una clase de respuesta que redefine `__call__` | No, con una advertencia |
| Un cuerpo que no es `bytes`, `bytearray` ni `memoryview` | No, con una advertencia |
| Una tarea `background` establecida en la propia respuesta | No, con una advertencia |
| `Set-Cookie` | No, con una advertencia |
| `Cache-Control: private` con `public=True` | No, con una advertencia |
| `Vary: *`, o un `Vary` que nombra más de 16 encabezados | No |
| Más de 64 líneas de encabezado | No |
| Un `Content-Length` repetido o no válido, o, para `GET`, uno que no es la longitud del cuerpo | No |
| Cuerpo y encabezados de más de `max_response_bytes` (por defecto: 256 KiB) | No |
| Una excepción, `HTTPException` incluida | Nunca |

Se registra una advertencia una vez por endpoint y motivo. `Vary` y `Content-Length` solo se comprueban si la respuesta los tiene; un `Content-Length` de más de 18 dígitos se considera no válido. Una clase de respuesta que solo redefine `render` sí se comparte. Cada solicitud recibe un `Response` propio con el mismo código de estado, los mismos encabezados y el mismo cuerpo, de modo que el middleware trata cada respuesta como de costumbre; una respuesta a `HEAD` conserva su `Content-Length`. Las tareas en segundo plano que el endpoint añade mediante un `BackgroundTasks` inyectado se ejecutan una vez, con la ejecución del endpoint; las que añaden las propias dependencias de cada solicitud se ejecutan para esa solicitud. Si la respuesta tiene un encabezado `Vary` que nombra encabezados que quedaron fuera de la clave (con `ignore_headers` o `public=True`), una solicitud cuyos valores de esos encabezados difieren de los de la solicitud que ejecutó el endpoint no la recibe, y ejecuta el endpoint por su cuenta.

Una excepción nunca se comparte: cada solicitud que esperaba ejecuta el endpoint por su cuenta, y recibe su propia excepción si vuelve a fallar. Para evitar que cada solicitud en espera llame a un servicio upstream que está fallando, capture su error en el endpoint y devuelva usted mismo la respuesta de error: un `503` se comparte por defecto.

```python
@app.get('/rates')
@coalesce()
async def rates(request: Request) -> Response:
    try:
        return JSONResponse(await fetch_rates())
    except UpstreamUnavailable:
        return JSONResponse({'detail': 'Rates are unavailable'}, status_code=503)
```

### Espera, plazos y cancelación

- **`wait_timeout`** (por defecto `None`, sin límite) es cuánto tiempo espera cada solicitud la respuesta de otra, contado desde que se une a las solicitudes con su clave. Cada solicitud tiene su propio plazo. Una solicitud cuyo plazo vence ejecuta el endpoint por su cuenta, y su respuesta no va a ninguna otra. Quedarse sin tiempo no produce ningún error propio, como un `503`: la solicitud recibe lo que devuelve su propia ejecución. El plazo solo limita la espera: nunca detiene un endpoint que se está ejecutando. Se comprueba de nuevo cuando se entrega la respuesta, de modo que una solicitud cuyo plazo venció justo antes ejecuta el endpoint por su cuenta en lugar de recibirla.
- **La solicitud que ejecuta el endpoint puede ser cancelada**, por el servidor o por un ámbito de cancelación de anyio (un middleware de tiempo de espera, o `BaseHTTPMiddleware` cuando deja de esperar a `call_next`). Un endpoint `async def` se interrumpe entonces como sin el decorador, y la siguiente solicitud en espera lo ejecuta, con sus propias dependencias. Esto ocurre como máximo tres veces una vez que el endpoint ha empezado, de modo que el endpoint se ejecuta como máximo cuatro veces para un grupo de solicitudes; después, cada solicitud que siga esperando lo ejecuta por su cuenta y, con un `storage_backend` de Redis, la ejecución se libera, para que los procesos cuyas solicitudes la esperaban la vuelvan a reservar. Una solicitud cancelada antes de que empezara el endpoint cede su lugar sin que cuente.
- **Un endpoint `def` normal** no se puede interrumpir en su hilo de trabajo: una solicitud cancelada una vez que el hilo ha empezado espera a que el endpoint retorne, entrega su respuesta a las solicitudes que la esperan (en un máximo de 5 segundos; pasado ese tiempo, estas ejecutan el endpoint por su cuenta) y solo entonces termina. Con un `storage_backend` de Redis, la respuesta va solo a las solicitudes de su proceso de trabajo: véase *Cuando Redis falla o es lento*. Una solicitud cuyo plazo vence mientras espera un hilo de trabajo, antes de que empezara el endpoint, no lo inicia: cede la ejecución y ejecuta el endpoint por su cuenta.
- **`max_in_flight`** (por defecto `1024`, por endpoint y bucle de eventos) es cuántas claves distintas pueden agruparse a la vez, incluido un grupo de solicitudes que todavía está entregando su respuesta. Una solicitud con otra clave ejecuta entonces el endpoint por su cuenta; las solicitudes con una clave que ya se está agrupando siempre esperan. No limita cuántas solicitudes esperan por una misma clave.

### Con `@idempotent`

Para reproducir los reintentos que tienen una `Idempotency-Key` y agrupar las solicitudes concurrentes que no la tienen, apile los dos en este orden, y solo en este: la ruta, después `@idempotent(..., required=False)`, después `@coalesce(...)` y, por último, un endpoint `async def`.

```python
async def tenant_scope(request: Request) -> str:
    return f'tenant-v1:{request.state.tenant_id}'


@app.get('/orders')
@idempotent(storage_backend=redis_backend, required=False, key_scope=tenant_scope)
@coalesce(key_scope=tenant_scope)
async def orders(request: Request) -> list[Order]:
    return await list_orders(request.state.tenant_id)
```

- A una solicitud con una `Idempotency-Key` solo se le aplica `@idempotent`, exactamente como sin `@coalesce`: el bloqueo, la caché, `key_scope` y las respuestas `409` y `422`. A una solicitud sin ella solo se le aplica `@coalesce`, sin ninguna operación de bloqueo ni de caché. Para cada solicitud se llama como máximo a una de las dos funciones `key_scope`.
- Con `required=True`, toda solicitud sin clave recibe un `400`, así que `@coalesce` nunca agrupa ninguna: se registra una advertencia al aplicar los decoradores.
- Un encabezado `Idempotency-Key` vacío cuenta como ausencia de clave para `@idempotent` y como clave para `@coalesce`: con `required=True`, la solicitud recibe un `400`; con `required=False`, ni se almacena en caché ni se agrupa.
- `@coalesce` encima de `@idempotent`, otro decorador entre ambos o un endpoint `def` normal debajo de los dos lanzan `TypeError` al aplicarse. Un decorador entre ambos se detecta si su envoltorio nombra la función que envuelve como `__wrapped__`, como hace `functools.wraps`; uno que no lo hace no se puede detectar, y tampoco se admite. En un método, aplique los dos decoradores en la clase, o los dos al método ya enlazado (`obj.method`): `@idempotent` aplicado a un método enlazado desde `@coalesce` también lanza `TypeError`, porque llamaría al endpoint sin el objeto al que está enlazado el método.

### Frescura y alcance

| Caso | Qué recibe una solicitud |
|---|---|
| Dentro de un bucle de eventos | Nunca una respuesta que se entregó antes de que llegara la solicitud |
| Entre procesos, mientras Redis funciona | Lo mismo, salvo que los datos de Redis retrocedan en el tiempo (véase más abajo) |
| Entre procesos, cuando Redis falla | Lo mismo dentro de cada proceso de trabajo; entre procesos de trabajo, como sin Redis |
| En un Redis que no ejecuta scripts de Lua | Lo mismo dentro de cada proceso de trabajo; entre procesos de trabajo, como sin Redis |
| Una escritura mientras se ejecuta una lectura idéntica | La respuesta de esa lectura, que puede haber leído antes de la escritura |

Un grupo de solicitudes se cierra cuando se entrega la respuesta de su ejecución: una solicitud que llega a partir de entonces inicia una ejecución nueva. Así, una respuesta tiene como máximo la antigüedad de una ejecución del endpoint. Una solicitud que llega mientras se ejecuta una idéntica recibe la respuesta de esa, aunque entretanto haya habido una escritura: eso es lo que significa agrupar. Para leer lo que un cliente acaba de escribir, envíe una solicitud que no se agrupe, p. ej., haciendo que `key_func` devuelva `None` para ella.

Sin un `storage_backend` de Redis, o con uno cuyo servidor no ejecuta scripts de Lua, las solicitudes se agrupan por bucle de eventos. Con varios procesos de trabajo, cada uno ejecuta el endpoint una vez por cada grupo de solicitudes concurrentes que le llega.

Con uno que los ejecute, un grupo de solicitudes repartido entre varios procesos se cierra en Redis, en un solo script, antes de que cualquiera de ellas reciba la respuesta: una solicitud que llega a partir de entonces, en cualquier proceso, inicia una ejecución nueva. La ejecución publica su respuesta en Redis solo una vez cerrada, después de entregarla, durante 2 segundos, y solo si solicitudes de otros procesos se unieron a ella antes de que se cerrara: solo esas la reciben. Si cerrar la ejecución falla, o tarda más de 100 ms en total (contando cada uno de sus viajes de ida y vuelta, dos más cuando Redis ha perdido el script), la respuesta se entrega igualmente y no se publica nada: las solicitudes de otros procesos que esperaban la ejecución, y una solicitud que se une a ella en Redis antes de que Redis sepa que se cerró, pasan a una ejecución nueva. Esto se cumple mientras Redis conserve sus datos: si su estado retrocede en el tiempo, porque se atrasó su reloj mientras perdía el contador de ejecuciones de un grupo, porque se restauró desde una instantánea (snapshot) más antigua o porque una conmutación por error perdió escrituras que ya había confirmado, una ejecución que ya se entregó puede volver a iniciarse en Redis, y una solicitud que se une a ella recibe esa respuesta. Evite que el reloj del servidor Redis salte hacia atrás (haga que NTP lo ajuste gradualmente, con *slew*) y no restaure desde una instantánea antigua el Redis que usa la agrupación. Mientras Redis falla, cada proceso de trabajo agrupa solo sus propias solicitudes, y dos procesos de trabajo pueden ejecutar cada uno el endpoint para el mismo grupo de solicitudes.

### Limitaciones de la agrupación

- **Las solicitudes en espera conservan sus dependencias.** FastAPI resuelve las dependencias de un endpoint antes de que se ejecute el decorador, así que cada solicitud en espera retiene lo que abrieron sus dependencias con `yield`, como una conexión a la base de datos, hasta que termina, y lo sigue reteniendo si ejecuta el endpoint por su cuenta una vez vencido su plazo. Muchas solicitudes en espera pueden agotar un pool de conexiones. Si el endpoint toma una conexión de ese pool además de la que retiene su propia dependencia, puede quedarse esperando una que retienen las solicitudes en espera mientras estas lo esperan a él: nada avanza hasta que vence el tiempo de espera del pool o un `wait_timeout`. Limite cuántas solicitudes llegan a la vez al proceso de trabajo, establezca `wait_timeout` o tome la conexión en el endpoint en lugar de en una dependencia.
- **Dependencias que cambian la respuesta.** Una solicitud cuyas dependencias establecen un código de estado, un encabezado o una cookie en el `Response` temporal de FastAPI no se agrupa.
- **Las respuestas en streaming y de archivo** nunca se comparten.
- **Las solicitudes con `Range` y las condicionales** nunca se agrupan.
- **Cuerpos de las solicitudes.** Los 64 KiB solo deciden si una solicitud puede agruparse; no limitan la memoria. El cuerpo de una solicitud sin `Content-Length` (por HTTP/2, por ejemplo) se lee entero en memoria con `request.body()` antes de conocerse su tamaño. Limite el tamaño de los cuerpos de las solicitudes donde estas entran, en un proxy en el que confíe.
- **Varios procesos de trabajo.** Sin un `storage_backend` de Redis, cada proceso de trabajo agrupa solo sus propias solicitudes: con N procesos de trabajo, el endpoint puede ejecutarse N veces para una misma ráfaga de solicitudes idénticas.

### Entre procesos de trabajo y pods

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

Con un `RedisBackend` o un `AsyncRedisBackend` como `storage_backend`, las solicitudes también se agrupan entre los procesos de trabajo y los pods que usan la misma base de datos de Redis, el mismo `prefix` del backend, el mismo `namespace` y la misma ruta. La solicitud que ejecuta el endpoint cierra la ejecución en Redis, para que ninguna otra solicitud se una a ella, entrega su respuesta y después la publica en Redis, y cada proceso cuyas solicitudes se unieron a la ejecución antes de que se cerrara se la entrega, después de comprobarla con su propia configuración, igual que comprueba una respuesta propia. Una respuesta que no se puede compartir, o una excepción, llega a los demás procesos como una señal para que ejecuten el endpoint por su cuenta. `namespace` es obligatorio con `storage_backend` y solo se admite con él. Un `InMemoryBackend` agrupa solo dentro de cada bucle de eventos, como sin `storage_backend`.

**Scripts de Lua.** Cada paso en Redis es un script de Lua, que Redis ejecuta sin ningún otro comando en medio: la agrupación entre procesos no tiene otra forma de usar Redis. Un servidor que responde que no conoce `EVALSHA` o `SCRIPT` (uno en el que se renombraron o desactivaron) no ejecuta ninguno: se registra una advertencia una sola vez para el objeto del backend, que a partir de entonces agrupa sus solicitudes solo dentro de cada proceso de trabajo, como sin Redis, mientras se siga usando; un objeto del backend nuevo, como el de un proceso que arranca, vuelve a intentarlo. Un permiso que la ACL rechaza (`NOPERM`), o cualquier otro error, es un fallo como cualquier otro (véase más abajo), y nunca se toma por un servidor sin scripts. El bloqueo de `@idempotent` averigua por su cuenta si el mismo backend ejecuta scripts, y ninguna de las dos conclusiones cambia la otra.

**Qué poner en `namespace`.** idemptx distingue las rutas por su ruta tal como se declaró (`/{x:int}` y `/{x:str}` son dos rutas), el módulo y el nombre calificado (qualified name) del endpoint, y el modelo de respuesta (uno genérico, como `Page[Item]` con Pydantic 2, por su modelo y el módulo y el nombre de cada argumento) y la configuración de la ruta. No ve el resto de lo que hace que dos respuestas difieran: la aplicación lógica, su fuente de datos, la región y el entorno del despliegue, la versión del formato de respuesta. Ponga todo eso en `namespace` (como máximo 1024 bytes en UTF-8; entra en las claves de Redis como hash), y cámbielo cuando los procesos antiguos y nuevos de un despliegue gradual (rolling deploy) no deban compartir respuestas. Dos aplicaciones que una misma fábrica crea con las mismas rutas necesitan cada una su propio espacio de nombres (namespace) si leen datos distintos:

```python
def create_app(region: str) -> FastAPI:
    app = FastAPI()

    @app.get('/products')
    @coalesce(storage_backend=redis_backend, namespace=f'catalog/{region}/prod/v3')
    async def products(request: Request) -> list[Product]:
        return await list_products(region)

    return app
```

idemptx codifica un modelo de respuesta solo a partir de lo que sabe que es igual en todos los procesos: una clase, por su módulo y su nombre calificado, siempre que ese módulo tenga esa misma clase bajo ese nombre (véase más abajo); `None`, `Any`, `Union` y `Literal`; los alias genéricos (generic alias) como `list[Item]` o `Item | None`, y los modelos genéricos de Pydantic 2, por sus partes; y `Annotated` cuyos metadatos (metadata) puede codificar: `None`, booleanos, enteros y cadenas, y listas, tuplas, conjuntos y diccionarios de ellos; las restricciones `Gt`, `Ge`, `Lt`, `Le`, `Interval`, `MultipleOf`, `MinLen`, `MaxLen` y `Len` de `annotated_types` con tales valores; y el `Field` de pydantic cuyos argumentos son tales valores y cuyas restricciones están entre `gt`, `ge`, `lt`, `le`, `multiple_of`, `min_length` y `max_length` (con Pydantic 2, otras restricciones, como `pattern` o `strict`, no se codifican, ni tampoco un número de coma flotante, una función o un `AliasPath`). Una ruta cuyo modelo de respuesta o configuración no puede codificar así se agrupa solo dentro de cada bucle de eventos, y se registra una advertencia una vez: por ejemplo, una cuyo modelo de respuesta es una clase definida dentro de una función, un alias de tipo (`TypeAliasType`, o `type Items = ...`), una variable de tipo, una referencia por nombre (forward reference) o un modelo genérico de Pydantic 1, o que lleva otros metadatos en `Annotated`, como un serializador o un validador.

Una clase se encuentra por lo que tiene su módulo, no por cómo se creó. Se encuentra una definida en el nivel superior de un módulo, y también una que `create_model` de pydantic creó, si el módulo la tiene bajo el nombre con el que se creó: `Page = create_model('Page', ...)`, o `Page = make()` cuando la función `make` devuelve `create_model('Page', ...)` (con Pydantic 1, pase `__module__=__name__`; si no, sus clases indican `pydantic.main` como su módulo). Una que el módulo tiene bajo otro nombre, como `Rows = create_model('Page', ...)` o `Rows = make()`, no se encuentra, ni tampoco una clase que una sentencia `class` define en el cuerpo de una función (su nombre cualificado contiene `<locals>`), aunque la función la haya devuelto y el módulo la tenga bajo su nombre: su ruta se agrupa solo dentro de cada bucle de eventos. idemptx lo vuelve a comprobar en cada solicitud y antes de cada reserva en Redis: desde el momento en que el módulo tiene otra clase bajo ese nombre, o ninguna, las solicitudes de la ruta se agrupan solo dentro de cada bucle de eventos, y nunca se unen a un grupo de solicitudes que espera una ejecución de otro proceso. Lo que no puede comprobar es que un nombre designe la misma clase en todos los procesos: cada proceso que participa en una ejecución, desde su reserva hasta la entrega de la última respuesta, debe tener la misma clase bajo ese nombre. Para cambiar la clase que hay detrás de un nombre mientras otros procesos siguen ejecutando la anterior, como en un despliegue gradual (rolling deploy), cambie también `namespace` (véase más arriba).

|  | `@idempotent` | `@coalesce` con Redis |
|---|---|---|
| Propósito | Una ejecución por clave, reproducida en sus reintentos | Una ejecución compartida por solicitudes idénticas y concurrentes |
| Si Redis falla | La solicitud recibe un `500` | Se agrupa dentro de cada proceso de trabajo, sin error |
| Si Redis es lento | La solicitud lo espera | Hasta 100 ms por operación; después, como un fallo |
| Qué guarda Redis | La respuesta (`key_ttl`) y un bloqueo | Una reserva (3 s, renovada), un contador, la respuesta (2 s) |
| Qué promete | Ninguna segunda ejecución para una clave mientras Redis funciona | En la medida de lo posible (véase *Frescura y alcance*) |

**Cuando Redis falla o es lento.** La agrupación es fail-open: un error de Redis, o una operación que tarda más de 100 ms, nunca hace fallar una solicitud, y la solicitud se agrupa en cambio dentro de su proceso de trabajo. Cada operación tiene sus propios 100 ms, para todos sus viajes de ida y vuelta: una reserva, una consulta, el paso que cierra una ejecución antes de que se entregue su respuesta y, en segundo plano una vez entregada, la publicación de esa respuesta o la liberación de la ejecución. Aquí hay que distinguir tres cosas. Los 100 ms son lo que la solicitud espera a la operación, a la que después renuncia. Una vez que renunció a ella, o una vez que se detuvo el trabajo al que pertenece la operación, idemptx no envía ningún comando nuevo para ella, como el `SCRIPT LOAD` y el segundo `EVALSHA` que siguen a una respuesta `NOSCRIPT`. Una vez que idemptx ve que una solicitud se canceló, no inicia ningún comando de Redis para ella desde entonces, salvo la liberación de una ejecución que reservó, o la publicación de la respuesta de una ejecución cuyo paso de cierre ya había enviado, y deja de renovar la reserva de una ejecución que ninguna otra solicitud de su grupo puede tomar: sigue esperando, dentro de esos 100 ms, la respuesta a un comando que envió, y la aplica, de modo que una ejecución que su reserva inició pasa a otra solicitud de su grupo, o se libera. Una cancelación que llega mientras idemptx mismo espera, a Redis, al hilo de trabajo de un endpoint `def` normal, o a cerrar o pasar una ejecución, se ve antes de que la solicitud siga: desde entonces no se inicia ninguna reserva, consulta ni paso de cierre, ni el `SCRIPT LOAD` y el segundo `EVALSHA` que siguen a una respuesta `NOSCRIPT`, le haya llegado ya la cancelación a la solicitud o no. La reserva de una ejecución se renueva aparte, en una tarea propia, que se detiene una vez que idemptx ve la cancelación, no en el momento en que se cancela la solicitud: una renovación, o el `SCRIPT LOAD` que necesita, que esta tarea inicie entretanto puede aún llegar a Redis y renovar la reserva, que la solicitud libera o cierra después como lo habría hecho; los procesos cuyas solicitudes esperan la ejecución la vuelven a reservar, u obtienen su respuesta. Un endpoint `async def` se ejecuta en la propia tarea (task) de la solicitud: una cancelación entra en el código del endpoint, e idemptx solo la ve una vez que sale del endpoint; hasta entonces, el endpoint sigue ejecutándose, por ejemplo una limpieza en un bloque `finally`, y su reserva se renueva como de costumbre. Dos casos se dejan tal como están: un endpoint que cancela su propia tarea y después retorna normalmente, cuya ejecución puede aún cerrarse y publicarse, y un endpoint que captura la cancelación y lanza otra excepción, como una `HTTPException`, que es todo lo que idemptx ve, y que trata como cualquier excepción del endpoint (una cancelación de un ámbito de cancelación de anyio que aún está pendiente se toma antes de cerrar la ejecución). Un endpoint `def` normal que estaba ejecutando una solicitud cancelada sigue hasta el final, y su respuesta sigue yendo a las solicitudes de su grupo en su proceso de trabajo, pero no a otros procesos: su ejecución no se cierra ni se publica, su reserva ya no se renueva, y se libera una vez que el endpoint retornó, si no ha expirado antes. Los procesos cuyas solicitudes la esperaban la vuelven a reservar en cuanto expira o se libera, lo que ocurra primero: otro proceso de trabajo puede entonces ejecutar el endpoint mientras la solicitud cancelada aún lo está ejecutando. Un comando que ya se entregó a redis-py es del cliente: sale por una conexión del pool del cliente, puede volver a enviarse según indique la configuración `retry` del cliente y puede llegar a Redis después de que la solicitud renunciara a él, algo que los scripts tienen en cuenta (una reserva que llega tarde inicia una ejecución nueva, nunca una que ya se cerró, y una escritura de un propietario cuya ejecución terminó no cambia nada). Una reserva o una consulta que falla o tarda demasiado abre un disyuntor (circuit breaker), que mantiene las nuevas reservas y consultas fuera de Redis durante 5 segundos (se registra una advertencia al abrirse y un mensaje de nivel info al volver a cerrarse), y luego deja pasar una para sondear Redis. Lo que una ejecución envía para renovar, cerrar, publicar o liberar su reserva nunca lo abre, y sigue llegando a Redis mientras está abierto, para que los procesos que esperan la ejecución dejen de esperar. Un proceso que muere mientras ejecuta el endpoint deja de renovar su reserva, que renueva cada segundo: 3 segundos después de la última renovación que llega a Redis, que puede ser una que aún estaba en camino cuando el proceso murió, la reserva expira, y un proceso cuyas solicitudes esperaban reserva la ejecución y ejecuta el endpoint. Un grupo de solicitudes intenta reservar una ejecución en Redis 3 veces como máximo; después, ejecuta el endpoint dentro de su proceso de trabajo.

**El cliente.** Configure `socket_timeout` en el cliente de un `RedisBackend` síncrono: una llamada a un Redis que deja de responder ocupa uno de los 40 hilos de trabajo por bucle de eventos hasta que agota su tiempo de espera, y se registra una advertencia cuando el decorador se aplica a un cliente sin él. El backend puede ser el de `@idempotent`, cuyo pool de conexiones comparte entonces la agrupación; las claves de ambos se mantienen separadas (`coalesce:` después del `prefix`). Con un `BlockingConnectionPool`, las consultas de la agrupación y las renovaciones de bloqueo de `@idempotent` esperan entonces las mismas conexiones: dé a la agrupación un backend sobre un cliente propio.

**Cuándo compensa.** Una solicitud a la que nadie más se une cuesta dos viajes de ida y vuelta a Redis (una reserva y el paso que cierra la ejecución, que espera antes de recibir su respuesta), y uno más cada segundo mientras se ejecuta su endpoint; una ejecución a la que se unieron otros procesos cuesta uno más, la publicación de su respuesta, que las solicitudes de su propio proceso no esperan, pero las de los otros procesos sí: la reciben en su primera consulta posterior; dos más por cada script que Redis tenga que volver a cargar, después de un reinicio o de un `SCRIPT FLUSH`. Una solicitud que espera una ejecución en otro proceso consulta cada 10 ms durante medio segundo, luego cada 50 ms hasta los 5 segundos y después cada 100 ms. Un endpoint que tarda 50 a 100 ms o más es el punto de partida para medir, no un umbral: compare la latencia con y sin la agrupación, y la proporción de solicitudes que recibieron la respuesta compartida en el registro de nivel `DEBUG`.

**Un pod lento retrasa a los demás.** Las solicitudes que se unen a una ejecución en otro pod esperan a ese pod. Dé al endpoint plazos propios para lo que llama, ya que uno que nunca retorna mantiene viva su reserva y a los demás procesos esperando, y configure `wait_timeout`.

**Redis.** La agrupación necesita Redis 7 u 8, y uno que ejecute scripts de Lua: el script de reserva lee `TIME` antes de escribir, algo que Redis replica como los efectos del script desde Redis 7. *Compatibilidad con Redis* enumera los permisos que necesita. Para cada grupo de solicitudes, Redis guarda unas pocas claves de vida corta: la reserva de la ejecución (hasta 3 segundos, renovada mientras se ejecuta), un contador de ejecuciones (5 segundos después de su última escritura) y, una vez cerrada una ejecución a la que se unieron otros procesos, una marca que su respuesta sustituye (hasta 3 segundos) y después la respuesta, alrededor de un tercio más grande que su cuerpo y sus encabezados, durante 2 segundos. Planifique la memoria para las respuestas más grandes de sus rutas que puedan estar en curso a la vez, y configure alertas de desalojo como para `@idempotent`.

Si le conviene más agrupar en el borde (edge), los proxies y las CDN también lo ofrecen, como `proxy_cache_lock` en nginx.

---

## 🔀 Backend asíncrono de Redis

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Compatibilidad con Redis

| Compatible | Probado en CI |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, la última 5.x, 6.x y 7.x, y la versión más reciente que permite el rango |
| Servidor Redis 7.x, 8.x | `redis:7-alpine` y `redis:8-alpine`, en modo independiente (standalone) |
| Backends | `RedisBackend` (síncrono) y `AsyncRedisBackend` (`redis.asyncio`) |
| Configuración del cliente | RESP2 y RESP3 (`protocol=2` / `3`), `decode_responses` activado o desactivado |

idemptx usa el cliente que usted le pasa tal como está: nunca cambia su protocolo, sus reintentos, sus tiempos de espera ni su pool. Lo que sigue explica qué significan esos ajustes para idemptx.

- **Por qué 4.5.5**: idemptx cancela comandos de Redis en curso durante el funcionamiento normal, p. ej., una renovación del bloqueo que todavía espera su respuesta cuando termina la solicitud. En versiones anteriores de redis-py, cancelar un comando asíncrono puede hacer que un comando posterior en la misma conexión lea su respuesta, de modo que una solicitud recibe la respuesta en caché de otra solicitud (4.2.0 a 4.4.3 y 4.5.0 a 4.5.3, [CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) y [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)), o dejar la conexión inutilizable (4.4.4 y 4.5.4, con el mecanismo alternativo `WATCH`/`MULTI` del bloqueo que se describe más abajo).
- **Scripts de Lua**: las operaciones de bloqueo se ejecutan como scripts de Lua (`EVALSHA`, y `SCRIPT LOAD` cuando el servidor responde `NOSCRIPT`, p. ej., después de `SCRIPT FLUSH` o de un reinicio). Solo un servidor que no conozca en absoluto estos comandos recurre al mecanismo alternativo, y solo para el bloqueo: se registra una advertencia una sola vez y, en su lugar, se ejecutan transacciones `WATCH`/`MULTI`/`EXEC` equivalentes. Una ACL que los deniegue (`NOPERM`) no se sortea: la operación lanza una excepción. *Permisos de ACL*, más abajo, enumera lo que necesita un usuario de Redis. `@coalesce` no tiene mecanismo alternativo: consulte su punto más abajo.

  El mecanismo alternativo envía las lecturas y los comandos de cada transacción por la conexión por la que se envió su `WATCH`, o no los envía. Si esa conexión tiene que volver a conectarse entretanto (p. ej., cuando la aplicación llamó a `disconnect()` en el pool de conexiones del cliente), idemptx lo rechaza, de modo que nada de lo que rechazó se envía por una conexión nueva, y vuelve a empezar la operación desde el `WATCH`. También vuelve a empezarla cuando la conexión falla durante la transacción (un error de conexión o un tiempo de espera agotado, por los que redis-py lanza `WatchError` mientras se vigila). Estos problemas de conexión cuentan juntos, tres reinicios como máximo: el cuarto hace que la operación lance `redis.ConnectionError`, un fallo del almacenamiento (véase *Fallos del almacenamiento*). Una clave vigilada que cambió, o un `WatchError` que lanzó un callback de respuesta de la aplicación, no cuenta: vuelve a empezar la operación tantas veces como ocurra, como antes. Ese `redis.ConnectionError` no significa que no se haya escrito nada: cada `MULTI` ... `EXEC` enviado antes puede haberse ejecutado, bajo su propio `WATCH` y por la conexión de ese `WATCH`, y haberse perdido solo su respuesta (hasta cuatro, uno por `WATCH`, cuando se pierden todas las respuestas), así que el resultado es desconocido.

  Mientras dura una transacción, idemptx asigna `connect`, `connect_check_health` y `retry` en el objeto de su conexión: la conexión rechaza volver a conectarse, y la política de reintentos del cliente no interviene, de modo que redis-py no vuelve a enviar por su cuenta ningún comando de la transacción (desde redis-py 5.0.2, un cliente que reintenta ante `WatchError`, o ante cualquier excepción, vuelve a enviar `MULTI` ... `EXEC` sin el `WATCH` una vez que `EXEC` encontró que una clave vigilada cambió). Esto también cambia qué errores convierte redis-py en un `WatchError` durante la transacción: un error de conexión o un tiempo de espera agotado mientras se vigila, sean cuales sean los errores que enumere la política del cliente, de modo que una respuesta perdida en ese momento es un problema de conexión, que hace que la operación vuelva a empezar, incluso cuando el cliente solo reintenta ante `TimeoutError`, por ejemplo. Cómo salen los demás errores depende de redis-py: un `ValueError` que lanza un callback de respuesta de la aplicación una vez ejecutado `MULTI` ... `EXEC` sale una sola vez, y la transacción tuvo efecto una sola vez. El resto queda en manos de redis-py: los comandos que preparan una conexión nueva, los de los callbacks de conexión de la aplicación, el `UNWATCH` que termina la transacción y la política de reintentos del cliente una vez que la conexión vuelve al pool. Una `connection_class` propia debe conectarse solo a través de `connect` y `connect_check_health`, como hacen las conexiones de redis-py, y permitir que estos y `retry` se asignen en sus objetos. Si no se pueden asignar, la operación lanza `TypeError` antes de enviar nada de la transacción; para entonces, una solicitud puede tener ya su bloqueo (obtenido con `SET NX`, que no necesita transacción) y fallar al confirmarlo o liberarlo, y el bloqueo se mantiene entonces hasta que termine su `lock_ttl`, como en cualquier fallo del almacenamiento.

  No se admite cambiar la política de reintentos del cliente durante una transacción: llame a `set_retry()` en el cliente cuando no haya ninguna operación de bloqueo en curso. `set_retry()` asigna la política también a las conexiones en uso, de modo que, si se llama durante una transacción, se aplica al resto de ella y se mantiene cuando termina. Cada rechazo sigue contando, aunque la nueva política lo convierta en un `WatchError`, y entonces también puede contar una clave vigilada que cambió: la nueva política puede encontrarse con varios rechazos antes de devolver el control, y cada uno cuenta, de modo que la operación puede rendirse antes. En cambio, un fallo de la conexión (un error de conexión o un tiempo de espera agotado) durante la transacción en la que cambió la política puede no contar, de modo que la operación puede volver a empezar más de tres veces: el límite de tres reinicios solo se cumple mientras la configuración del cliente no cambie. Una nueva política que reintenta sin fin ante cualquier excepción puede dejar la operación atrapada en los reintentos del propio cliente, fuera del alcance de idemptx, como hace ese ajuste con cualquier comando.
- **Permisos de ACL**: idemptx solo usa claves que empiezan por su `prefix` (`idempotency:` por defecto). Ejecuta `GET`, `SET`, `DEL`, `PEXPIRE` y `EXISTS`, algunos de ellos dentro de sus scripts de Lua (Redis también comprueba los comandos que ejecuta un script frente a los permisos del usuario), y `EVALSHA` y `SCRIPT LOAD` para ejecutar los scripts. Un usuario de Redis para idemptx necesita estos permisos y ningún otro (con su propia contraseña y su `prefix` en el patrón de claves):

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  En un servidor sin scripts de Lua, el mecanismo alternativo del bloqueo ejecuta `WATCH`, `MULTI`, `EXEC` y `UNWATCH` en lugar de los scripts, por lo que necesita `+watch +multi +exec +unwatch` en lugar de `+evalsha +script|load`. Estos son los comandos del propio idemptx. Para conectarse, redis-py no necesita ningún otro permiso (`AUTH` y `HELLO` no necesitan ninguno). redis-py 5 y posteriores también envían `CLIENT SETINFO`, y lo ignoran si se rechaza; Redis registra entonces el rechazo en `ACL LOG`, lo que `+client|setinfo` evita. Un cliente creado con una base de datos distinta de la 0, un `client_name` o un `health_check_interval` necesita además `+select`, `+client|setname` o `+ping`, respectivamente. Cualquier otra cosa que su aplicación haga con el mismo cliente necesita sus propios permisos.

  La falta de un permiso no siempre se manifiesta como una respuesta de error. Sin `EVALSHA` (o sin `SCRIPT LOAD`, cuando el servidor no tiene scripts cargados, p. ej., tras un reinicio), una solicitud adquiere el bloqueo pero no puede renovarlo ni liberarlo: falla con un `500` antes de que se ejecute el endpoint, los reintentos con la misma clave obtienen `409` hasta que expira `lock_ttl`, y después `500` de nuevo. Sin `DEL`, las respuestas se almacenan y se reproducen como de costumbre, pero almacenar cada una registra un error (`Could not confirm storing the response ...`) y su bloqueo permanece hasta que expira `lock_ttl`.
- **Servidores y proxies sin `HELLO`**: redis-py 8 usa RESP3 por defecto, que abre cada conexión con `HELLO`. Redis anterior a la 6 y algunos proxies y servicios compatibles con Redis no lo admiten: redis-py 8.2 vuelve entonces a RESP2 con una advertencia, pero 8.0 y 8.1 fallan con `unknown command 'HELLO'`, y 8.1 es lo que pip instala en Python 3.10 (8.2 necesita Python 3.11). Para un servidor así, cree el cliente con `protocol=2`: `redis.Redis(host='localhost', port=6379, protocol=2)` (redis-py 5+).
- **Límite de conexiones de redis-py 8**: un cliente de redis-py 8 abre como máximo 100 conexiones (`max_connections`; las versiones anteriores no tienen límite), y un comando que necesite una más falla de inmediato con `MaxConnectionsError`, un fallo de almacenamiento para idemptx (véase *Fallos del almacenamiento*). `AsyncRedisBackend` no limita cuántas solicitudes usan el cliente al mismo tiempo (`RedisBackend` ejecuta sus llamadas en, como máximo, 40 hilos de trabajo por bucle de eventos). Si puede haber más de 100 comandos en curso en un mismo cliente, incluidos los de su propia aplicación, aumente `max_connections` o use un `BlockingConnectionPool` para que los comandos adicionales esperen una conexión, con un `timeout` para que no esperen indefinidamente:

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

- **Los reintentos y los tiempos de espera** dependen de la versión de redis-py y de cómo se cree el cliente (tanto síncrono como asíncrono; los tiempos de espera son `socket_connect_timeout` y `socket_timeout`):

  | redis-py | Reintentos, `Redis(...)` | Reintentos, `Redis.from_url(...)` | Tiempo de espera de conexión y de lectura |
  |---|---|---|---|
  | 4.5.5–5.x | ninguno (1 con `retry_on_timeout=True`) | ninguno | ninguno (espera indefinidamente) |
  | 6.x, 7.x | 3 | ninguno | ninguno (espera indefinidamente) |
  | 8.x | 10 | ninguno | 5 s |

  Una solicitud renueva su bloqueo cada `lock_ttl / 3` segundos (10 s con el valor por defecto `lock_ttl=30`). Elija `socket_timeout` de modo que un comando, con todos sus reintentos, termine con holgura dentro de ese plazo: de lo contrario, una conexión atascada puede retrasar las renovaciones hasta que el bloqueo expire, y entonces un reintento con la misma clave ejecuta el endpoint por segunda vez. Los reintentos también hacen que una llamada a un Redis inaccesible tarde más en fallar, y `wait_timeout` no interrumpe una llamada. En lugar de depender de valores por defecto que cambian entre versiones, configure usted mismo `retry` y `socket_timeout` en el cliente.

  Los reintentos también importan cuando Redis se reinicia o hace una conmutación por error: en ese momento se cierran las conexiones del pool del cliente y, sin reintentos, el primer comando en cada una de ellas puede fallar con `ConnectionError`. Para idemptx es un fallo del almacenamiento (véase *Fallos del almacenamiento*): la solicitud obtiene un `500` antes de que se ejecute el endpoint, así que nada se ejecuta dos veces, pero cada proceso responde a unas cuantas solicitudes con `500` hasta que se reemplazan sus conexiones. En una prueba, esto ocurrió con el cliente asíncrono de redis-py 4.5.5, 4.6 y 5.3 (5.3 solo cuando se crea con `Redis(...)`) y con `redis.asyncio.Redis.from_url(...)` de redis-py 8.1; el cliente síncrono se reconectó por sí solo. Reintentar ante `ConnectionError` y `TimeoutError` lo evitó con todas las versiones de redis-py probadas, p. ej., dos veces, con 20 a 100 ms de separación:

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

  El cliente asíncrono necesita el `Retry` de `redis.asyncio.retry`, y el cliente síncrono, el de `redis.retry`; `Redis.from_url(...)` acepta los mismos argumentos. Mantenga `retry_on_error`: con redis-py 4.x, `retry` por sí solo no evitó el fallo. Configure también `socket_connect_timeout`: de lo contrario, redis-py 8 espera hasta 5 s para conectar.

  Los reintentos hacen que un comando que falla tarde más, y los tiempos de espera no limitan el total: cada uno se aplica a un solo paso. Un reintento vuelve a conectar, lo que tarda hasta `socket_connect_timeout` en conectar y hasta `socket_timeout` por cada comando que redis-py envía para preparar la conexión (como `HELLO`, `CLIENT SETINFO`, `CLIENT MAINT_NOTIFICATIONS` o `SELECT`, según la versión de redis-py y la configuración del cliente), antes de que el propio comando vuelva a esperar hasta `socket_timeout`. En una prueba con la configuración anterior, con el cliente síncrono y con el asíncrono por igual y un servidor que nunca respondía al comando, el comando falló tras 3.1 s con todas las versiones de redis-py probadas (4.5.5, 4.6, 5.3, 6.4, 7.4, 8.1 y 8.2) cuando el servidor respondía de inmediato a los comandos de preparación. Cuando respondía a cada uno de ellos tras 0.9 s, el comando falló tras 3.1 s con redis-py 4.5.5 y 4.6, 8.5 s con 5.3, 6.4 y 7.4, y 14 s con 8.1 y 8.2 (16.7 s con `db=1` en lugar del valor por defecto `db=0`): más que los 10 s entre renovaciones del bloqueo con el valor por defecto `lock_ttl=30`. redis-py 8.1 y 8.2 también envían por defecto `CLIENT MAINT_NOTIFICATIONS ON`, y esperan la respuesta aunque Redis 7.4 y 8.12 responden a ese comando con un error; con las notificaciones de mantenimiento (maintenance notifications) desactivadas en el cliente, o con un servidor que enviaba ese error de inmediato, el comando falló tras 11.3 s (14 s con `db=1`). Mida cuánto tarda un comando que falla con su cliente, su red y su Redis, y elija los tiempos de espera, los reintentos y `lock_ttl` de modo que termine muy por debajo de `lock_ttl / 3`, como se describe más arriba.
- **Límite de memoria y desalojo**: cada clave que almacena idemptx tiene un TTL (`key_ttl` para una respuesta en caché, `lock_ttl` para un bloqueo), de modo que, una vez que Redis alcanza `maxmemory`, cualquier `maxmemory-policy` salvo `noeviction` puede desalojarlas, incluidas las políticas `volatile-*`. Una respuesta desalojada permite que un reintento vuelva a ejecutar el endpoint. Un bloqueo desalojado permite que un reintento lo ejecute mientras la primera solicitud todavía lo está ejecutando; la primera solicitud registra `Lost idempotency lock ...` si su endpoint sigue ejecutándose en su siguiente renovación. En una prueba con Redis 7.4 y 8.12 llenos por encima de `maxmemory`, todas las políticas que desalojan desalojaron respuestas almacenadas, y todas salvo `allkeys-lfu` y `volatile-lfu` desalojaron también el bloqueo de una solicitud cuyo endpoint se estaba ejecutando, de modo que un reintento ejecutó el endpoint por segunda vez.

  Con `noeviction`, Redis conserva todas las claves y, en su lugar, rechaza los comandos que pueden usar más memoria. Responde `OOM command not allowed when used memory > 'maxmemory'`, que redis-py lanza como `OutOfMemoryError`, una subclase de `ResponseError` (redis-py 4.5.5 lanza directamente `ResponseError`):

  - Una solicitud que necesita el bloqueo falla con un `500` y no ejecuta el endpoint. Lo mismo ocurre con un reintento de una solicitud que todavía tiene su bloqueo: Redis también rechaza su `SET NX`, por lo que obtiene `500` en lugar de `409`.
  - Las respuestas almacenadas se siguen reproduciendo.
  - Una solicitud cuyo endpoint ya se está ejecutando conserva su bloqueo (renovarlo sigue funcionando), pero falla al almacenar su respuesta. Es un fallo del almacenamiento (véase *Fallos del almacenamiento* más arriba): el cliente recibe la respuesta de todos modos, el error se registra (`Could not confirm storing the response ...`) y se aplica `on_cache_error`, de modo que un reintento que llegue cuando el bloqueo haya expirado y Redis vuelva a tener espacio ejecuta de nuevo el endpoint.

  Por lo tanto, use `maxmemory-policy noeviction` en el Redis que usa idemptx, idealmente un Redis solo para él: la política se aplica a todo el servidor, así que no puede compartirse con una caché que dependa del desalojo. Configure `maxmemory` con margen de sobra por encima de la estimación de [Cómo elegir `key_ttl`](#cómo-elegir-key_ttl), y emita una alerta mucho antes de que `used_memory` (en `INFO memory`) lo alcance; `evicted_keys` (en `INFO stats`) debe mantenerse en 0. Redis usa `noeviction` por defecto, pero un servidor configurado como caché puede no hacerlo, y el grupo de parámetros por defecto de Amazon ElastiCache usa `volatile-lru` ([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)): compruebe `CONFIG GET maxmemory-policy` o la configuración de su servicio.
- **`@coalesce` con un `storage_backend` de Redis** también ejecuta scripts de Lua, y nada más: ninguna transacción, y ningún mecanismo alternativo en un servidor sin scripts de Lua, donde agrupa solo dentro de cada proceso de trabajo (se registra una advertencia una vez; consulte *Entre procesos de trabajo y pods*). Usa solo claves bajo el `prefix` del backend, y ejecuta `EVALSHA`, `SCRIPT LOAD` (cuando el servidor responde `NOSCRIPT`) y, en sus scripts, `GET`, `SET`, `DEL`, `PEXPIRE`, `EXISTS`, `TYPE`, `STRLEN`, `PTTL` y `TIME`: un usuario de Redis para ello necesita además `+type +strlen +pttl +time`, aparte de los anteriores. No necesita `INCR`, ni `WATCH`, `MULTI` o `EXEC`. Un comando rechazado hace fallar la operación, y la agrupación lo trata como cualquier fallo de Redis, nunca como un servidor sin scripts: sin `SCRIPT LOAD`, por ejemplo, la agrupación funciona hasta que el servidor pierde sus scripts (un reinicio, un `SCRIPT FLUSH`), y después falla en cada operación cuyo script tiene que volver a cargar.
- **Sin pruebas ni soporte**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), el parser hiredis y el almacenamiento en caché del lado del cliente, tanto para `@coalesce` como para `@idempotent`. En Redis Cluster en particular, el mecanismo alternativo `WATCH`/`MULTI` del bloqueo no funciona, y los scripts de bloqueo necesitan que la entrada de caché y el bloqueo de una solicitud estén en la misma ranura (slot): para ello, las claves ponen la clave de idempotencia en una etiqueta hash (hash tag) `{...}`, lo que deja de funcionar con un `prefix` que contenga `{` o `}`. No use llaves en `prefix`.

---

## 🔖 Backend en memoria (solo para pruebas)

```python
from idemptx.backend import InMemoryBackend

backend = InMemoryBackend()

@app.post('/example')
@idempotent(storage_backend=backend)
async def create_something(request: Request):
    return {'ok': True}
```

> Nota: no es adecuado para entornos multiproceso ni de producción.

---

## 🔐 Encabezados de respuesta

| Encabezado | Descripción |
|---|---|
| `Idempotency-Key` | Se devuelve tal cual al cliente |
| `X-Idempotency-Signature` | Hash de la solicitud para detectar conflictos (no se añade con `validate_signature=False`) |
| `X-Idempotency-Status` | `"hit"` (reproducida desde la caché) o `"new"` |

Una respuesta reproducida lleva los encabezados con los que se almacenó, por lo que puede incluir `X-Idempotency-Signature` si se almacenó antes de que se desactivara `validate_signature`.

---

## ❗️Limitaciones

- **Parámetro Request**: el endpoint necesita un parámetro anotado como `Request`; su nombre no importa. Se admiten tanto endpoints `async def` como `def` normales (las funciones normales se ejecutan en el pool de hilos, como en FastAPI).
- **Valores de retorno**: un `Response` que usted devuelva se almacena en caché tal cual. Cualquier otro valor (dict, list, modelo de Pydantic) lo serializa el decorador como lo haría FastAPI, usando el `response_model` de la ruta (con sus opciones `response_model_include` / `exclude` / `by_alias` / `exclude_*`), `response_class` y `status_code`. El código de estado, los encabezados y las cookies establecidos en el `Response` temporal de FastAPI, por el endpoint (`response: Response`) o por sus dependencias, se aplican exactamente como lo hace FastAPI, y un 5xx establecido ahí no se almacena en caché. Para obtener esa respuesta aunque el endpoint no la declare, el decorador añade un parámetro oculto de solo palabra clave (`_idemptx_response`, con un sufijo numérico si el endpoint ya tiene un parámetro con ese nombre) a la firma que inspecciona FastAPI; no aparece en el esquema de OpenAPI. Como en FastAPI, los cambios hechos en esa respuesta temporal se ignoran cuando el endpoint devuelve él mismo un `Response`. La función decorada es siempre una función de corrutina (coroutine function), también cuando el endpoint es un `def` normal, de modo que llamarla directamente devuelve una corrutina. Esperarla con await da el `Response`; si la función se llama fuera de su propia ruta, un valor que devuelva el endpoint y que no sea un `Response` se renderiza como JSON simple. La excepción es `required=False` con una solicitud sin `Idempotency-Key`: el endpoint se ejecuta entonces sin bloqueo ni caché (véase `required`), y esperarla con await da el propio valor de retorno del endpoint tal cual, p. ej., un `dict`.
- **Qué se reproduce**: los bytes exactos del cuerpo, el código de estado y los encabezados, en su orden original (incluidos los encabezados repetidos, como varios `Set-Cookie`). Solo `Content-Length` no se almacena: se vuelve a calcular a partir del cuerpo y va después de los encabezados almacenados. `StreamingResponse` y `FileResponse` nunca se almacenan en caché: se dejan pasar y se registra una advertencia una vez por endpoint, de modo que los reintentos vuelven a ejecutar el endpoint. Las excepciones lanzadas (p. ej., `HTTPException`) tampoco se almacenan en caché.
- **Códigos de estado**: las respuestas 5xx no se almacenan en caché por defecto, de modo que un reintento se ejecuta de nuevo. Use `cache_status_codes` para elegir qué se almacena en caché, p. ej., `cache_status_codes=range(200, 300)`, o `range(100, 600)` para almacenarlo todo. Un reintento tras una respuesta que no se almacenó en caché, o tras una excepción lanzada por el endpoint, vuelve a ejecutar el endpoint y repite así lo que el primer intento hizo antes de fallar, p. ej., un cobro cuya confirmación se perdió: pase el `Idempotency-Key` al servicio que realiza ese cambio, si admite claves de idempotencia, o elimine los duplicados donde se registra el cambio. Con `key_scope`, pase la clave tal cual solo si ese servicio separa las claves según la misma identidad que el ámbito (consulte *Activar `key_scope`, cambiarlo o desactivarlo*).
- **Firma de la solicitud**: el método, la ruta, los parámetros de consulta (ordenados por nombre), el cuerpo sin procesar y los encabezados enumerados en `signature_headers` (por defecto: `('authorization', 'cookie')`). Otros encabezados (`User-Agent`, IDs de trazas, ...) pueden cambiar entre reintentos. Con `validate_signature=False` no se calcula ninguna firma y las respuestas nuevas no llevan `X-Idempotency-Signature`.
- **Aislamiento entre usuarios**: sin `key_scope`, la clave de caché es solo el método, la ruta y la `Idempotency-Key`; no incluye al usuario. Lo que impide entonces que un usuario reciba la respuesta en caché de otro usuario (con el cuerpo y `Set-Cookie` incluidos, reproducidos tal cual) cuando ambos envían la misma clave es la comprobación de la firma, que solo funciona si las credenciales están en `signature_headers`. Con `key_scope`, las solicitudes con ámbitos distintos nunca comparten una respuesta en caché, y lo que sigue se aplica solo a las solicitudes con el mismo ámbito (consulte [Aislar las claves por usuario o inquilino (`key_scope`)](#aislar-las-claves-por-usuario-o-inquilino-key_scope)):
  - `Cookie` está en el valor por defecto para que las sesiones basadas en cookies queden aisladas del mismo modo que con `Authorization`: otro usuario que reutilice la clave recibe `ConflictRequestException` (un 422 con `install_exception_handlers`) en lugar de la respuesta del primer usuario.
  - El precio: un reintento cuyo encabezado `Cookie` haya cambiado (por ejemplo, porque la primera respuesta estableció una cookie nueva, o porque cambió una cookie de seguimiento) también recibe `ConflictRequestException` (422). Puede reducir la lista, p. ej., `signature_headers=('authorization',)`, pero entonces debe asegurarse de que una `Idempotency-Key` nunca se comparta entre usuarios (p. ej., que los clientes generen claves aleatorias y no las reutilicen), o de que distintos usuarios tengan siempre ámbitos distintos con `key_scope`.
  - `Authorization` tiene el mismo precio: un cliente que renueva su token de acceso entre dos intentos de una solicitud, como hacen los clientes de OAuth y JWT cuando un token expira, envía el reintento con otro encabezado `Authorization`, y ese reintento también recibe `ConflictRequestException` (422), aunque venga del mismo usuario. Para evitarlo, envíe todos los intentos de una solicitud con el mismo token mientras sea válido, p. ej., renovando un token que está a punto de expirar antes del primer intento y no entre intentos. Quitar `authorization` de `signature_headers` también lo evita, pero entonces, como con `Cookie`, debe asegurarse de que una `Idempotency-Key` nunca se comparta entre usuarios. Con `key_scope` definido como el usuario autenticado, distintos usuarios nunca comparten una clave, y puede omitir `authorization` si una respuesta almacenada puede ir a todos los tokens y sesiones del mismo usuario: el reintento la recibe exactamente como se almacenó, `Set-Cookie` incluido, sean cuales sean los permisos de su propio token o sesión (consulte *`signature_headers` con `key_scope`*).
  - Si los clientes se autentican con otro encabezado (una clave de API, un encabezado de inquilino, ...), añádalo a `signature_headers`. Sin `key_scope`, una lista vacía o `validate_signature=False` no ofrecen ningún aislamiento.
  - Los clientes deben generar una clave aleatoria e impredecible para cada operación, como un UUID v4. Otro cliente también puede usar una clave que se pueda predecir, como un número de pedido, con el mismo método y la misma ruta. Con el valor por defecto `wait_timeout=0`, la segunda de dos solicitudes con la misma clave recibe `409` mientras se ejecuta la primera. Una vez almacenada la respuesta de la primera, y hasta que expire (`key_ttl`), la segunda recibe `422` si sus firmas difieren y `validate_signature` está activado (el valor por defecto); si no, se le reproduce la respuesta de la primera. En ninguno de los dos casos se ejecuta la segunda solicitud. Así, otro cliente que use la clave primero impide que se ejecute la solicitud a la que estaba destinada, y uno que la use después puede recibir la respuesta de esa solicitud si sus firmas coinciden, como cuando una clave se comparte entre usuarios. Con `key_scope`, solo un cliente con el mismo ámbito puede hacer esto: un cliente con otro ámbito que use la clave ejecuta una solicitud propia.
  - Para un aislamiento que no dependa de la firma, defina `key_scope` como una identidad que su aplicación autentica, como el usuario o el inquilino: las solicitudes con ámbitos distintos nunca comparten entonces un bloqueo ni una respuesta en caché, ni siquiera con un `signature_headers` vacío o `validate_signature=False`.
- **Actualización desde 0.2.x**: 0.3.0 no lee las respuestas ni los bloqueos que almacenó 0.2.x, por lo que ambas versiones no deben atender las mismas solicitudes al mismo tiempo. Siga los [pasos de actualización del registro de cambios](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x).

### Limitaciones conocidas del bloqueo

El bloqueo es una concesión temporal: dura `lock_ttl` a menos que la solicitud que lo tiene lo renueve a tiempo. idemptx inicia el endpoint solo mientras la concesión de su solicitud es válida, pero una concesión no puede hacer que los efectos secundarios del endpoint ocurran exactamente una vez. Si algo nunca debe ocurrir dos veces (cobrar una tarjeta, enviar un pedido), garantícelo también en el sistema que almacena ese efecto secundario, por ejemplo con una restricción de unicidad sobre la clave de idempotencia (con `key_scope`, sobre la clave junto con la identidad del ámbito, como el ID del inquilino) en la misma transacción de base de datos, o con fencing tokens que compruebe ese sistema.

- **Un bloqueo perdido permite que se ejecute una segunda solicitud.** Si el bloqueo desaparece mientras se ejecuta el endpoint, un reintento con la misma clave vuelve a ejecutar el endpoint, al mismo tiempo. Esto ocurre cuando Redis pierde el bloqueo (un reinicio sin persistencia, una conmutación por error a una réplica que no lo había recibido, un desalojo por `maxmemory`), cuando Redis está inaccesible durante más tiempo del que le queda de vida al bloqueo, cuando otra cosa borra el bloqueo, o cuando el proceso se atasca (una pausa larga, un bucle de eventos bloqueado, una conexión de Redis atascada) durante más tiempo del que le permite renovar la concesión a tiempo. idemptx registra el bloqueo perdido (`Lost idempotency lock ...`), y la solicitud que lo perdió no almacena su respuesta mientras otra solicitud tenga el bloqueo o haya almacenado una. Para evitar que Redis desaloje los bloqueos, véase *Límite de memoria y desalojo* en [Compatibilidad con Redis](#-compatibilidad-con-redis).
- **La última comprobación antes de que empiece el endpoint es local.** Una solicitud confirma su bloqueo con el backend antes de iniciar el endpoint. Un endpoint `def` normal que después espera un hilo de trabajo se vuelve a comprobar cuando lo obtiene, pero solo con lo que la solicitud sabe por sí misma: cuándo tuvo éxito su última renovación y si alguna renovación encontró que el bloqueo había desaparecido. Un bloqueo borrado de Redis entretanto no se detecta ahí.
- **`wait_timeout=0` (el valor por defecto) nunca reclama una clave por segunda vez.** Si la concesión se pierde antes de que empiece el endpoint, la solicitud reproduce una respuesta almacenada o responde `409`. `wait_timeout` solo limita cuánto tiempo espera una solicitud a otra; no interrumpe una llamada al backend (véase *Los reintentos y los tiempos de espera* en [Compatibilidad con Redis](#-compatibilidad-con-redis)).
- **Una respuesta perdida de Redis deja el resultado sin determinar.** Una escritura en caché o una liberación que lanza una excepción, o que informa de que no cambió nada, no prueba que no se haya cambiado nada: la respuesta puede haberse almacenado, o el bloqueo haberse liberado, por el comando cuya respuesta se perdió. Liberar o mantener el bloqueo cuando termina una solicitud se hace en la medida de lo posible (best effort), y la solicitud lo espera como máximo 5 segundos.
- **`key_ttl` cuenta desde la última escritura correcta.** Si un cliente de Redis reintenta una escritura en caché cuya respuesta se perdió, y el reintento llega a Redis después de que haya expirado la respuesta que almacenó el primer intento, vuelve a almacenar la respuesta durante un `key_ttl` completo, a menos que para entonces otra solicitud tenga la clave o haya almacenado una respuesta. Basta con un reintento retrasado más allá de lo que quedaba de `key_ttl`, por los reintentos y el backoff del cliente o por un proceso atascado, así que puede ocurrir con cualquier `key_ttl`, incluido el valor por defecto de 3600 s: idemptx no limita cuánto tarda una escritura en caché.
- **Los backends personalizados** deben seguir el contrato del bloqueo de `idemptx.backend.base` ([código fuente](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py)): comparar el token del propietario de forma atómica, y hacer que `acquire_lock` devuelva `True`, sin prolongar el bloqueo, cuando el mismo token ya lo tiene. De lo contrario, una solicitud cuyo comando `acquire_lock` se reintentó tras perderse su respuesta recibe `409` por su propio bloqueo.

---

## 📄 Licencia

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
