<!-- source: README.md sha256:99a3327da256cacaf1d00981b993e1ff63156f43c1f6f01b82809d2416695571 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | **Español** | [日本語](README.ja.md) | [한국어](README.ko.md) | [Deutsch](README.de.md)

> Este documento es una traducción del [README.md](README.md) en inglés. En caso de discrepancia, prevalece la versión en inglés. La documentación detallada (`docs/`) solo está disponible en inglés.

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

Consulte [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md) (en inglés).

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

### Cómo elegir `key_ttl`

Consulte [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl) (en inglés).

Un reintento obtiene la respuesta almacenada solo mientras está en caché, durante `key_ttl` segundos después de que la primera solicitud la almacenara. Una solicitud enviada más tarde con la misma `Idempotency-Key` vuelve a ejecutar el endpoint, como una solicitud nueva. Elija un `key_ttl` más largo que el tiempo dentro del cual sus clientes pueden volver a enviar una solicitud:

- El valor por defecto, 1 hora, cubre los reintentos automáticos de un cliente y una solicitud enviada de nuevo tras una interrupción breve, p. ej., por un cliente que perdió la conexión durante unos minutos.
- Para operaciones que no deben ejecutarse dos veces, como pagos y pedidos, use 24 horas y reserve memoria de Redis para ello como se muestra más abajo. A modo de comparación, la API v1 de Stripe elimina las claves de idempotencia cuando tienen al menos 24 horas de antigüedad ([Idempotent requests](https://docs.stripe.com/api/idempotent_requests)), y la utilidad de idempotencia de Powertools for AWS Lambda conserva sus registros durante 1 hora por defecto ([Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)).

**Memoria.** Redis guarda cada respuesta almacenada en caché en los últimos `key_ttl` segundos, por lo que ocupan aproximadamente:

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

### Aislar las claves por usuario o inquilino (`key_scope`)

Consulte [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md) (en inglés).

Lo que debe tener en cuenta:

- **El endpoint no se ejecuta en una reproducción**, así que tampoco una comprobación que esté en su cuerpo. Autentique y autorice cada solicitud en una dependencia o en un middleware, que también se ejecutan en las reproducciones. De lo contrario, una solicitud cuyos permisos se hayan reducido desde entonces, p. ej., una con un token que ya no puede hacer pagos y `signature_headers=()`, sigue recibiendo la respuesta almacenada para su ámbito.
- **Use una identidad autenticada y estable.** El ámbito decide de quién son las respuestas que puede recibir una solicitud. Derívelo de lo que su autenticación verificó, nunca de un encabezado o un parámetro que el cliente pueda fijar a su antojo (un encabezado de inquilino sirve una vez que su aplicación ha comprobado que el usuario pertenece a ese inquilino). No use el token, una dirección de correo electrónico ni un nombre visible, que cambian o se pueden reutilizar: use ID estables que nunca se asignen a otra persona.
- **Mejor fallar que compartir.** Si una solicitud no tiene identidad, lance una excepción. No incluya `None` ni un ID vacío en la cadena (`f'user-v1:{None}'` es un ámbito válido, el mismo para todas esas solicitudes), y no recurra a un valor compartido como `'anonymous'`.

**`signature_headers` con `key_scope`.** Dentro de un ámbito, la comprobación de la firma sigue aplicándose, así que mantenga el valor por defecto, `('authorization', 'cookie')`, salvo que tenga un motivo para cambiarlo. Con el valor por defecto, un reintento enviado con un token de acceso renovado recibe un `422`, como sin `key_scope`. Si el ámbito es el usuario autenticado, puede omitir `authorization`, `signature_headers=('cookie',)`, para que ese reintento reciba en su lugar la respuesta almacenada, pero solo si una respuesta puede ir a todos los tokens y sesiones de ese usuario: el reintento la recibe exactamente como se almacenó, con su cuerpo y sus encabezados `Set-Cookie` incluidos, de modo que una sesión con menos permisos, o en otro dispositivo, recibiría lo que recibió la primera. Omita `cookie` solo con la misma condición, y mantenga cualquier otro encabezado del que dependan sus respuestas.

**Activar `key_scope`, cambiarlo o desactivarlo.** Al actualizar de 0.3.x o 0.4.0 a 0.4.1 sin definir `key_scope` y sin cambiar otras opciones, las solicitudes cuyos nombres de encabezado están todos en minúsculas conservan sus claves de almacenamiento y sus firmas: los procesos con y sin la actualización comparten bloqueos y respuestas almacenadas para esas solicitudes, así que puede actualizarlos de uno en uno. Antes de 0.4.1, idemptx buscaba el `Idempotency-Key` y los encabezados de `signature_headers` solo con nombres en minúsculas: si un servidor o un middleware le da a su aplicación nombres con otra combinación de mayúsculas y minúsculas, lea [la actualización desde 0.4.0 en el registro de cambios](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040) antes de actualizar. Actualizar desde 0.2.x es distinto: 0.3.0 y las versiones posteriores no leen las respuestas ni los bloqueos que almacenó 0.2.x, así que siga los [pasos de actualización del registro de cambios](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x) antes de desplegar. Definir `key_scope` en un endpoint, cambiar lo que devuelve o quitarlo cambia las claves de las solicitudes de ese endpoint: un intento enviado antes del cambio y su reintento después de él ya no comparten un bloqueo ni una respuesta almacenada, de modo que el reintento ejecuta el endpoint de nuevo, incluso mientras el primer intento todavía se está ejecutando. idemptx nunca busca una solicitud bajo ambas claves (no hay lecturas dobles): no puede comprobar ambas de forma atómica, y una respuesta almacenada sin ámbito no registra de quién era. Esperar a que pasen `lock_ttl` o `key_ttl` tampoco hace que el cambio sea seguro: una solicitud conserva su bloqueo mientras se ejecuta, y un cliente puede reintentar más tarde que `key_ttl`. Por lo tanto:

- Cambie a la vez todos los procesos que sirven el endpoint, o enrute las solicitudes de modo que todos los intentos de una operación lleguen a procesos con la misma configuración: los procesos con configuraciones distintas no ven los bloqueos de los demás.
- Haga el cambio cuando no haya ninguna solicitud del endpoint en curso, o siga enviando las solicitudes de las operaciones iniciadas antes del cambio a procesos con la configuración anterior, mientras los clientes puedan reintentarlas.
- Proteja lo que no debe ocurrir dos veces también en el sistema que lo registra, como se describe en [Limitaciones conocidas del bloqueo](#limitaciones-conocidas-del-bloqueo), para que un reintento que ejecute el endpoint de nuevo no pueda repetir su efecto secundario: registre un ID único de la operación en la misma transacción de base de datos, o dé un ID de la operación a un proveedor de pagos que admita claves de idempotencia. Transmítale la `Idempotency-Key` tal cual solo si el proveedor separa las claves según la misma identidad que su ámbito, p. ej., si cada inquilino tiene su propia cuenta en el proveedor: a través de una cuenta que comparten varios inquilinos, dos inquilinos que envíen la misma clave recibirían el resultado de una sola operación. Si no, transmita un ID que difiera entre inquilinos y entre operaciones y que sea el mismo en cada intento, como `json.dumps([tenant_id, idempotency_key])` o el ID de un pedido que el cliente envía con cada intento.
- Las operaciones iniciadas antes del cambio conservan su ID en el sistema posterior: si lo que transmite al proveedor cambia con la configuración, siga transmitiendo el ID anterior en los reintentos de esas operaciones, tanto si activa `key_scope` como si vuelve a desactivarlo.

### Bloqueo y concurrencia

Consulte [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency) (en inglés).

### Fallos del almacenamiento

Consulte [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures) (en inglés).

### Registro

Consulte [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging) (en inglés).

---

## 🤝 Agrupar solicitudes concurrentes sin Idempotency-Key

Consulte [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md) (en inglés).

### Qué hace y qué no hace

Consulte [What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not) (en inglés).

`@coalesce()` hace que las solicitudes `GET` y `HEAD` idénticas y concurrentes sin `Idempotency-Key` compartan una sola ejecución del endpoint: mientras una de ellas lo ejecuta, las demás con la misma clave esperan, y cada una recibe una copia de su respuesta, en lugar de volver a ejecutar el endpoint. Es útil para un endpoint lento o costoso de ejecutar, como un informe o una llamada a otro servicio, cuando muchos clientes piden lo mismo al mismo tiempo. Se activa expresamente, ruta por ruta.

- **No es idempotencia.** No se almacena nada en caché: una solicitud que llega una vez entregada la respuesta vuelve a ejecutar el endpoint. No puede impedir que una escritura, como un pago, ocurra dos veces; para eso, use `@idempotent`.
- **Funciona en la medida de lo posible (best effort).** Cuando una respuesta no se puede compartir, el endpoint lanza una excepción, se agota el `wait_timeout` de una solicitud o ya se están agrupando `max_in_flight` claves, la solicitud ejecuta el endpoint por su cuenta. `@coalesce` nunca responde con un error propio.
- **Las solicitudes se agrupan dentro de cada bucle de eventos**, es decir, por lo general, dentro de cada proceso de trabajo (worker): una solicitud que llega a otro proceso de trabajo ejecuta el endpoint allí. Con un `storage_backend` de Redis cuyo servidor ejecute scripts de Lua, también se agrupan entre procesos de trabajo y pods: consulte [Entre procesos de trabajo y pods](#entre-procesos-de-trabajo-y-pods).

- <a name="ejemplo"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example) (en inglés)

### Qué solicitudes son iguales

Consulte [Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same) (en inglés).

**`ignore_headers`** deja encabezados fuera de la clave, como los encabezados de trazas, que difieren en cada solicitud e impedirían agrupar dos solicitudes cualesquiera: `traceparent`, `tracestate`, `baggage`, `x-request-id`, `x-amzn-trace-id`, `cf-ray`, `x-cloud-trace-context`, `sentry-trace`. Deje fuera solo los encabezados de los que no dependen sus respuestas. `authorization`, `proxy-authorization`, `cookie`, `host` y `x-api-key` no se pueden dejar fuera (`ValueError` al aplicar el decorador).

**`key_scope`** recibe una función con el mismo contrato que `@idempotent(key_scope=...)`, descrito en [Aislar las claves por usuario o inquilino (`key_scope`)](#aislar-las-claves-por-usuario-o-inquilino-key_scope): las solicitudes con ámbitos distintos nunca comparten una respuesta. El ámbito divide las solicitudes; no las autoriza. Autentique y autorice en una dependencia, y haga que `key_scope` lea la identidad que esa dependencia verificó. Se llama una vez para cada solicitud que puede agruparse, después de `key_func`; una `HTTPException` que lance llega al cliente tal cual, y cualquier otra cosa que lance, o que devuelva y que no sea un ámbito válido, hace que la solicitud falle con un `500`, como con `@idempotent`. Con un ámbito, los encabezados siguen en la clave: los usuarios de un mismo inquilino cuyas credenciales difieren siguen sin compartir una respuesta.

**`key_func`** recibe una función de la `Request`, síncrona o asíncrona como `key_scope`, cuyo resultado sustituye en la clave a la cadena de consulta sin procesar, p. ej., los parámetros de consulta ordenados, sin parámetros de seguimiento como `utm_source`. Sustituye la consulta y nada más: el método, la ruta, los encabezados, el ámbito y el cuerpo siguen en la clave. Si devuelve `None`, la solicitud ejecuta el endpoint por su cuenta. Debe devolver una cadena que no esté en blanco y que ocupe como máximo 4096 bytes en UTF-8, o `None`; sus errores se tratan como los de `key_scope`. Si las credenciales viajan en la consulta (`?api_key=...`), el resultado debe conservarlas.

**`public=True`** declara que la respuesta no depende de quién la pide: de los encabezados, la clave solo contiene `Host`, `Accept`, `Accept-Encoding` y `Accept-Language`, de modo que las solicitudes de distintos usuarios y con credenciales distintas comparten la respuesta. Incluye dos protecciones: una respuesta `3xx`, cuyo `Location` puede diferir entre usuarios, y una respuesta con `Cache-Control: private` (se registra una advertencia una vez por endpoint) nunca se comparten. No se puede combinar con `key_scope`, ni con `ignore_headers` salvo que esté vacío (`TypeError`). Úselo solo para respuestas que son iguales para todos, como un catálogo público.

**Identidad que no está en los encabezados.** Un certificado de cliente (mTLS), la dirección del cliente, un encabezado de identidad que añade un proxy y que usted dejó fuera con `ignore_headers`, o un token en la consulta que `key_func` descarta: las solicitudes que solo difieren en eso tienen la misma clave y comparten una respuesta. Incluya esa identidad en el ámbito con `key_scope`. idemptx no puede conocer todas las formas en que una aplicación identifica a sus clientes. Las solicitudes anónimas que son iguales en todos los aspectos se agrupan, como se pretende.

- <a name="qué-respuestas-se-comparten"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared) (en inglés)
- <a name="espera-plazos-y-cancelación"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation) (en inglés)
- <a name="con-idempotent"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent) (en inglés)

### Frescura y alcance

Consulte [Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope) (en inglés).

Un grupo de solicitudes se cierra cuando se entrega la respuesta de su ejecución: una solicitud que llega a partir de entonces inicia una ejecución nueva. Así, una respuesta tiene como máximo la antigüedad de una ejecución del endpoint. Una solicitud que llega mientras se ejecuta una idéntica recibe la respuesta de esa, aunque entretanto haya habido una escritura: eso es lo que significa agrupar. Para leer lo que un cliente acaba de escribir, envíe una solicitud que no se agrupe, p. ej., haciendo que `key_func` devuelva `None` para ella.

Sin un `storage_backend` de Redis, o con uno cuyo servidor no ejecuta scripts de Lua, las solicitudes se agrupan por bucle de eventos. Con varios procesos de trabajo, cada uno ejecuta el endpoint una vez por cada grupo de solicitudes concurrentes que le llega.

Con uno que los ejecute, un grupo de solicitudes repartido entre varios procesos se cierra en Redis, en un solo script, antes de que cualquiera de ellas reciba la respuesta: una solicitud que llega a partir de entonces, en cualquier proceso, inicia una ejecución nueva. La ejecución publica su respuesta en Redis solo una vez cerrada, después de entregarla, durante 2 segundos, y solo si solicitudes de otros procesos se unieron a ella antes de que se cerrara: solo esas la reciben. Si cerrar la ejecución falla, o tarda más de 100 ms en total (contando cada uno de sus viajes de ida y vuelta, dos más cuando Redis ha perdido el script), la respuesta se entrega igualmente y no se publica nada: las solicitudes de otros procesos que esperaban la ejecución, y una solicitud que se une a ella en Redis antes de que Redis sepa que se cerró, pasan a una ejecución nueva. Esto se cumple mientras Redis conserve sus datos: si su estado retrocede en el tiempo, porque se atrasó su reloj mientras perdía el contador de ejecuciones de un grupo, porque se restauró desde una instantánea (snapshot) más antigua o porque una conmutación por error perdió escrituras que ya había confirmado, una ejecución que ya se entregó puede volver a iniciarse en Redis, y una solicitud que se une a ella recibe esa respuesta. Evite que el reloj del servidor Redis salte hacia atrás (haga que NTP lo ajuste gradualmente, con *slew*) y no restaure desde una instantánea antigua el Redis que usa la agrupación. Mientras Redis falla, cada proceso de trabajo agrupa solo sus propias solicitudes, y dos procesos de trabajo pueden ejecutar cada uno el endpoint para el mismo grupo de solicitudes.

- <a name="limitaciones-de-la-agrupación"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing) (en inglés)

