<!-- source: README.md sha256:c45a7d0b7d49583acb9ea4fe5dc7b3f3a062fed1e5a1dbd0d9127a66229d0af6 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | **Español** | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> Este documento es una traducción del [README.md](README.md) en inglés. En caso de discrepancia, prevalece la versión en inglés. La documentación detallada (`docs/`) solo está disponible en inglés.

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> Claves de idempotencia y agrupación de solicitudes (request coalescing) para FastAPI: `@idempotent` reproduce la respuesta almacenada de una escritura, como un pago, a los reintentos con la misma `Idempotency-Key`, y `@coalesce` permite que solicitudes `GET` idénticas y concurrentes compartan una sola ejecución del endpoint.

Ambos admiten Redis como backend, en un servidor que ejecute scripts de Lua: `@idempotent` guarda allí sus bloqueos y sus respuestas en caché, y `@coalesce` lo usa para agrupar solicitudes entre procesos de trabajo y pods. Sin Redis, o cuando Redis falla, `@coalesce` agrupa dentro de cada proceso de trabajo.

---

## ✨ Características

- ✅ Admite el encabezado `Idempotency-Key` sin configuración adicional
- 🤝 `@coalesce` opcional, que permite que solicitudes `GET` idénticas y concurrentes sin `Idempotency-Key` compartan una sola ejecución del endpoint, dentro de cada proceso de trabajo o, a través de un Redis que ejecute scripts de Lua, entre procesos de trabajo y pods
- 🔒 Bloqueo respaldado por Redis para evitar la doble ejecución
- ⚡️ Backends síncronos y asíncronos, con detección automática
- 🧠 Validación de la firma de la solicitud (método + ruta + consulta ordenada + cuerpo, además de los encabezados `Authorization` y `Cookie` por defecto)
- 👥 `key_scope` opcional, que mantiene separadas las claves de distintos usuarios o inquilinos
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

