<!-- source: README.md sha256:c45a7d0b7d49583acb9ea4fe5dc7b3f3a062fed1e5a1dbd0d9127a66229d0af6 -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | **한국어** | [Deutsch](README.de.md)

> 이 문서는 영어판 [README.md](README.md)를 번역한 것입니다. 내용이 서로 다를 경우 영어판이 우선합니다. 자세한 문서(`docs/`)는 영어로만 제공됩니다.

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> FastAPI용 멱등성 키(idempotency key)와 요청 병합(request coalescing): `@idempotent`는 결제 같은 쓰기의 저장된 응답을 같은 `Idempotency-Key`를 가진 재시도에 재생하고, `@coalesce`는 동시에 들어온 동일한 `GET` 요청이 엔드포인트 실행 한 번을 공유하게 합니다.

둘 다 Lua 스크립트를 실행하는 서버의 Redis를 백엔드로 쓸 수 있습니다. `@idempotent`는 락과 캐시된 응답을 Redis에 두고, `@coalesce`는 Redis를 통해 워커와 파드 사이에서 요청을 병합합니다. Redis가 없거나 Redis에 장애가 나면 `@coalesce`는 각 워커 안에서 병합합니다.

---

## ✨ 특징

- ✅ `Idempotency-Key` 헤더를 기본으로 지원
- 🤝 `Idempotency-Key`가 없는 동일한 `GET` 요청이 동시에 들어오면 각 워커 안에서, 또는 Lua 스크립트를 실행하는 Redis를 통해 워커와 파드(pod) 사이에서 엔드포인트 실행 한 번을 공유하게 하는 선택적 `@coalesce`
- 🔒 Redis 기반 락으로 중복 실행 방지
- ⚡️ 동기 및 비동기 백엔드 지원, 자동 감지
- 🧠 요청 시그니처 검증(메서드 + 경로 + 정렬된 쿼리 + 본문, 기본적으로 `Authorization` 및 `Cookie` 헤더 포함)
- 👥 서로 다른 사용자나 테넌트의 키를 분리하는 선택적 `key_scope`
- ⏳ 설정 가능한 `wait_timeout` 동작
- 🔁 캐시에서 응답을 정확히 재생(본문 바이트, 상태 코드, 헤더). dict, list, Pydantic 모델, `response_model` 라우트, 스트리밍이 아닌 모든 `Response`에 적용
- 🚫 기본적으로 5xx 응답은 캐시하지 않으므로, 일시적인 오류 후 재시도가 성공할 수 있음
- 🧵 `async def`와 일반 `def` 엔드포인트 모두에서 동작
- 🔢 테스트 및 로컬 사용을 위한 인메모리 백엔드

---

## 📦 설치

```bash
pip install idemptx
```

Python 3.11 이상과 FastAPI 0.130.0 이상(따라서 Pydantic 2)이 필요하며, redis-py `>=4.5.5,<9`와 AnyIO `>=4.10.0,<5`가 함께 설치됩니다. 지원하는 Redis 서버와 주의해야 할 클라이언트 설정은 [Redis 호환성](#-redis-호환성)을 참고하십시오.

---

## 🚀 빠른 시작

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

> ⚠️ 엔드포인트에는 `Request` 타입 어노테이션이 붙은 매개변수가 필요합니다. 이름은 무엇이든 상관없습니다(예: `req: Request`).

클라이언트는 작업마다 새로운 무작위 값(예: UUID v4)을 `Idempotency-Key` 헤더로 보내고, 그 작업을 재시도할 때마다 같은 키로 같은 요청을 보냅니다. 키를 예측할 수 있는 값으로 하면 안 되는 이유는 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)(영문)의 ‘Isolation between users’를 참고하십시오.

위의 클라이언트는 redis-py의 기본값으로 생성됩니다. 운영 환경에서는 연결 타임아웃, 읽기 타임아웃, 재시도 횟수의 상한을 직접 설정하십시오. [Redis 호환성](#-redis-호환성)을 참고하십시오.

---

## 💡 예제

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments)는 Docker Compose에서 Redis와 함께 실행되는 결제 API로, 문서가 결제에 권장하는 설정을 사용합니다. `docker compose up --build`로 시작한 다음, 데모인 `python3 client.py`를 실행하십시오. 데모는 결제를 재시도하고, 그 멱등성 키를 다른 결제에 재사용하고, 아직 처리 중인 결제를 재시도하고, 멱등성 키 없이 결제를 보낸 뒤, 각 응답과 각 결제가 몇 번 청구되었는지를 출력합니다. 예제의 README는 각 응답과 각 설정을 설명합니다.