### Entre procesos de trabajo y pods

Consulte [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods) (en inglés).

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

Consulte [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md) (en inglés).

| Compatible | Probado en CI |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, la última 5.x, 6.x y 7.x, y la versión más reciente que permite el rango |
| Servidor Redis 7.x, 8.x | `redis:7-alpine` y `redis:8-alpine`, en modo independiente (standalone) |
| Backends | `RedisBackend` (síncrono) y `AsyncRedisBackend` (`redis.asyncio`) |
| Configuración del cliente | RESP2 y RESP3 (`protocol=2` / `3`), `decode_responses` activado o desactivado |

idemptx usa el cliente que usted le pasa tal como está: nunca cambia su protocolo, sus reintentos, sus tiempos de espera ni su pool. Lo que sigue explica qué significan esos ajustes para idemptx.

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

- **Límite de memoria y desalojo**: cada clave que almacena idemptx tiene un TTL (`key_ttl` para una respuesta en caché, `lock_ttl` para un bloqueo), de modo que, una vez que Redis alcanza `maxmemory`, cualquier `maxmemory-policy` salvo `noeviction` puede desalojarlas, incluidas las políticas `volatile-*`. Una respuesta desalojada permite que un reintento vuelva a ejecutar el endpoint. Un bloqueo desalojado permite que un reintento lo ejecute mientras la primera solicitud todavía lo está ejecutando; la primera solicitud registra `Lost idempotency lock ...` si su endpoint sigue ejecutándose en su siguiente renovación. En una prueba con Redis 7.4 y 8.12 llenos por encima de `maxmemory`, todas las políticas que desalojan desalojaron respuestas almacenadas, y todas salvo `allkeys-lfu` y `volatile-lfu` desalojaron también el bloqueo de una solicitud cuyo endpoint se estaba ejecutando, de modo que un reintento ejecutó el endpoint por segunda vez.

  Por lo tanto, use `maxmemory-policy noeviction` en el Redis que usa idemptx, idealmente un Redis solo para él: la política se aplica a todo el servidor, así que no puede compartirse con una caché que dependa del desalojo. Configure `maxmemory` con margen de sobra por encima de la estimación de [Cómo elegir `key_ttl`](#cómo-elegir-key_ttl), y emita una alerta mucho antes de que `used_memory` (en `INFO memory`) lo alcance; `evicted_keys` (en `INFO stats`) debe mantenerse en 0. Redis usa `noeviction` por defecto, pero un servidor configurado como caché puede no hacerlo, y el grupo de parámetros por defecto de Amazon ElastiCache usa `volatile-lru` ([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)): compruebe `CONFIG GET maxmemory-policy` o la configuración de su servicio.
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

Consulte [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md) (en inglés).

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

Consulte [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock) (en inglés).

El bloqueo es una concesión temporal: dura `lock_ttl` a menos que la solicitud que lo tiene lo renueve a tiempo. idemptx inicia el endpoint solo mientras la concesión de su solicitud es válida, pero una concesión no puede hacer que los efectos secundarios del endpoint ocurran exactamente una vez. Si algo nunca debe ocurrir dos veces (cobrar una tarjeta, enviar un pedido), garantícelo también en el sistema que almacena ese efecto secundario, por ejemplo con una restricción de unicidad sobre la clave de idempotencia (con `key_scope`, sobre la clave junto con la identidad del ámbito, como el ID del inquilino) en la misma transacción de base de datos, o con fencing tokens que compruebe ese sistema.

---

## 📄 Licencia

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