Requiere Python 3.11 o posterior y FastAPI 0.130.0 o posterior (y con él, Pydantic 2), e instala redis-py `>=4.5.5,<9` y AnyIO `>=4.10.0,<5`. Consulte [Compatibilidad con Redis](#-compatibilidad-con-redis) para ver los servidores Redis compatibles y la configuración del cliente que importa.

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

Los clientes envían en el encabezado `Idempotency-Key` un valor nuevo y aleatorio para cada operación, como un UUID v4, y la misma clave con la misma solicitud cada vez que reintentan esa operación. Consulte *Isolation between users* en [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (en inglés) para saber por qué la clave no debe ser predecible.

El cliente anterior se crea con los valores por defecto de redis-py. En producción, configure usted mismo su tiempo de espera de conexión, su tiempo de espera de lectura y un límite para sus reintentos: consulte [Compatibilidad con Redis](#-compatibilidad-con-redis).

---

## 💡 Ejemplos

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments) es una API de pagos que se ejecuta con Redis en Docker Compose, con la configuración que la documentación recomienda para pagos. Iníciela con `docker compose up --build` y luego ejecute su demostración, `python3 client.py`: la demostración reintenta un pago, reutiliza su clave de idempotencia para un pago distinto, reintenta un pago que todavía está en curso y envía uno sin clave, y muestra cada respuesta y cuántas veces se cobró cada pago. El README del ejemplo explica cada respuesta y cada ajuste.

---

## 📚 Documentación

Este README es una visión general. Los detalles están en las páginas de [`docs/`](https://github.com/pypy-riley/idemptx/blob/main/docs/README.md) (en inglés), disponibles solo en inglés:

| Página | Qué cubre |
|---|---|
| [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) (en inglés) | Todas las opciones de `@idempotent`, cómo elegir `key_ttl`, el bloqueo, los fallos del almacenamiento, el registro |
| [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (en inglés) | Mantener separadas las claves de usuarios o inquilinos distintos |
| [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md) (en inglés) | `@coalesce`: compartir una sola ejecución entre solicitudes concurrentes idénticas |
| [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) (en inglés) | Versiones compatibles, permisos de ACL, tiempos de espera y reintentos del cliente, memoria y desalojo |
| [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (en inglés) | Qué se almacena en caché y se reproduce, el aislamiento entre usuarios, lo que el bloqueo no garantiza |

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

El ejemplo enumera todas las opciones en el orden de los parámetros de `idempotent()`. La última, `key_scope`, solo se puede pasar por nombre; `user_scope` representa una función como la de [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (en inglés).

`storage_backend` es obligatorio. Las demás opciones, cada una con su valor por defecto (el ejemplo anterior da otros valores a algunas de ellas):

| Opción | Valor por defecto | Qué controla |
|---|---|---|
| `key_ttl` | `3600` | El tiempo de vida de una respuesta en caché, en segundos. |
| `required` | `True` | Si una solicitud debe tener una `Idempotency-Key`. Con `False`, `@idempotent` no adquiere ningún bloqueo para una solicitud que no la tiene, ni almacena su respuesta en caché. |
| `wait_timeout` | `0` | Cuánto espera una solicitud, como máximo, a otra solicitud que tiene el bloqueo de su clave, en segundos. `0` no espera. |
| `validate_signature` | `True` | Si se compara un hash de la solicitud (su método, ruta, parámetros de consulta, cuerpo y `signature_headers`) con el almacenado para su clave. |
| `signature_headers` | `('authorization', 'cookie')` | Los encabezados de la solicitud que incluye el hash. |
| `cache_status_codes` | `range(100, 500)` | Los códigos de estado cuyas respuestas pueden almacenarse en caché. El valor por defecto excluye los 5xx. |
| `lock_ttl` | `30` | La duración del bloqueo que una solicitud tiene sobre su clave, en segundos. La solicitud intenta renovarlo, de modo que el endpoint puede ejecutarse durante más tiempo que `lock_ttl`. |
| `on_cache_error` | `'hold_lock'` | Qué hace una solicitud con su bloqueo cuando no se confirmó que su respuesta se almacenara: `'hold_lock'` intenta conservarlo hasta que expire `lock_ttl`, `'release_lock'` intenta liberarlo de inmediato. |
| `key_scope` | `None` | Una función que devuelve el ámbito de una solicitud, como el ID del usuario o del inquilino autenticado. Con `None`, las solicitudes no tienen ámbito. |

[Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) (en inglés) describe cada opción por completo.

### Cómo elegir `key_ttl`

`key_ttl` es el tiempo de vida de una respuesta en caché. Una solicitud que reutiliza la `Idempotency-Key` cuando la respuesta ya no está en caché puede volver a ejecutar el endpoint, así que elija un `key_ttl` más largo que el tiempo dentro del cual sus clientes pueden volver a enviar una solicitud. El valor por defecto es 1 hora; para las operaciones que no deben ejecutarse dos veces, como pagos y pedidos, se recomiendan 24 horas. [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) (en inglés) explica los motivos y estima la memoria de Redis que ocupa un `key_ttl`.

### Aislar las claves por usuario o inquilino (`key_scope`)

Sin `key_scope`, las solicitudes con el mismo método, la misma ruta y la misma `Idempotency-Key` comparten un bloqueo y una respuesta en caché, las envíe quien las envíe. `key_scope` recibe una función que devuelve el ámbito de una solicitud, una cadena como `user-v1:<id>` para el usuario autenticado: las solicitudes con ámbitos distintos nunca comparten un bloqueo ni una respuesta en caché.

- **Devuelva una identidad autenticada y estable.** Derive el ámbito de lo que su autenticación verificó, nunca de algo que el cliente pueda fijar a su antojo, y use un ID que sea el mismo en cada reintento y que nunca se asigne a otra persona. Si una solicitud no tiene identidad, lance una excepción: no recurra a un valor compartido.
- **Autentique y autorice cada solicitud en una dependencia o en un middleware**, no en el cuerpo del endpoint: el endpoint no se ejecuta para una solicitud que recibe una respuesta reproducida, ni para una que recibe una respuesta compartida por `@coalesce`. Un ámbito solo agrupa solicitudes; no las autoriza.

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (en inglés) tiene un ejemplo, todas las reglas de la función y lo que hay que hacer antes de activar `key_scope`, cambiarlo o desactivarlo.

### Bloqueo y concurrencia

Una solicitud adquiere un bloqueo sobre su clave antes de ejecutar el endpoint e intenta renovarlo periódicamente mientras el endpoint se ejecuta, de modo que el endpoint puede ejecutarse durante más tiempo que `lock_ttl`. [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency) (en inglés) describe lo que ocurre cuando el bloqueo expira, cuando una solicitud se cancela y cuando su cliente se desconecta. El bloqueo es una concesión temporal, no una garantía de que los efectos secundarios del endpoint ocurran exactamente una vez: consulte [Limitaciones conocidas del bloqueo](#limitaciones-conocidas-del-bloqueo).

### Fallos del almacenamiento

Cuando una llamada al backend de almacenamiento lanza una excepción, idemptx considera su resultado desconocido, no fallido: el comando puede haberse ejecutado antes de que se perdiera su respuesta. Cuando no se confirma que una respuesta se almacenó, el cliente aún puede recibirla, y `on_cache_error` solo controla lo que la solicitud intenta hacer con su bloqueo, si todavía lo tiene. [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures) (en inglés) describe cada caso.

### Registro

idemptx informa de lo que requiere atención, como un bloqueo cuya pérdida detectó, una escritura en caché que no pudo confirmar o un ámbito no válido, mediante advertencias y errores del logger `idemptx` y de los loggers que dependen de él: [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging) (en inglés) tiene una configuración mínima para una aplicación que no configura el registro.

---

## 🤝 Agrupar solicitudes concurrentes sin Idempotency-Key

Con `@coalesce()`, las solicitudes `GET` y `HEAD` idénticas y concurrentes sin `Idempotency-Key` pueden compartir una sola ejecución del endpoint: mientras una de ellas lo ejecuta, otras con la misma clave pueden esperarla y recibir una copia de su respuesta, en lugar de volver a ejecutar el endpoint. Está pensado para un endpoint lento o costoso de ejecutar, como un informe o una llamada a otro servicio, cuando muchos clientes piden lo mismo al mismo tiempo. Se activa expresamente, ruta por ruta.

- **No es una caché ni una forma de deduplicar escrituras.** No puede impedir que una escritura, como un pago, ocurra dos veces: para los reintentos de una escritura, use `@idempotent`.
- **Funciona en la medida de lo posible (best effort).** Una solicitud en espera puede acabar ejecutando el endpoint por su cuenta si la respuesta no se puede compartir, si la ejecución que esperaba lanzó una excepción o si se agota su `wait_timeout`. En ninguno de estos casos `@coalesce` produce un error propio.
- **Funciona dentro de cada bucle de eventos**, es decir, por lo general, dentro de cada proceso de trabajo (worker). Con un `storage_backend` de Redis cuyo servidor ejecute scripts de Lua, la agrupación puede extenderse a varios procesos de trabajo y pods: consulte [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods) (en inglés).
- **Una lectura puede no ver una escritura que se solapa con ella.** Para leer lo que un cliente acaba de escribir, envíe una solicitud que no se agrupe.
- **Mantenga en la clave todo lo que cambia la respuesta.** Por defecto, la clave incluye todos los encabezados de la solicitud y la cadena de consulta. No excluya un encabezado (`ignore_headers`) ni un parámetro de consulta (`key_func`) del que dependan sus respuestas, incluidas las credenciales que viajen en la consulta; ponga en la clave, con `key_scope`, una identidad que no esté en los encabezados; y use `public=True` solo para respuestas que sean iguales para todos, incluidas las respuestas de error.
- **Entre procesos, `namespace` debe distinguir lo que idemptx no puede ver**: la aplicación, su fuente de datos, la región y el entorno del despliegue, y la versión del formato de la respuesta.

[Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md) (en inglés) tiene el resto, sección por sección:

- <a name="qué-hace-y-qué-no-hace"></a>[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not) (en inglés)
- <a name="ejemplo"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example) (en inglés)
- <a name="qué-solicitudes-son-iguales"></a>[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same) (en inglés)
- <a name="qué-respuestas-se-comparten"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared) (en inglés)
- <a name="espera-plazos-y-cancelación"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation) (en inglés)
- <a name="con-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent) (en inglés)
- <a name="frescura-y-alcance"></a>[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope) (en inglés)
- <a name="limitaciones-de-la-agrupación"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing) (en inglés)
- <a name="entre-procesos-de-trabajo-y-pods"></a>[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods) (en inglés)

---

## 🔀 Backend asíncrono de Redis

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

Este cliente también se crea con los valores por defecto de redis-py: consulte [Compatibilidad con Redis](#-compatibilidad-con-redis) para saber qué configurar en producción.

---

## 🧩 Compatibilidad con Redis

| Compatible | Probado en CI |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, la última 5.x, 6.x y 7.x, y la versión más reciente que permite el rango |
| Servidor Redis 7.x, 8.x que ejecute scripts de Lua | `redis:7-alpine` y `redis:8-alpine`, en modo independiente (standalone) |
| Backends | `RedisBackend` (síncrono) y `AsyncRedisBackend` (`redis.asyncio`) |
| Configuración del cliente | RESP2 y RESP3 (`protocol=2` / `3`), `decode_responses` activado o desactivado |

idemptx no configura el cliente que usted le pasa: su protocolo, sus reintentos, sus tiempos de espera y su pool dependen de usted. Por eso, lo siguiente le corresponde configurarlo a usted:

- **Tiempos de espera y reintentos.** Configure usted mismo en el cliente `socket_connect_timeout`, `socket_timeout` y un `retry` con un número limitado de reintentos, y elija sus valores de modo que un comando que falla termine, con todos sus reintentos, con holgura dentro de `lock_ttl / 3` (10 s con el `lock_ttl` por defecto): los valores por defecto de redis-py cambian entre versiones, y con algunos de ellos un comando puede esperar indefinidamente. Los clientes de *Inicio rápido* y *Backend asíncrono de Redis* usan esos valores por defecto.
- **Memoria.** Use `maxmemory-policy noeviction` en el Redis que usa idemptx: cualquier otra política puede desalojar bloqueos y respuestas en caché una vez que Redis alcanza `maxmemory`. Configure `maxmemory` con margen de sobra y emita una alerta mucho antes de que la memoria se agote: con `noeviction`, un Redis lleno rechaza en su lugar los bloqueos y las respuestas nuevos.
- **Sin pruebas ni soporte**: Redis Cluster, Redis Sentinel, TLS (`rediss://`), el parser hiredis y el almacenamiento en caché del lado del cliente. No use `{` ni `}` en el `prefix` del backend.

Redis almacena cuerpos y encabezados de respuestas, que pueden incluir `Set-Cookie`, así que restrinja el acceso a Redis. [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) (en inglés) tiene los detalles de cada punto, un ejemplo de un cliente así y los permisos de ACL que necesita idemptx; [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) (en inglés) estima la memoria que hay que reservar; y [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock) (en inglés) tiene el contrato que debe cumplir un backend de almacenamiento propio.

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

- **No todos los reintentos reciben la primera respuesta.** Las respuestas 5xx no se almacenan en caché por defecto, y una excepción lanzada, un `StreamingResponse` o un `FileResponse` nunca se almacenan en caché, diga lo que diga `cache_status_codes`. Si no se almacenó ninguna respuesta en caché, esté preparado para que un reintento repita la operación y sus efectos secundarios.
- **Sin `key_scope`, las solicitudes con el mismo método, la misma ruta y la misma `Idempotency-Key` comparten un bloqueo y una respuesta en caché, las envíe quien las envíe.** Mantenga activada la comprobación de la firma (`validate_signature=True`, el valor por defecto) e incluya en `signature_headers` todos los encabezados que indiquen quién hace la solicitud o de los que dependa la respuesta: el valor por defecto solo tiene `authorization` y `cookie`.
- **Una actualización, o un cambio en `key_scope`, puede cambiar las claves de almacenamiento o las firmas.** 0.2.x no debe atender las mismas solicitudes al mismo tiempo que una versión posterior: siga los [pasos de actualización del registro de cambios](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x). Si un servidor o un middleware entrega a su aplicación nombres de encabezado que no están todos en minúsculas, lea [la actualización desde 0.4.0 en el registro de cambios](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040) antes de actualizar desde una versión anterior a 0.4.1. Y antes de configurar `key_scope` en un endpoint, cambiar lo que devuelve o quitarlo, lea [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (en inglés).

[Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (en inglés) tiene el resto.

### Limitaciones conocidas del bloqueo

Una `Idempotency-Key` no hace que los efectos secundarios de un endpoint ocurran exactamente una vez. El bloqueo es una concesión temporal: dura `lock_ttl` a menos que la solicitud que lo tiene lo renueve a tiempo, y puede perderse mientras el endpoint se ejecuta (cuando Redis se reinicia, conmuta por error o lo desaloja, o cuando el proceso o su conexión se atascan). Un reintento puede entonces volver a ejecutar el endpoint, incluso mientras la primera solicitud sigue ejecutándose. Si algo nunca debe ocurrir dos veces (cobrar una tarjeta, enviar un pedido), garantícelo también en el sistema que lo registra, por ejemplo con una restricción de unicidad sobre el ID de la operación en la misma transacción de base de datos. [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock) (en inglés) enumera los casos.

---

## 📄 Licencia

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