---

## 📚 문서

이 README는 개요입니다. 자세한 내용은 [`docs/`](https://github.com/pypy-riley/idemptx/blob/main/docs/README.md)(영문)의 각 페이지에 있으며, 이 페이지들은 영어로만 제공됩니다.

| 페이지 | 내용 |
|---|---|
| [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)(영문) | `@idempotent`의 모든 옵션, `key_ttl` 선택하기, 락, 스토리지 장애, 로깅 |
| [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)(영문) | 서로 다른 사용자나 테넌트의 키를 분리하기 |
| [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)(영문) | `@coalesce`: 동시에 들어온 동일한 요청이 엔드포인트 실행 한 번을 공유하게 하기 |
| [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)(영문) | 지원 버전, ACL 권한, 클라이언트의 타임아웃과 재시도, 메모리와 축출 |
| [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)(영문) | 무엇이 캐시되고 재생되는지, 사용자 간 격리, 락이 보장하지 않는 것 |

---

## 🚦 오류 응답

`@idempotent`는 예외를 발생시켜 문제를 알립니다. `install_exception_handlers(app)` 함수는 IETF 초안 [The Idempotency-Key HTTP Header Field](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/)가 권장하는 상태 코드로 이 예외들에 응답하는 핸들러를 등록합니다. 이를 등록하지 않으면 FastAPI는 이 예외들을 처리되지 않은 오류로 취급하고, 클라이언트는 `500 Internal Server Error`를 받습니다.

| 상황 | 예외 | 상태 | 추가 헤더 |
|---|---|---|---|
| `Idempotency-Key` 헤더 누락(그리고 `required=True`) | `MissingKeyException` | `400` | |
| 시그니처가 다른 요청에 키를 재사용(그리고 `validate_signature=True`) | `ConflictRequestException` | `422` | |
| 다른 요청이 아직 키를 처리 중 | `RequestInProgressException` | `409` | `Retry-After: 1` |

본문은 FastAPI의 일반적인 오류 형식을 따릅니다(예: `{"detail": "Missing Idempotency-Key"}`). 모든 예외는 `status_code`, `detail`, `headers`도 제공하므로, 이를 이용해 응답을 직접 구성할 수 있습니다.

`key_scope`가 발생시킨 `HTTPException`은 그대로 클라이언트에 전달됩니다. 그 밖의 예외를 발생시키거나, 유효한 스코프(공백이 아니고 UTF-8로 인코딩할 수 있는 문자열)가 아닌 값을 반환하면, 요청은 `RuntimeError`로 실패하며, 핸들러 설치 여부와 관계없이 `500`이 됩니다. [`key_scope`로 사용자 또는 테넌트별로 키 분리하기](#key_scope로-사용자-또는-테넌트별로-키-분리하기)를 참고하십시오.

요청은 그 키에 저장된 응답과 비교됩니다. 따라서 그 키를 가진 첫 번째 요청이 아직 실행 중일 때 보낸 다른 요청은 `422`가 아니라 `409`를 받습니다(`wait_timeout`을 설정한 경우에는 대기합니다). `422`를 받는 것은 첫 번째 응답이 저장된 뒤입니다. 그 응답이 캐시되지 않는 경우(`cache_status_codes` 참고), 그 요청은 대신 새 요청으로 실행됩니다.

> ⚠️ 0.3.0의 동작 변경: 다른 요청에 재사용된 키는 **422**가 됩니다. 0.2.x에는 핸들러가 없었고, 이 프로젝트의 자체 테스트는 이를 409로 매핑했습니다. 409를 유지하려면 `ConflictRequestException`에 대한 핸들러를 직접 등록하십시오.

이 예외들 중 하나에 대해 직접 등록한 핸들러는 `install_exception_handlers`가 등록한 핸들러보다 우선합니다. 이 예외들의 기본 클래스인 `IdempotencyException`에 대한 핸들러는 `install_exception_handlers(app)` 함수를 호출한 뒤에 등록한 경우에만 우선합니다. 그 전에 등록하면 대체됩니다. `Retry-After` 값을 바꾸려면 `RequestInProgressException.default_retry_after`(초 단위)를 설정하십시오.

---

## 🔧 고급 사용법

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

이 예제는 모든 옵션을 `idempotent()`의 매개변수 순서대로 나열합니다. 마지막 옵션인 `key_scope`는 이름으로만 전달할 수 있습니다. `user_scope`는 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)(영문)에 있는 것과 같은 함수를 나타냅니다.

`storage_backend`는 필수입니다. 나머지 옵션과 각각의 기본값은 다음과 같습니다(위 예제는 그중 몇 개를 다른 값으로 설정합니다).

| 옵션 | 기본값 | 제어하는 것 |
|---|---|---|
| `key_ttl` | `3600` | 캐시된 응답의 수명(초). |
| `required` | `True` | 요청에 `Idempotency-Key`가 반드시 있어야 하는지 여부. `False`이면 `@idempotent`는 키가 없는 요청에 대해 락을 획득하지 않고 응답도 캐시하지 않습니다. |
| `wait_timeout` | `0` | 같은 키의 락을 다른 요청이 보유하고 있을 때 요청이 최대 얼마나 기다리는지(초). `0`은 기다리지 않습니다. |
| `validate_signature` | `True` | 요청의 해시(메서드, 경로, 쿼리 매개변수, 본문, `signature_headers`)를 그 키에 저장된 해시와 비교할지 여부. |
| `signature_headers` | `('authorization', 'cookie')` | 해시에 포함되는 요청 헤더. |
| `cache_status_codes` | `range(100, 500)` | 응답이 캐시 대상이 될 수 있는 상태 코드. 기본값에는 5xx가 포함되지 않습니다. |
| `lock_ttl` | `30` | 요청이 자신의 키에 대해 보유하는 락의 수명(초). 요청이 락의 갱신을 시도하므로, 엔드포인트는 `lock_ttl`보다 오래 실행될 수 있습니다. |
| `on_cache_error` | `'hold_lock'` | 응답 저장이 확인되지 않았을 때 요청이 자신의 락을 어떻게 처리하는지. `'hold_lock'`은 `lock_ttl`이 만료될 때까지 락을 유지하려고 시도하고, `'release_lock'`은 즉시 해제하려고 시도합니다. |
| `key_scope` | `None` | 요청의 스코프를 반환하는 함수. 스코프는 인증된 사용자나 테넌트의 ID 같은 것입니다. `None`이면 요청에 스코프가 없습니다. |

각 옵션에 대한 자세한 설명은 [Advanced Usage](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md)(영문)를 참고하십시오.

### `key_ttl` 선택하기

`key_ttl`은 캐시된 응답의 수명입니다. 응답이 더 이상 캐시에 없을 때 같은 `Idempotency-Key`를 다시 사용하는 요청은 엔드포인트를 다시 실행할 수 있으므로, 클라이언트가 요청을 다시 보낼 수 있는 시간보다 긴 `key_ttl`을 고르십시오. 기본값은 1시간이며, 결제나 주문처럼 두 번 실행되어서는 안 되는 작업에는 24시간을 권장합니다. [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)(영문)은 그 이유를 설명하고, `key_ttl`에 필요한 Redis 메모리를 추정합니다.

### `key_scope`로 사용자 또는 테넌트별로 키 분리하기

`key_scope`가 없으면 메서드, 경로, `Idempotency-Key`가 같은 요청은 누가 보냈든 하나의 락과 하나의 캐시된 응답을 공유합니다. `key_scope`에는 요청의 스코프를 반환하는 함수를 전달합니다. 스코프는 문자열이며, 예를 들어 인증된 사용자를 나타내는 `user-v1:<id>`입니다. 스코프가 다른 요청은 락이나 캐시된 응답을 절대 공유하지 않습니다.

- **인증되고 안정적인 신원을 반환하십시오.** 스코프는 인증이 검증한 것에서 도출하고, 클라이언트가 마음대로 설정할 수 있는 것에서는 절대 도출하지 마십시오. 재시도할 때마다 같고 다른 사람에게 절대 할당되지 않는 ID를 사용하십시오. 요청에 신원이 없으면 예외를 발생시키고, 공유 값으로 폴백하지 마십시오.
- **각 요청의 인증과 인가는 의존성이나 미들웨어에서 하십시오.** 엔드포인트 본문에서 하면 안 됩니다. 재생된 응답을 받는 요청과 `@coalesce`가 공유하는 응답을 받는 요청에서는 엔드포인트가 실행되지 않습니다. 스코프는 요청을 묶을 뿐이며, 요청을 인가하지 않습니다.

[Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)(영문)에는 예제, 이 함수의 모든 규칙, 그리고 `key_scope`를 켜거나 바꾸거나 끄기 전에 해야 할 일이 있습니다.

### 락과 동시성

요청은 엔드포인트를 실행하기 전에 자신의 키에 대한 락을 획득하고, 엔드포인트가 실행되는 동안 주기적으로 락의 갱신을 시도하므로, 엔드포인트는 `lock_ttl`보다 오래 실행될 수 있습니다. [Lock and concurrency](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#lock-and-concurrency)(영문)는 락이 만료될 때, 요청이 취소될 때, 클라이언트의 연결이 끊길 때 어떤 일이 일어나는지 설명합니다. 락은 리스이며, 엔드포인트의 부수 효과가 정확히 한 번만 일어난다는 보장이 아닙니다. [락의 알려진 제한 사항](#락의-알려진-제한-사항)을 참고하십시오.

### 스토리지 장애

스토리지 백엔드 호출이 예외를 발생시키면, idemptx는 그 결과를 실패가 아니라 알 수 없는 것으로 다룹니다. 명령은 실행되었고 회신만 유실되었을 수 있기 때문입니다. 응답 저장이 확인되지 않은 경우에도 클라이언트는 응답을 받을 수 있으며, `on_cache_error`는 요청이 락을 아직 보유하고 있을 때 그 락을 어떻게 처리하려고 시도하는지만 제어합니다. [Storage failures](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#storage-failures)(영문)는 각 경우를 설명합니다.

### 로깅

idemptx는 유실된 것으로 확인된 락, 확인하지 못한 캐시 쓰기, 유효하지 않은 스코프처럼 주의가 필요한 사항을 `idemptx` 로거와 그 하위 로거의 경고와 오류로 알립니다. [Logging](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#logging)(영문)에는 로깅을 설정하지 않은 애플리케이션을 위한 최소한의 설정이 있습니다.

---

## 🤝 Idempotency-Key가 없는 동시 요청 병합하기

`@coalesce()`를 사용하면 `Idempotency-Key`가 없는 동일한 `GET` 및 `HEAD` 요청이 동시에 들어올 때, 그 요청들이 엔드포인트 실행 한 번을 공유할 수 있습니다. 그중 하나가 엔드포인트를 실행하는 동안 같은 키를 가진 다른 요청은 엔드포인트를 다시 실행하는 대신, 기다렸다가 그 응답의 복사본을 받을 수 있습니다. 보고서나 다른 서비스 호출처럼 실행이 느리거나 비용이 큰 엔드포인트에, 많은 클라이언트가 같은 것을 동시에 요청하는 경우를 위한 것입니다. 라우트별로 선택해서 켜는(opt-in) 기능입니다.

- **캐시도 아니고, 쓰기의 중복을 제거하는 방법도 아닙니다.** 결제 같은 쓰기가 두 번 일어나는 것은 막을 수 없습니다. 쓰기를 재시도할 때는 `@idempotent`를 사용하십시오.
- **최선의 노력(best effort)입니다.** 응답을 공유할 수 없거나, 기다리던 실행이 예외를 발생시켰거나, 자신의 `wait_timeout`이 다 지나면, 기다리던 요청이 엔드포인트를 직접 실행할 수도 있습니다. 이 중 어떤 경우에도 `@coalesce`가 자체 오류를 만들어 내지는 않습니다.
- **각 이벤트 루프 안에서 동작합니다.** 이는 대개 각 워커 프로세스 안에서라는 뜻입니다. 서버가 Lua 스크립트를 실행하는 Redis `storage_backend`를 쓰면, 병합(coalesce)의 범위를 여러 워커와 파드로 넓힐 수 있습니다. [Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)(영문)를 참고하십시오.
- **읽기는 겹치는 쓰기를 반영하지 못할 수 있습니다.** 클라이언트가 방금 쓴 데이터를 읽으려면 병합되지 않는 요청을 보내십시오.
- **응답을 바꾸는 것은 모두 키에 남겨 두십시오.** 기본적으로 키에는 모든 요청 헤더와 쿼리 문자열이 들어갑니다. 응답이 의존하는 헤더(`ignore_headers`)나 쿼리 매개변수(`key_func`)를 제외하지 마십시오. 쿼리에 들어 있는 자격 증명도 마찬가지입니다. 헤더에 없는 신원은 `key_scope`로 키에 넣으십시오. `public=True`는 오류 응답을 포함해 모든 사람에게 같은 응답에만 사용하십시오.
- **프로세스 간에 병합할 때 `namespace`는 idemptx가 볼 수 없는 차이를 구분해야 합니다.** 애플리케이션, 그 데이터 소스, 배포의 리전과 환경, 응답 형식의 버전이 그것입니다.

나머지 내용은 [Coalescing concurrent requests without an Idempotency-Key](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md)(영문)에 있습니다. 각 절은 다음과 같습니다.

- <a name="하는-일과-하지-않는-일"></a>[What it does, and what it does not](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#what-it-does-and-what-it-does-not)(영문)
- <a name="예제"></a>[Example](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#example)(영문)
- <a name="어떤-요청이-같은가"></a>[Which requests are the same](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-requests-are-the-same)(영문)
- <a name="어떤-응답이-공유되는가"></a>[Which responses are shared](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#which-responses-are-shared)(영문)
- <a name="대기-기한-취소"></a>[Waiting, deadlines and cancellation](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#waiting-deadlines-and-cancellation)(영문)
- <a name="idempotent와-함께-쓰기"></a>[With `@idempotent`](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#with-idempotent)(영문)
- <a name="최신성과-범위"></a>[Freshness and scope](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#freshness-and-scope)(영문)
- <a name="병합의-제한-사항"></a>[Limitations of coalescing](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#limitations-of-coalescing)(영문)
- <a name="워커와-파드-간-병합"></a>[Across workers and pods](https://github.com/pypy-riley/idemptx/blob/main/docs/coalescing.md#across-workers-and-pods)(영문)

---

## 🔀 비동기 Redis 백엔드

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

이 클라이언트도 redis-py의 기본값으로 생성됩니다. 운영 환경에서 설정해야 할 것은 [Redis 호환성](#-redis-호환성)을 참고하십시오.

---

## 🧩 Redis 호환성

| 지원 | CI에서 테스트 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, 최신 5.x·6.x·7.x, 그리고 범위가 허용하는 최신 릴리스 |
| Lua 스크립트를 실행하는 Redis 서버 7.x, 8.x | `redis:7-alpine` 및 `redis:8-alpine`, 단독(standalone) 구성 |
| 백엔드 | `RedisBackend`(동기) 및 `AsyncRedisBackend`(`redis.asyncio`) |
| 클라이언트 설정 | RESP2 및 RESP3(`protocol=2` / `3`), `decode_responses` 켜기 또는 끄기 |

idemptx는 전달받은 클라이언트를 설정하지 않습니다. 프로토콜, 재시도, 타임아웃, 연결 풀은 idemptx를 쓰는 쪽에서 정합니다. 따라서 다음 사항은 직접 설정해야 합니다.

- **타임아웃과 재시도.** `socket_connect_timeout`, `socket_timeout`, 그리고 횟수에 상한이 있는 `retry`를 클라이언트에 직접 설정하십시오. 그 값은 실패하는 명령이 모든 재시도를 포함해 `lock_ttl / 3`(기본 `lock_ttl`에서는 10초) 안에 충분히 여유 있게 끝나도록 고르십시오. redis-py의 기본값은 버전마다 다르며, 일부 기본값에서는 명령이 무한정 기다릴 수 있습니다. ‘빠른 시작’과 ‘비동기 Redis 백엔드’의 클라이언트는 그 기본값을 그대로 사용합니다.
- **메모리.** idemptx가 사용하는 Redis에는 `maxmemory-policy noeviction`을 사용하십시오. 다른 정책은 Redis가 `maxmemory`에 이르면 락과 캐시된 응답을 축출할 수 있습니다. `maxmemory`는 넉넉한 여유를 두고 설정하고, 메모리가 바닥나기 훨씬 전에 경보가 울리게 하십시오. `noeviction`에서는 가득 찬 Redis가 대신 새 락과 응답을 거부합니다.
- **테스트하지 않았고 지원하지 않는 것**: Redis Cluster, Redis Sentinel, TLS(`rediss://`), hiredis 파서, 클라이언트 측 캐싱. 백엔드의 `prefix`에는 `{`와 `}`를 쓰지 마십시오.

Redis는 응답의 본문과 헤더를 저장하며 거기에는 `Set-Cookie`가 포함될 수 있으므로, Redis에 대한 접근을 제한하십시오. [Redis Compatibility](https://github.com/pypy-riley/idemptx/blob/main/docs/redis-compatibility.md)(영문)에는 각 항목의 세부 사항, 그런 클라이언트의 설정 예제, idemptx에 필요한 ACL 권한이 있습니다. [Choosing `key_ttl`](https://github.com/pypy-riley/idemptx/blob/main/docs/advanced-usage.md#choosing-key_ttl)(영문)은 확보해야 할 메모리를 추정합니다. [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)(영문)에는 직접 만든 스토리지 백엔드가 따라야 하는 계약이 있습니다.

---

## 🔖 인메모리 백엔드(테스트 전용)

```python
from idemptx.backend import InMemoryBackend

backend = InMemoryBackend()

@app.post('/example')
@idempotent(storage_backend=backend)
async def create_something(request: Request):
    return {'ok': True}
```

> 참고: 다중 프로세스 환경이나 운영 환경에는 적합하지 않습니다.

---

## 🔐 응답 헤더

| 헤더 | 설명 |
|---|---|
| `Idempotency-Key` | 클라이언트에 그대로 돌려줌 |
| `X-Idempotency-Signature` | 충돌 감지를 위한 요청 해시(`validate_signature=False`일 때는 추가되지 않음) |
| `X-Idempotency-Status` | `"hit"`(캐시에서 재생) 또는 `"new"` |

재생된 응답에는 저장될 때의 헤더가 붙어 있으므로, `validate_signature`를 끄기 전에 저장된 응답이라면 `X-Idempotency-Signature`가 붙어 있을 수 있습니다.

---

## ❗️제한 사항

- **모든 재시도가 첫 번째 응답을 받는 것은 아닙니다.** 기본적으로 5xx 응답은 캐시되지 않으며, 발생한 예외, `StreamingResponse`, `FileResponse`는 `cache_status_codes`를 어떻게 설정하든 절대 캐시되지 않습니다. 응답이 캐시되지 않았다면, 재시도가 그 작업과 부수 효과를 되풀이하는 것에 대비하십시오.
- **`key_scope`가 없으면 메서드, 경로, `Idempotency-Key`가 같은 요청은 누가 보냈든 하나의 락과 하나의 캐시된 응답을 공유합니다.** 시그니처 검사를 켠 채로 두고(`validate_signature=True`, 기본값), 누가 요청하는지를 나타내는 헤더와 응답이 의존하는 헤더를 모두 `signature_headers`에 넣으십시오. 기본값에는 `authorization`과 `cookie`만 있습니다.
- **업그레이드나 `key_scope`의 변경은 저장 키나 시그니처를 바꿀 수 있습니다.** 0.2.x가 그 이후 버전과 같은 요청을 동시에 처리해서는 안 됩니다. [변경 내역의 업그레이드 절차](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)를 따르십시오. 서버나 미들웨어가 모두 소문자가 아닌 헤더 이름을 애플리케이션에 넘긴다면, 0.4.1 이전 버전에서 업그레이드하기 전에 [변경 내역의 0.4.0에서 업그레이드하기 안내](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)를 읽으십시오. 엔드포인트에 `key_scope`를 설정하거나, 그것이 반환하는 값을 바꾸거나, 그것을 제거하기 전에는 [Isolating keys per user or tenant (`key_scope`)](https://github.com/pypy-riley/idemptx/blob/main/docs/key-scope.md)(영문)를 읽으십시오.

나머지 내용은 [Limitations](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md)(영문)에 있습니다.

### 락의 알려진 제한 사항

`Idempotency-Key`가 있다고 해서 엔드포인트의 부수 효과가 정확히 한 번만 일어나는 것은 아닙니다. 락은 리스입니다. 락을 보유한 요청이 제때 갱신하지 않으면 `lock_ttl` 동안만 유지되며, 엔드포인트가 실행되는 동안 유실될 수 있습니다(Redis가 재시작하거나 페일오버하거나 락을 축출할 때, 또는 프로세스나 그 연결이 멈출 때). 그러면 첫 번째 요청이 아직 실행 중이더라도 재시도가 엔드포인트를 다시 실행할 수 있습니다. 절대 두 번 일어나서는 안 되는 일(카드 결제, 주문 발송)이라면, 그 일을 기록하는 시스템에서도 이를 강제하십시오. 예를 들어 같은 데이터베이스 트랜잭션 안에서 그 작업의 ID에 고유 제약 조건을 적용할 수 있습니다. [Known limitations of the lock](https://github.com/pypy-riley/idemptx/blob/main/docs/limitations.md#known-limitations-of-the-lock)(영문)에 각 경우가 나와 있습니다.

---

## 📄 라이선스

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
