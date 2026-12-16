<!-- source: README.md sha256:5465f5690550df8d84a6c557c3691a1e6659c1ebbb741ebf20f1da2fb8f16d2b -->

[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md) | [Español](README.es.md) | [日本語](README.ja.md) | **한국어** | [Deutsch](README.de.md)

> 이 문서는 영어판 [README.md](README.md)를 번역한 것입니다. 내용이 서로 다를 경우 영어판이 우선합니다.

# 🧹 idemptx

[![CI](https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/ci.yml?branch=main&event=push&label=CI)](https://github.com/pypy-riley/idemptx/actions/workflows/ci.yml?query=branch%3Amain+event%3Apush)
[![Coverage](https://img.shields.io/codecov/c/github/pypy-riley/idemptx)](https://app.codecov.io/gh/pypy-riley/idemptx)
[![PyPI - Version](https://img.shields.io/pypi/v/idemptx?color=blue)](https://pypi.org/project/idemptx/)
[![Downloads](https://img.shields.io/pepy/dt/idemptx?label=downloads)](https://pepy.tech/projects/idemptx)
[![Python versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](https://github.com/pypy-riley/idemptx/blob/main/.github/workflows/ci.yml)
[![Typed](https://img.shields.io/badge/types-typed-blue)](https://peps.python.org/pep-0561/)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

> 결제 및 안전하게 재시도할 수 있어야 하는 API를 위해 설계된, 백엔드를 교체할 수 있는 FastAPI용 최소한의 멱등성(idempotency) 데코레이터입니다.

중복 제거, 분산 락, 응답 캐싱을 위한 백엔드로 Redis를 지원합니다.

---

## ✨ 특징

- ✅ `Idempotency-Key` 헤더를 기본으로 지원
- 🔒 Redis 기반 락으로 중복 실행 방지
- ⚡️ 동기 및 비동기 백엔드 지원, 자동 감지
- 🧠 요청 시그니처 검증(메서드 + 경로 + 정렬된 쿼리 + 본문, 기본적으로 `Authorization` 및 `Cookie` 헤더 포함)
- 👥 서로 다른 사용자나 테넌트의 키를 분리하는 선택적 `key_scope`
- 🤝 `Idempotency-Key`가 없는 동일한 `GET` 요청이 동시에 들어오면 각 워커 안에서, 또는 Lua 스크립트를 실행하는 Redis를 통해 워커와 파드(pod) 사이에서 엔드포인트 실행 한 번을 공유하게 하는 선택적 `@coalesce`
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

Python 3.10 이상이 필요하며, redis-py `>=4.5.5,<9`가 함께 설치됩니다. 지원하는 Redis 서버와 주의해야 할 클라이언트 설정은 [Redis 호환성](#-redis-호환성)을 참고하십시오.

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

클라이언트는 작업마다 새로운 무작위 값(예: UUID v4)을 `Idempotency-Key` 헤더로 보내고, 그 작업을 재시도할 때마다 같은 키로 같은 요청을 보냅니다. 키를 예측할 수 있는 값으로 하면 안 되는 이유는 ‘제한 사항’의 ‘사용자 간 격리’를 참고하십시오.

---

## 💡 예제

[`examples/payments`](https://github.com/pypy-riley/idemptx/tree/main/examples/payments)는 Docker Compose에서 Redis와 함께 실행되는 결제 API로, 이 문서가 결제에 권장하는 설정을 사용합니다. `docker compose up --build`로 시작한 다음, 데모인 `python3 client.py`를 실행하십시오. 데모는 결제를 재시도하고, 그 멱등성 키를 다른 결제에 재사용하고, 아직 처리 중인 결제를 재시도하고, 멱등성 키 없이 결제를 보낸 뒤, 각 응답과 각 결제가 몇 번 청구되었는지를 출력합니다. 예제의 README는 각 응답과 각 설정을 설명합니다.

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

이 예제는 모든 옵션을 `idempotent()`의 매개변수 순서대로 나열합니다. 마지막 옵션인 `key_scope`는 이름으로만 전달할 수 있습니다. `user_scope`는 [`key_scope`로 사용자 또는 테넌트별로 키 분리하기](#key_scope로-사용자-또는-테넌트별로-키-분리하기)에 있는 것과 같은 함수를 나타냅니다.

- `key_ttl`(기본값 `3600`, 즉 1시간): 완료된 응답이 재생을 위해 캐시에 남아 있는 시간(초)입니다. 0보다 커야 합니다. [`key_ttl` 선택하기](#key_ttl-선택하기)를 참고하십시오.
- `wait_timeout`(기본값 `0`): 다른 요청이 같은 키의 락을 보유하고 있을 때, 최대 이 시간(초)만큼 기다립니다(0.1초마다 확인). 그 요청의 캐시된 응답이 나타나는 즉시 재생하며, 그 요청이 응답을 캐시하지 않고 키를 해제하면(실패했거나 그 응답이 캐시되지 않는 경우) 이 요청이 키를 넘겨받아 엔드포인트를 실행합니다. `0`은 즉시 `RequestInProgressException`(409)으로 응답하며, 다른 요청이 여전히 락을 보유한 상태에서 대기가 끝난 경우에도 마찬가지입니다.
- `validate_signature`(기본값 `True`): 요청의 해시를 그 키에 저장된 해시와 비교하고, 서로 다르면 `ConflictRequestException`(422)을 발생시킵니다. 해시는 메서드, 경로, 이름순으로 정렬된 쿼리 매개변수, 원시 본문 바이트, `signature_headers`에 나열된 헤더를 포함합니다. `False`이면 해시를 계산하지 않으며, 키를 재사용하는 모든 요청은 누가 보냈든 캐시된 응답을 받습니다(`key_scope`를 사용하면 스코프가 같은 모든 요청).
- `signature_headers`(기본값 `('authorization', 'cookie')`): 시그니처에 포함되는 요청 헤더입니다(대소문자 구분 없음). 기본값에서는 다른 자격 증명(다른 사용자의 토큰이나 세션 쿠키)으로 키를 재사용한 요청이 첫 번째 응답 대신 422를 받습니다. 단, `key_scope`가 두 요청에 서로 다른 스코프를 주면 두 번째 요청은 새 요청으로 실행됩니다. 같은 자격 증명을 보내는 사용자들, 예를 들어 팀이 공유하는 API 키를 쓰는 사용자들은 시그니처도 같습니다. 이 목록을 줄이기 전에 아래 ‘제한 사항’의 ‘사용자 간 격리’를 읽고, 클라이언트가 인증에 사용하는 다른 헤더가 있다면 추가하십시오. 단일 문자열이 아니라 이름의 시퀀스여야 합니다.
- `cache_status_codes`(기본값 `range(100, 500)`, 즉 5xx를 제외한 전부): 응답이 캐시되고 재생되는 상태 코드입니다. 다른 상태의 응답도 반환되지만 캐시되지 않으므로, 같은 키로 재시도하면 엔드포인트가 다시 실행됩니다. 예를 들어 `range(200, 300)`은 성공 응답만 캐시하고, `range(100, 600)`은 모든 응답을 캐시합니다.
- `lock_ttl`(기본값 `30`): 엔드포인트가 실행되는 동안 요청이 키에 대해 보유하는 락의 수명(초, 0보다 큼)입니다. 락은 요청이 작업하는 동안 `lock_ttl / 3`초마다 갱신되므로, 엔드포인트는 `lock_ttl`보다 오래 실행될 수 있습니다. `lock_ttl`은 비정상 종료되거나 멈춘 프로세스가 키를 막아 두는 시간의 상한일 뿐입니다. 그 시간이 지나면 같은 키로 재시도할 때 엔드포인트가 다시 실행됩니다.
- `on_cache_error`(기본값 `'hold_lock'`): 엔드포인트가 캐시할 응답을 반환했지만 그 저장이 확인되지 않았을 때(백엔드가 예외를 발생시켰거나 그 사이에 요청이 취소된 경우, 아래 ‘스토리지 장애’ 참고) 락을 어떻게 처리할지 정합니다. `'hold_lock'`은 `lock_ttl`이 만료될 때까지 락을 유지하려고 시도하므로, 그 기간의 재시도는 엔드포인트를 다시 실행하는 대신 `RequestInProgressException`(409)을 받습니다. `'release_lock'`은 즉시 락을 해제하려고 시도합니다(fail-open: 응답이 실제로 저장된 경우가 아니면 재시도가 엔드포인트를 다시 실행합니다). 둘 다 이 요청이 아직 보유하고 있는 락에만 작용합니다.
- `required`(기본값 `True`): `False`이면 `Idempotency-Key` 헤더가 없는 요청은 `MissingKeyException`(400)을 발생시키는 대신, 락도 캐시도 없이 평소대로 엔드포인트를 실행합니다.
- `key_scope`(기본값 `None`, 키워드 전용): 요청을 받아 그 스코프를 반환하는 함수입니다. 스코프는 공백이 아니고 UTF-8로 인코딩할 수 있는 문자열로, 예를 들어 인증된 사용자나 테넌트의 ID입니다. 스코프가 다른 요청은 락이나 캐시된 응답을 절대 공유하지 않습니다. `Idempotency-Key`가 있는 요청마다 한 번 호출됩니다. `None`이면 키는 이 옵션을 쓰지 않을 때와 같습니다. [`key_scope`로 사용자 또는 테넌트별로 키 분리하기](#key_scope로-사용자-또는-테넌트별로-키-분리하기)를 참고하십시오.

### `key_ttl` 선택하기

재시도는 응답이 캐시되어 있는 동안, 즉 첫 번째 요청이 응답을 저장한 뒤 `key_ttl`초 동안만 저장된 응답을 받습니다. 그 뒤에 같은 `Idempotency-Key`로 보낸 요청은 새 요청으로서 엔드포인트를 다시 실행합니다. 클라이언트가 요청을 다시 보낼 수 있는 시간보다 긴 `key_ttl`을 고르십시오.

- 기본값인 1시간은 클라이언트의 자동 재시도와, 짧은 장애 뒤에 다시 보낸 요청(예: 몇 분 동안 연결이 끊겼던 클라이언트가 보낸 요청)을 포괄합니다.
- 결제와 주문처럼 두 번 실행되면 안 되는 작업에는 24시간을 사용하고, 아래와 같이 그만큼의 Redis 메모리를 확보하십시오. 비교하자면, Stripe의 API v1은 최소 24시간이 지난 멱등성 키를 삭제하며([Idempotent requests](https://docs.stripe.com/api/idempotent_requests)), Powertools for AWS Lambda의 멱등성 유틸리티는 기본적으로 레코드를 1시간 동안 보관합니다([Adjusting expiration window](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/#adjusting-expiration-window)).

`key_ttl`은 엔드포인트마다 설정하므로, 더 긴 `key_ttl`이 필요한 엔드포인트만 그만큼 메모리를 더 씁니다.

```python
@app.post('/payments')
@idempotent(storage_backend=redis_backend, key_ttl=24 * 60 * 60)  # 24 hours
async def create_payment(request: Request):
    return {'status': 'paid'}
```

**메모리**: Redis는 최근 `key_ttl`초 동안 캐시된 모든 응답을 보관하므로, 응답들이 차지하는 메모리는 대략 다음과 같습니다.

```text
memory ≈ responses cached per second × memory per response × key_ttl
```

응답을 저장하는 요청만 세십시오. 재생과, 캐시되지 않는 응답(`cache_status_codes` 참고)은 메모리를 차지하지 않습니다. 트래픽이 변한다면, 비율에 `key_ttl`을 곱하는 대신 길이가 `key_ttl`인 가장 바쁜 구간에 캐시되는 응답 수를 세십시오. 캐시된 응답은 본문보다 많은 메모리를 차지합니다. idemptx는 본문을 base64로 인코딩해 저장하므로 크기가 4/3배가 되고, 이를 상태 코드, 헤더, 요청 시그니처와 함께 JSON 레코드에 담으며, Redis는 키마다 자체 오버헤드를 더합니다. Redis 7.4와 8.12에서 측정한 결과, 본문이 4 KB 이하인 응답은 본문의 4/3에 최대 약 1 KB를 더한 값이었습니다. 예를 들어 2 KB JSON 본문은 3.6~3.8 KB를 차지합니다. 더 큰 응답은 그보다 더 많이 차지했습니다. Redis의 메모리 할당자가 각 값을 자신의 크기 클래스(size class) 중 하나로 올림하기 때문이며, 6 KB 본문은 본문의 4/3에 2.1 KB를, 64 KB 본문은 10.8 KB를 더한 값이었습니다. 응답이 실제로 차지하는 양을 보려면, idemptx가 저장하는 키(기본 접두사에서는 `idempotency:cache:{...}`) 몇 개에 `MEMORY USAGE`를 실행하십시오.

본문이 2 KB이고 응답 하나를 4 KB로 셀 때(1 KB = 1024바이트, 1 MB = 1024 KB, 1 GB = 1024 MB):

| 초당 캐시되는 응답 수 | `key_ttl=300`(5분) | `key_ttl=3600`(1시간, 기본값) | `key_ttl=86400`(24시간) |
|---|---|---|---|
| 1 | 1.2 MB | 14 MB | 338 MB |
| 10 | 12 MB | 141 MB | 3.3 GB |
| 100 | 117 MB | 1.4 GB | 33 GB |

락이 더하는 메모리는 적습니다. 처리 중인 요청마다 작은 키 하나입니다. 추정치보다 넉넉한 여유를 Redis에 두고, Redis가 idemptx의 키를 축출하지 않게 하십시오. [Redis 호환성](#-redis-호환성)의 ‘메모리 한도와 축출’을 참고하십시오.

> ⚠️ 0.3.0의 동작 변경: 0.2.x는 기본적으로 응답을 300초 동안 보관했으며, 첫 번째 릴리스 후보인 0.3.0rc1도 마찬가지였습니다. 새 기본값에서는 업그레이드 후 1시간 안에 Redis가 보관하는 캐시된 응답이 최대 12배가 됩니다. 그만큼의 공간이 있는지 확인하거나, `key_ttl=300`을 전달해 이전 기본값을 유지하십시오.

### `key_scope`로 사용자 또는 테넌트별로 키 분리하기

`key_scope`가 없으면 요청은 메서드, 경로, `Idempotency-Key` 아래에 저장되므로, 같은 키를 보낸 두 사용자의 요청은 하나의 락과 하나의 캐시된 응답을 공유합니다. 두 번째 사용자가 첫 번째 사용자의 응답을 받지 못하도록 막는 것은 시그니처 검사뿐입니다(‘제한 사항’의 ‘사용자 간 격리’ 참고). `key_scope`를 사용하면 각 요청은 그 스코프(scope) 아래에도 저장됩니다. 스코프는 인증된 사용자나 테넌트의 ID처럼, 여러분의 함수가 요청에 대해 반환하는 문자열입니다. 스코프가 다른 요청은 시그니처와 관계없이 락이나 캐시된 응답을 절대 공유하지 않습니다. 각 사용자나 테넌트는 자신의 키마다 엔드포인트를 한 번 실행하고, 자신의 응답을 받습니다.

이 함수는 `Request`만 받고 다른 것은 받지 않습니다. idemptx는 `Idempotency-Key`가 있는 요청마다, 미들웨어와 엔드포인트의 의존성이 실행된 후, 캐시를 읽거나 락을 획득하기 전에 이 함수를 한 번 호출합니다. FastAPI는 이 함수의 매개변수를 해석하지 않으므로, 함수는 자신의 의존성을 선언할 수 없습니다. 함수는 인증이 이미 검증한 신원(identity)을 `request.state`나 `request.user`에서 읽습니다. FastAPI는 의존성이 반환한 값을 엔드포인트에만 전달하므로, 의존성은 신원을 `request.state`에도 넣어야 합니다. 인증 의존성을 그대로 두려면, 그 일을 하는 의존성으로 감싸십시오.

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

`get_current_user`가 직접 `request.state`를 설정할 수도 있지만, 그러면 `app.dependency_overrides[get_current_user]`로 그것을 대체하는 테스트에서는 그 단계가 빠지고, 테스트의 키가 있는 요청은 `500`을 받게 됩니다. `payment_user`처럼 감싸는 의존성은 그런 오버라이드에서도 계속 작동합니다. 엔드포인트가 `Security(get_current_user, scopes=[...])`로 사용자를 요구한다면(이는 OAuth2 스코프로, `key_scope`와는 관계가 없습니다), 감싸는 의존성도 같은 스코프로 `Security`를 사용하게 하고, 그 스코프 없이 `get_current_user`에 대한 의존성을 따로 추가하지 마십시오. 그러면 FastAPI가 요청마다 인증을 두 번 하게 됩니다.

이 함수는 `Request` 하나만 매개변수로 받아야 합니다(`*args`와 `**kwargs`는 받아도 됩니다). 그렇지 않으면 `@idempotent`는 적용될 때 `TypeError`를 발생시킵니다. 다른 매개변수는 `functools.partial`로 바인딩되지 않는 한, 기본값이나 주석이 무엇이든 거부됩니다. FastAPI는 그 매개변수를 해석하지 않으므로, 거기에 있는 `Depends(...)`, `Header()`, Pydantic의 `Field()`는 모든 요청에서 같은 값으로 남고, 스코프도 같아집니다. `functools.wraps`로 감싼 함수, 바인딩된 메서드(bound method)와 그 `__call__`, 객체의 `__call__`도 마찬가지입니다. idemptx는 호출을 따라가 실제로 실행되는 함수를 찾고 그 코드에서 매개변수를 읽으며, 주석은 읽지도 평가하지도 않고, `property`나 `__repr__` 같은 여러분이 작성한 다른 코드도 실행하지 않습니다. 따라갈 수 없는 것은 거부됩니다. C로 작성된 함수나 그 밖의 호출 가능 객체(`len`, `lru_cache`의 래퍼, 그리고 idemptx가 확인할 수 없는 코드에 `Request`를 넘겨 버리는 `operator.call`과 `Context.run` 등. 단, `Request`만 받는 `operator.attrgetter`, `itemgetter`, `methodcaller`는 제외합니다), `property`가 계산하는 `__call__`, `__call__`을 재정의한 `partial`의 하위 클래스, 클래스의 `__call__`로 설정한 `partial`(대신 `staticmethod(partial(...))`로 작성하십시오), 그리고 자기 자신으로 되돌아오는 호출, 64단계가 넘는 호출(도중의 partial, 메서드, 객체, 래퍼와 마지막에 도달하는 함수를 각각 한 단계로 셉니다), 256개가 넘는 인수를 바인딩하는 호출이 그렇습니다. 이런 것을 통해 함수를 호출하려면 직접 작성한 함수 안에서 호출하십시오. 접두사 같은 다른 값을 함수에 주려면 기본값이 있는 매개변수로 만들지 마십시오. `def user_scope(request, prefix='user-v1')` 같은 함수는 거부됩니다. 대신 클로저(closure) 안에서 함수를 정의하거나(예를 들어 `def make_scope(prefix)` 안에서 정의해 반환합니다), `functools.partial`로 값을 바인딩하십시오. 다른 매개변수를 바인딩한 뒤에는 `Request`를 위한 위치 하나만 남아야 합니다. 키워드로 바인딩하는 예는 `def scope(request, prefix)`에 대한 `partial(scope, prefix='user-v1')`이고, 위치로 바인딩하는 예는 `def scope(prefix, request)`에 대한 `partial(scope, 'user-v1')`입니다(`Request`보다 앞에 있는 매개변수는 위치로만 바인딩할 수 있습니다). Python 3.14 이상에서는 `Request`의 자리를 차지하는 `functools.Placeholder` 뒤를 위치로 바인딩할 수도 있습니다. 예를 들어 `def scope(request, prefix)`에 대한 `partial(scope, Placeholder, 'user-v1')`입니다. `partial`은 `Request`를 제외한 모든 매개변수를 바인딩해야 하며, 어느 것에도 `Depends(...)`, `Header()` 같은 FastAPI가 해석하는 값을 바인딩해서는 안 됩니다.

Starlette의 `AuthenticationMiddleware`를 사용하면 함수는 `request.user`를 읽을 수 있습니다. 사용자가 인증되었고 ID가 있는지 확인하십시오. 익명 요청의 사용자는 `UnauthenticatedUser`이고 그 `display_name`은 `''`이므로, `f'user-v1:{request.user.display_name}'`는 모든 익명 요청에 같은 스코프 `'user-v1:'`를 줍니다.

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

기본 시그니처 검사(`validate_signature=True`)를 쓰고 `install_exception_handlers(app)`를 호출했을 때, 요청은 다음과 같이 처리됩니다.

| 요청 | 결과 |
|---|---|
| `Idempotency-Key` 없음 | `key_scope`는 호출되지 않습니다. `required=True`이면 `400`, `required=False`이면 락도 캐시도 없이 엔드포인트가 실행됩니다. |
| `key_scope`가 `HTTPException`을 발생시킴 | 그 예외의 응답입니다(예: `WWW-Authenticate` 헤더가 있는 `401`). idemptx의 로그에는 아무것도 기록되지 않습니다. 요청은 캐시를 읽지 않고, 락을 획득하지 않으며, 엔드포인트도 실행하지 않습니다. |
| `key_scope`가 그 밖의 예외를 발생시키거나, 유효한 스코프를 반환하지 않음 | `500`(`install_exception_handlers` 사용 여부와 관계없이 `RuntimeError`)이 되고, 로그에 오류가 기록됩니다. 요청은 캐시를 읽지 않고, 락을 획득하지 않으며, 엔드포인트도 실행하지 않습니다. |
| `key_scope` 실행 중에 취소됨 | 취소가 그대로 진행됩니다. idemptx의 로그에는 아무것도 기록되지 않습니다. 요청은 캐시를 읽지 않고, 락을 획득하지 않으며, 엔드포인트도 실행하지 않습니다. |
| 저장된 응답과 스코프와 키가 같음 | 저장된 응답이 재생되거나(`X-Idempotency-Status: hit`), 요청의 시그니처가 저장된 요청과 다르면 `422`입니다. 첫 번째 요청이 실행되는 동안에는 `409`, 또는 `wait_timeout`에 따른 대기입니다. |
| 스코프가 다르고 키가 같음 | 새 요청(`new`)입니다. 다른 스코프의 요청을 기다리지 않고, 그 요청과 충돌하지 않으며, 그 요청을 재생하지도 않습니다. |

유효한 스코프란 비어 있지도, 공백 문자로만 이루어지지도 않으며, UTF-8로 인코딩할 수 있는 문자열입니다. 예를 들어 짝이 없는 서로게이트(lone surrogate)가 들어 있는 문자열은 유효하지 않습니다. `install_exception_handlers`를 쓰지 않으면 `400`, `409`, `422`는 모두 `500`이 됩니다([오류 응답](#-오류-응답) 참고). `validate_signature=False`이면 저장된 응답과 스코프와 키가 같은 요청은 시그니처와 관계없이 그 응답을 받습니다.

유의할 점:

- **재생할 때는 엔드포인트가 실행되지 않으므로**, 엔드포인트 본문에 있는 검사도 실행되지 않습니다. 각 요청의 인증과 인가는 재생 때도 실행되는 의존성이나 미들웨어에서 하십시오. 그렇지 않으면 그 후 권한이 줄어든 요청, 예를 들어 더 이상 결제할 수 없는 토큰과 `signature_headers=()`를 가진 요청도 자신의 스코프에 저장된 응답을 계속 받습니다.
- **인증되고 안정적인 신원을 사용하십시오.** 스코프는 요청이 누구의 응답을 받을 수 있는지를 결정합니다. 스코프는 인증이 검증한 것에서 도출하고, 클라이언트가 마음대로 설정할 수 있는 헤더나 매개변수에서는 절대 도출하지 마십시오(테넌트 헤더는 사용자가 그 테넌트에 속한다는 것을 애플리케이션이 확인한 후라면 사용해도 됩니다). 토큰, 이메일 주소, 표시 이름은 바뀌거나 재사용될 수 있으므로 사용하지 마십시오. 다른 사람에게 절대 할당되지 않는 안정적인 ID를 사용하십시오.
- **공유하기보다 실패하게 하십시오.** 요청에 신원이 없으면 예외를 발생시키십시오. `None`이나 빈 ID를 문자열에 넣지 말고(`f'user-v1:{None}'`는 유효한 스코프이며, 그런 요청 모두에서 같습니다), `'anonymous'` 같은 공유 값으로 폴백하지도 마십시오.
- **모든 시도에 같은 스코프를 주십시오.** 재시도는 첫 시도와 같은 스코프를 받아야 하며, 그렇지 않으면 엔드포인트를 다시 실행합니다. 토큰, 세션 ID, 시각처럼 시도 사이에 바뀌는 것에서 스코프를 도출하지 마십시오.
- **스코프가 무엇을 식별하는지 버전과 함께 나타내십시오.** `user-v1:<id>`나 `tenant-v1:<id>`처럼 신원의 종류와 버전으로 시작하면, 종류가 다른 ID나 교체한 ID 체계의 ID가 같은 스코프가 되는 일이 없습니다. 스코프가 여러 값을 조합한다면, 각 값을 검증한 다음 `json.dumps(['user-v1', tenant_id, user_id])`처럼 모호하지 않게 조합하십시오.
- **`ContextVar`가 아니라 `request.state`를 사용하십시오.** 일반 `def` 의존성은 워커 스레드에서 실행되며, 그 안에서 설정한 `ContextVar`는 의존성이 반환될 때 사라집니다. 신원은 `request.state`로 전달하십시오.
- **본문은 건드리지 마십시오.** 함수 안에서 `request.stream()`이나 `request.form()`으로 요청을 읽지 마십시오. idemptx가 요청 시그니처를 위해 본문을 다시 읽을 수 없게 됩니다.
- **`Request` 매개변수.** `@idempotent`를 사용하는 모든 엔드포인트와 마찬가지로, 엔드포인트에는 `Request`로 주석이 달린 매개변수가 필요합니다. 함수가 받는 것은 그 요청입니다.
- **마운트된 애플리케이션.** `app.mount(...)`로 마운트된 하위 애플리케이션은 자신이 마운트된 애플리케이션의 의존성(`FastAPI(dependencies=[...])`)을 실행하지 않습니다. `request.state`를 설정하는 의존성은 하위 애플리케이션이나 그 라우트에 선언하십시오. 그렇지 않으면 하위 애플리케이션의 키가 있는 요청은 모두 `500`을 받습니다. 미들웨어는 마운트된 애플리케이션에도 적용됩니다.
- **블로킹하지 않는다면 `async def`.** `async def` 함수는 이벤트 루프에서 실행되며, 그런 함수의 `partial`이나 바인딩된 메서드, 그리고 `__call__`이 그런 함수인 객체도 마찬가지입니다. idemptx는 이를 호출이 마지막에 도달하는 함수의 코드에서 판단합니다. 일반 `def` 함수는 워커 스레드에서 실행되며, 이벤트 루프당 동시에 최대 40개이고, 일반 `def` 엔드포인트와 의존성을 실행하는 스레드 풀과는 별개입니다. 이 함수는 중단할 수 없습니다. 요청이 취소되더라도 반환될 때까지 스레드를 계속 점유하며, anyio 취소 스코프가 취소한 요청도 그때가 되어서야 끝납니다. `request.state`나 `request.user`만 읽는 함수는 `async def`로 작성하는 것이 가장 좋습니다. 함수가 awaitable을 반환하면 idemptx는 그것을 한 번 await합니다. 함수가 반환한 `Task`나 `Future`는 계속 애플리케이션의 것입니다. 요청이 취소되더라도 idemptx는 그것을 취소하지 않습니다. 함수가 반환한 코루틴이 요청이 취소될 때 아직 시작되지 않았다면 닫힙니다. 이 함수는 재생을 포함해 키가 있는 요청마다 실행되므로, 빠르고 부수 효과가 없게 유지하십시오.
- **개인 정보.** idemptx는 스코프를 해시해 키에 넣을 뿐이며, 로그에 남기지도 저장하지도 않습니다. 함수가 실패하면(`HTTPException` 이외의 것을 발생시키거나 유효한 스코프를 반환하지 않으면. `HTTPException`은 그대로 클라이언트에 전달되며 로그에 기록되지 않습니다) idemptx는 함수 이름, HTTP 메서드, 라우트 자체의 경로 템플릿, 무엇이 잘못되었는지, 예외 또는 반환된 값의 타입을 담은 오류를 하나 로그에 기록합니다(예: `key_scope user_scope failed for POST /payments: raised (LookupError)`). 스코프, 요청의 실제 경로, 예외 메시지, 그 traceback은 기록하지 않습니다. 경로 템플릿은 라우트가 속한 애플리케이션 안에서의 템플릿입니다. `app.mount('/tenants/{tenant}', ...)`로 마운트한 애플리케이션에서는 마운트에 일치한 경로 부분(테넌트 이름 등)이 로그에 기록되지 않습니다.

**`key_scope`와 함께 쓰는 `signature_headers`.** 스코프 안에서는 시그니처 검사가 여전히 적용되므로, 바꿀 이유가 없다면 기본값 `('authorization', 'cookie')`를 유지하십시오. 기본값에서는 갱신된 액세스 토큰으로 보낸 재시도가 `key_scope`가 없을 때와 마찬가지로 `422`를 받습니다. 스코프가 인증된 사용자라면 `authorization`을 빼서 `signature_headers=('cookie',)`로 하여 그런 재시도가 대신 저장된 응답을 받게 할 수 있지만, 응답을 그 사용자의 모든 토큰과 세션에 보내도 되는 경우에만 그렇게 하십시오. 재시도는 저장된 그대로의 응답을 본문과 `Set-Cookie` 헤더까지 포함해 받으므로, 권한이 더 적은 세션이나 다른 기기의 세션이 첫 번째 세션이 받은 것을 받게 됩니다. `cookie`도 같은 조건에서만 빼고, 응답이 의존하는 다른 헤더는 유지하십시오.

**`key_scope` 켜기, 바꾸기, 끄기.** 0.3.x 또는 0.4.0에서 0.4.1로, `key_scope`를 설정하지 않고 다른 옵션도 바꾸지 않은 채 업그레이드하면, 헤더 이름이 모두 소문자인 요청의 저장 키와 시그니처는 바뀌지 않습니다. 그런 요청에 대해서는 업그레이드한 프로세스와 하지 않은 프로세스가 락과 저장된 응답을 공유하므로, 하나씩 업그레이드할 수 있습니다. 0.4.1 이전의 idemptx는 `Idempotency-Key`와 `signature_headers`의 헤더를 소문자 이름으로만 찾았습니다. 서버나 미들웨어가 애플리케이션에 대문자가 섞인 이름을 넘긴다면, 업그레이드하기 전에 [변경 내역의 0.4.0에서 업그레이드하기 안내](https://github.com/pypy-riley/idemptx/blob/v0.4.1/CHANGELOG.md#upgrading-from-040)를 읽으십시오. 0.2.x에서 업그레이드하는 경우는 다릅니다. 0.3.0 이후 버전은 0.2.x가 저장한 응답과 락을 읽지 않으므로, 배포하기 전에 [변경 내역의 업그레이드 절차](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)를 따르십시오. 엔드포인트에 `key_scope`를 설정하거나, 그 반환값을 바꾸거나, 제거하면 그 엔드포인트 요청의 키가 바뀝니다. 변경 전에 보낸 시도와 변경 후의 그 재시도는 더 이상 락이나 저장된 응답을 공유하지 않으므로, 재시도는 첫 시도가 아직 실행 중이더라도 엔드포인트를 다시 실행합니다. idemptx는 한 요청을 두 키로 찾지 않습니다(이중 읽기 없음). 두 키를 원자적으로 확인할 수 없고, 스코프 없이 저장된 응답에는 그것이 누구의 것이었는지 기록되어 있지 않기 때문입니다. `lock_ttl`이나 `key_ttl`이 지나기를 기다려도 변경이 안전해지지는 않습니다. 요청은 실행되는 동안 락을 계속 보유하고, 클라이언트는 `key_ttl`보다 늦게 재시도할 수 있기 때문입니다. 따라서:

- 엔드포인트를 처리하는 모든 프로세스를 함께 바꾸거나, 한 작업의 모든 시도가 같은 설정의 프로세스에 도달하도록 요청을 라우팅하십시오. 설정이 다른 프로세스는 서로의 락을 보지 못합니다.
- 엔드포인트의 요청이 처리 중이지 않을 때 변경하거나, 클라이언트가 재시도할 수 있는 동안에는 변경 전에 시작된 작업의 요청을 이전 설정의 프로세스로 계속 보내십시오.
- [락의 알려진 제한 사항](#락의-알려진-제한-사항)에서 설명한 대로, 두 번 일어나서는 안 되는 일은 그것을 기록하는 시스템에서도 막아, 엔드포인트를 다시 실행한 재시도가 그 부수 효과를 반복할 수 없게 하십시오. 작업의 고유 ID를 같은 데이터베이스 트랜잭션 안에서 기록하거나, 멱등성 키를 지원하는 결제 대행사에 작업의 ID를 전달합니다. `Idempotency-Key`를 그대로 전달해도 되는 것은 결제 대행사가 스코프와 같은 신원으로 키를 구분하는 경우(예를 들어 테넌트마다 결제 대행사 계정이 따로 있는 경우)뿐입니다. 여러 테넌트가 공유하는 계정을 거치면, 같은 키를 보낸 두 테넌트가 한 작업의 결과를 받게 됩니다. 그렇지 않다면 테넌트 사이에서도 작업 사이에서도 다르고 시도마다 같은 ID를 전달하십시오. 예를 들어 `json.dumps([tenant_id, idempotency_key])`나, 클라이언트가 시도할 때마다 보내는 주문 ID입니다.
- 변경 전에 시작된 작업은 하위 시스템에 전달하던 ID를 계속 씁니다. 결제 대행사에 전달하는 값이 설정에 따라 바뀐다면, `key_scope`를 켤 때도 다시 끌 때도 그런 작업의 재시도에는 이전 ID를 계속 전달하십시오.

### 락과 동시성

- 요청은 엔드포인트를 실행하기 전에 자신의 키(메서드, 경로, `Idempotency-Key`, 그리고 `key_scope`를 사용하면 그 스코프)에 대한 락을 획득하고, 획득한 뒤 캐시를 한 번 더 확인합니다. 따라서 그 사이에 저장된 응답이 있으면 대신 그 응답을 재생합니다.
- 락은 그것을 획득한 요청의 소유입니다. 락이 만료된 요청은 키를 넘겨받은 요청의 락을 해제하거나 갱신할 수 없으며, 그 요청이 저장하는 응답을 절대 덮어쓰지 않습니다.
- 엔드포인트가 시작되기 전에 락이 이미 만료된 것으로 확인되면, 엔드포인트는 실행되지 않습니다. 요청은 저장된 응답을 재생하거나, `wait_timeout`이 지나기 전까지는 키를 다시 획득하며, 그렇지 않으면 `RequestInProgressException`(409)으로 응답합니다. 일반 `def` 엔드포인트는 워커 스레드를 기다렸을 수 있으므로, 워커 스레드를 얻을 때 이를 다시 확인합니다.
- 엔드포인트가 반환된 뒤 응답이 저장되기 전에 요청이 취소되면, 스토리지 오류와 마찬가지로 `on_cache_error`가 적용됩니다. 실행 중에 취소된 `async def` 엔드포인트는 중단되고 락이 해제되므로, 재시도하면 다시 실행됩니다. 일반 `def` 엔드포인트는 워커 스레드 안에서 중단할 수 없습니다. 요청은 엔드포인트가 반환될 때까지 락을 보유하고, 제한 시간 안에 그 응답을 저장하려고 시도한 뒤(아래 ‘스토리지 장애’ 참고), 그 뒤에야 취소를 진행시킵니다. 재시도는 그 응답이 저장된 경우에만 그것을 재생하며, 저장되었는지 확인할 수 없으면 `on_cache_error`가 적용됩니다.
- 서버가 요청을 한 번 취소하는 경우(예: 서버가 종료될 때) 외에도, 요청을 감싸는 anyio 취소 스코프(cancel scope)가 요청을 취소할 수 있습니다. 취소 스코프로 만든 요청 타임아웃 미들웨어나, `dispatch`가 `call_next`를 기다리기를 포기할 때(예: `asyncio.wait_for(call_next(request), timeout)`이 `TimeoutError`를 발생시킬 때)의 Starlette `BaseHTTPMiddleware`가 그렇습니다. anyio는 워커 스레드에서 실행되는 것을 중단하지 않으며, `run_in_threadpool`도 마찬가지입니다. 다만 그 작업이 끝나면, `async def` 엔드포인트는 취소를 확인하는 다음 `await`에서 중단됩니다. 응답이 위와 같이 저장되는 것은 값을 반환한 엔드포인트뿐입니다. 애플리케이션 전체가 끝나기를 기다리는 타임아웃 미들웨어(취소 스코프로 만든 미들웨어가 그렇습니다)는 요청이 끝난 뒤에야 응답을 보냅니다. `def` 엔드포인트라면 엔드포인트가 반환되고, 요청이 그 응답을 저장했거나 저장을 포기한 뒤입니다. 다른 미들웨어가 언제 응답을 보내는지는 그 구현 방식에 따라 다릅니다.
- uvicorn에서는 클라이언트의 연결이 끊어져도 요청이 취소되지 않습니다. 엔드포인트는 끝까지 실행되고 그 응답이 저장되므로, 클라이언트의 재시도는 엔드포인트가 실행되는 동안에는 `409`를, 그 뒤에는 재생된 응답을 받습니다.
- 락은 리스(lease)일 뿐, 엔드포인트의 부수 효과가 정확히 한 번만 일어난다는 보장이 아닙니다. [락의 알려진 제한 사항](#락의-알려진-제한-사항)을 참고하십시오.

### 스토리지 장애

스토리지 백엔드가 예외를 발생시킬 때(예: Redis에 연결할 수 없음) 일어나는 일은 다음과 같습니다. 예외를 발생시킨 호출도 실제로는 효과가 있었을 수 있습니다. Redis가 명령을 실행한 뒤 그 회신이 도착하기 전에 연결이 끊어질 수 있기 때문입니다. 그래서 idemptx는 그런 호출의 결과를 실패가 아니라 알 수 없음으로 취급합니다.

- 캐시 읽기나 락 획득이 실패하면 예외가 그대로 전파되고(`500`), 엔드포인트는 실행되지 않습니다. 락 획득이 실패하면, 오류 전에 백엔드가 락을 획득했을 경우에 대비해 요청은 자신의 토큰으로 락 해제도 시도합니다. 이로 인해 다른 요청이 보유한 락이 해제되는 일은 없습니다.
- 응답 저장이 실패하면 오류가 traceback과 함께 로그에 기록되고, 클라이언트는 여전히 `X-Idempotency-Status: new`가 붙은 응답을 받습니다. 응답이 저장되었는지는 확인되지 않습니다. 저장되었을 수도 있으며, 그렇다면 재시도는 그 응답을 재생합니다. 저장되지 않았다면, `on_cache_error='hold_lock'`(기본값)에서는 요청이 `lock_ttl`이 만료될 때까지 락을 유지하려고 시도하므로, 그 기간의 재시도는 `RequestInProgressException`(409)을 받습니다. 그 이후에는, 또는 대신 락 해제를 시도하는 `'release_lock'`에서는 즉시, 같은 키로 재시도하면 엔드포인트가 다시 실행됩니다. 유지와 해제 모두 이 요청이 아직 보유하고 있는 락에만 작용합니다.
- 애초에 캐시되지 않는 응답(상태가 `cache_status_codes`에 없거나, 스트리밍 응답 또는 파일 응답인 경우)은 백엔드에 절대 기록되지 않으며, 락은 평소대로 해제됩니다. 직렬화할 수 없는 반환값(예: `response_model` 검증에 실패한 값)도 마찬가지이며, 그 오류는 엔드포인트 자체의 오류처럼 전파됩니다.
- 락 갱신이 실패하면 오류가 로그에 기록되고 갱신을 재시도합니다. 락 해제가 실패하면 오류가 로그에 기록되고 응답은 평소대로 반환됩니다. 여전히 보유된 락은 `lock_ttl` 후에 만료됩니다.
- 요청은 끝날 때 락을 정리하는 것(해제하거나 유지하는 것)을 최대 5초 기다립니다. 엔드포인트가 실행되는 동안 취소되었다면, 그 전에 엔드포인트의 응답을 직렬화하고 저장하는 것을 최대 5초 기다리므로, 엔드포인트가 반환된 뒤 모두 합쳐 최대 10초를 기다리며, 엔드포인트 자체가 실행되는 시간은 여기에 포함되지 않습니다. 그 뒤에는 백엔드가 취소에 응하지 않더라도 요청은 기다리기를 멈추고, 저장이나 락 정리가 실패한 것처럼 계속 진행합니다. 여전히 보유된 락은 `lock_ttl` 후에 만료됩니다. 이 제한 시간은 이벤트 루프가 다른 작업을 실행할 수 있는 동안에만 지켜집니다. `render`가 오래 걸리는 응답 클래스처럼 이벤트 루프를 차단하는 코드는 이를 늦춥니다. 그 코드가 반환되기 전에는 요청이 기다리기를 멈출 수 없으므로, 시간이 지난 뒤에도 응답이 저장될 수 있고, 락 정리도 그만큼 늦어집니다. 기다리기를 멈춘다고 이미 보낸 쓰기가 취소되는 것은 아닙니다. 그 쓰기는 나중에 완료될 수 있지만, 다른 요청이 저장한 응답을 절대 덮어쓰지 않습니다. `RedisBackend` 같은 동기 백엔드의 호출은 그때까지 시작되지 않았다면 더 이상 시작되지 않고, 이미 시작된 호출은 반환될 때까지 워커 스레드를 계속 사용하므로 이벤트 루프당 40개의 워커 스레드에 계속 포함됩니다. 따라서 그만큼의 호출이 멈춰 있는 동안에는 락 갱신을 포함한 다른 백엔드 호출이 워커 스레드를 기다립니다.

### 로깅

idemptx는 `Lost idempotency lock ...`, 저장하지 못한 응답, 실패한 `key_scope`처럼 주의가 필요한 일을 `idemptx` 로거와 그 하위 로거(`idemptx.decorator`, ...)의 경고와 오류로 알립니다. 애플리케이션이 로깅을 설정하지 않으면, Python은 이를 최후 수단 핸들러(last-resort handler)로 출력합니다. 메시지만 출력되고 시각, 레벨, 로거 이름은 없습니다. uvicorn의 기본 로깅 설정은 uvicorn 자신의 로거에만 적용됩니다. 애플리케이션이 시작될 때 실행하는 최소한의 설정은 다음과 같습니다.

```python
import logging

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s')
```

---

## 🤝 Idempotency-Key가 없는 동시 요청 병합하기

### 하는 일과 하지 않는 일

`@coalesce()`는 `Idempotency-Key`가 없는 동일한 `GET` 및 `HEAD` 요청이 동시에 들어오면, 그 요청들이 엔드포인트 실행 한 번을 공유하게 합니다. 그중 하나가 엔드포인트를 실행하는 동안 같은 키를 가진 나머지 요청은 기다리며, 엔드포인트를 다시 실행하는 대신 각자 그 응답의 복사본을 받습니다. 보고서나 다른 서비스 호출처럼 실행이 느리거나 비용이 큰 엔드포인트에서, 많은 클라이언트가 같은 것을 동시에 요청할 때 도움이 됩니다. 라우트별로 선택해서 켜는(opt-in) 기능입니다.

- **멱등성이 아닙니다.** 아무것도 캐시되지 않습니다. 응답을 나누어 준 뒤에 도착한 요청은 엔드포인트를 다시 실행합니다. 결제 같은 쓰기가 두 번 일어나는 것은 막을 수 없으므로, 그런 경우에는 `@idempotent`를 사용하십시오.
- **최선의 노력(best effort)입니다.** 응답을 공유할 수 없거나, 엔드포인트가 예외를 발생시키거나, 요청의 `wait_timeout`이 다 지났거나, 이미 `max_in_flight`개의 키가 병합(coalesce)되고 있으면, 요청은 엔드포인트를 직접 실행합니다. `@coalesce`가 자체 오류로 응답하는 일은 절대 없습니다.
- **요청은 각 이벤트 루프 안에서 병합됩니다.** 이는 대개 각 워커 프로세스 안에서라는 뜻입니다. 다른 워커에 도착한 요청은 그 워커에서 엔드포인트를 실행합니다. 서버가 Lua 스크립트를 실행하는 Redis `storage_backend`를 쓰면 워커와 파드 사이에서도 병합됩니다. [워커와 파드 간 병합](#워커와-파드-간-병합)을 참고하십시오.

얼마나 절약되는지 보려면 `idemptx.coalescing` 로거를 `DEBUG`로 설정하십시오. 이 로거는 같은 키를 가진 요청 그룹마다, 그룹이 닫힐 때 한 줄을 로그에 기록합니다(다른 요청이 합류하지 않은 요청은 그 자체로 하나의 그룹입니다). 여기에는 메서드, 라우트의 경로 템플릿, 몇 개의 요청이 기다렸는지, 몇 개가 공유된 응답을 받았는지, 그 그룹을 위해 엔드포인트가 몇 번 시작되었는지(엔드포인트를 실행하던 요청이 취소되면 두 번 이상)가 담기며, 요청 자체에 관한 내용은 전혀 담기지 않습니다. Redis `storage_backend`가 있으면, 그 그룹이 Redis에서 실행을 선점하려고 시도한 횟수도 담깁니다. 선점이 Redis에 도달했는지와 관계없이 세므로, 보낸 명령의 수가 아닙니다. 병합될 수 있었던 요청 중 공유된 응답을 받은 요청의 비율이 절약한 양입니다. p95와 p99 지연 시간도 함께 지켜보십시오.

### 예제

```python
from fastapi import FastAPI, Request
from idemptx import coalesce

app = FastAPI()


@app.get('/reports/{report_id}')
@coalesce(ignore_headers=('traceparent', 'tracestate', 'x-request-id'))
async def report(request: Request, report_id: int) -> dict[str, int]:
    return await build_report(report_id)
```

같은 보고서에 대한 동시 요청은, 자격 증명이 같고 그 세 추적 헤더를 제외한 헤더도 같다면 `build_report`를 한 번 실행합니다. `@idempotent`와 마찬가지로 엔드포인트에는 `Request`로 주석이 달린 매개변수가 필요하며, 엔드포인트는 `async def`일 수도 일반 `def`일 수도 있습니다.

### 어떤 요청이 같은가

`GET`과 `HEAD` 요청만 병합되며, 그중에서도 다음 요청은 병합되지 않습니다.

- 빈 헤더라도 `Idempotency-Key` 헤더가 있는 요청
- `Range` 헤더나 조건부 헤더(`If-Match`, `If-None-Match`, `If-Modified-Since`, `If-Unmodified-Since`, `If-Range`)가 있는 요청
- 본문의 크기를 알 수 없거나(`Transfer-Encoding`) 64 KiB보다 큰 요청, 또는 의존성이 본문을 스트림으로 읽은 요청
- 의존성이 FastAPI의 임시 `Response`를 변경한 요청(예: 쿠키나 상태 코드를 설정한 경우): 임시 `Response`는 요청마다 따로 있으며, 공유된 응답은 그것을 반영하지 않습니다(엔드포인트마다 한 번 경고가 로그에 기록됩니다)
- 엔드포인트를 그 라우트 밖에서 호출하는 요청

이런 요청은 데코레이터가 없을 때처럼 엔드포인트를 실행합니다. 이런 요청에는 `key_func`도 `key_scope`도 호출되지 않습니다. 단, 요청을 병합에서 제외시키는 것이 본문일 때는 예외입니다. 본문은 두 함수가 모두 호출된 뒤에 읽기 때문입니다. 병합될 수 있는 두 요청은 키가 같을 때 같은 요청입니다. 키는 같은 애플리케이션과 라우트 안에서 메서드(`GET`과 `HEAD`는 구분), URL의 스킴, 루트 경로, 경로와 원시 경로, 원시 쿼리 문자열, 모든 요청 헤더와 그 값(순서 그대로), `key_scope`가 반환하는 스코프, 그리고 본문으로 이루어집니다. 따라서 기본적으로 자격 증명(`Authorization`, `Cookie`, API 키, ...)이 다른 요청은 응답을 절대 공유하지 않으며, `User-Agent`나 `Accept-Language`처럼 그 밖의 헤더가 다른 요청도 마찬가지입니다.

**`ignore_headers`는** 헤더를 키에서 제외합니다. 예를 들어 요청마다 달라서 어떤 두 요청도 같은 키를 갖지 못하게 하는 추적 헤더, 즉 `traceparent`, `tracestate`, `baggage`, `x-request-id`, `x-amzn-trace-id`, `cf-ray`, `x-cloud-trace-context`, `sentry-trace`가 그렇습니다. 응답이 의존하지 않는 헤더만 제외하십시오. `authorization`, `proxy-authorization`, `cookie`, `host`, `x-api-key`는 제외할 수 없습니다(데코레이터를 적용할 때 `ValueError`가 발생합니다).

**`key_scope`는** [`key_scope`로 사용자 또는 테넌트별로 키 분리하기](#key_scope로-사용자-또는-테넌트별로-키-분리하기)에서 설명한 `@idempotent(key_scope=...)`와 같은 계약을 따르는 함수를 받습니다. 스코프가 다른 요청은 응답을 절대 공유하지 않습니다. 스코프는 요청을 나눌 뿐, 요청을 인가하지는 않습니다. 인증과 인가는 의존성에서 하고, `key_scope`는 그 의존성이 검증한 신원을 읽게 하십시오. 이 함수는 병합될 수 있는 요청마다 `key_func` 다음에 한 번 호출됩니다. 이 함수가 발생시킨 `HTTPException`은 그대로 클라이언트에 전달되며, 그 밖의 예외를 발생시키거나 유효한 스코프가 아닌 값을 반환하면 `@idempotent`에서와 마찬가지로 요청은 `500`으로 실패합니다. 스코프가 있어도 헤더는 키에 남습니다. 한 테넌트의 사용자라도 자격 증명이 다르면 여전히 응답을 공유하지 않습니다.

**`key_func`는** `Request`를 받는 함수를 받으며, 이 함수는 `key_scope`처럼 동기일 수도 비동기일 수도 있습니다. 그 결과는 키에서 원시 쿼리 문자열을 대신합니다. 예를 들어 정렬하고 `utm_source` 같은 추적용 매개변수를 뺀 쿼리 매개변수입니다. 이 함수는 쿼리만 대체하고 그 밖의 것은 대체하지 않습니다. 메서드, 경로, 헤더, 스코프, 본문은 키에 남습니다. `None`을 반환하면 요청은 엔드포인트를 직접 실행합니다. 이 함수는 UTF-8로 4,096바이트 이하이고 공백이 아닌 문자열, 또는 `None`을 반환해야 하며, 이 함수의 오류는 `key_scope`의 오류와 같은 방식으로 처리됩니다. 자격 증명이 쿼리에 담겨 전달된다면(`?api_key=...`), 결과에 그 자격 증명이 남아 있어야 합니다.

**`public=True`는** 응답이 누가 요청하는지에 따라 달라지지 않는다고 선언합니다. 키에 들어가는 헤더는 `Host`, `Accept`, `Accept-Encoding`, `Accept-Language`뿐이므로, 서로 다른 사용자의 요청과 자격 증명이 서로 다른 요청도 응답을 공유합니다. 여기에는 두 가지 보호 장치가 따릅니다. `Location`이 사용자마다 다를 수 있는 `3xx` 응답과, `Cache-Control: private`가 있는 응답(엔드포인트마다 한 번 경고가 로그에 기록됩니다)은 절대 공유되지 않습니다. `key_scope`와 함께 쓸 수 없고, `ignore_headers`도 비어 있지 않으면 함께 쓸 수 없습니다(`TypeError`). 공개 카탈로그처럼 모든 사람에게 같은 응답에만 사용하십시오.

**헤더에 없는 신원.** 클라이언트 인증서(mTLS), 클라이언트의 주소, 프록시가 추가하는데 `ignore_headers`로 제외한 신원 헤더, 또는 `key_func`가 버리는 쿼리 속 토큰처럼, 그런 곳만 다른 요청은 키가 같으므로 응답을 공유합니다. 그런 신원은 `key_scope`로 스코프에 넣으십시오. idemptx는 애플리케이션이 클라이언트를 식별하는 모든 방법을 알아낼 수 없습니다. 모든 면에서 같은 익명 요청은 의도한 대로 병합됩니다.

### 어떤 응답이 공유되는가

엔드포인트를 실행한 요청은 데코레이터가 없을 때처럼 자신의 응답을 받습니다. 나머지 요청은 그 응답이 아래의 모든 검사를 통과할 때만 그 복사본을 받으며, 그렇지 않으면 나머지 요청 각각이 한꺼번에 엔드포인트를 직접 실행합니다. 응답은 그것을 기다리는 요청이 있을 때만 검사됩니다. 아무도 기다리지 않은 응답은 그대로 보내지며, 경고도 기록되지 않습니다.

| 응답 | 공유 여부 |
|---|---|
| 상태 코드가 `share_status_codes`에 있음(기본값: `206`을 제외한 `2xx`, 그리고 `5xx`) | 예, 나머지 검사도 통과하면 |
| `share_status_codes`와 관계없이 `1xx`나 `206`, 그리고 `public=True`일 때의 `3xx` | 절대 공유되지 않음 |
| `StreamingResponse`, `FileResponse`, 또는 `__call__`을 재정의한 응답 클래스 | 아니요, 경고가 기록됨 |
| `bytes`, `bytearray`, `memoryview` 중 어느 것도 아닌 본문 | 아니요, 경고가 기록됨 |
| 응답 자체에 설정된 `background` 작업 | 아니요, 경고가 기록됨 |
| `Set-Cookie` | 아니요, 경고가 기록됨 |
| `public=True`일 때의 `Cache-Control: private` | 아니요, 경고가 기록됨 |
| `Vary: *`, 또는 16개가 넘는 헤더를 나열한 `Vary` | 아니요 |
| 64줄이 넘는 헤더 | 아니요 |
| 반복되었거나 유효하지 않은 `Content-Length`, 또는 `GET`에서 본문 길이와 다른 `Content-Length` | 아니요 |
| 본문과 헤더가 `max_response_bytes`(기본값: 256 KiB)보다 큼 | 아니요 |
| 예외(`HTTPException` 포함) | 절대 공유되지 않음 |

경고는 엔드포인트와 이유마다 한 번 로그에 기록됩니다. `Vary`와 `Content-Length`는 응답에 있을 때만 검사합니다. 18자리가 넘는 `Content-Length`는 유효하지 않은 것으로 봅니다. `render`만 재정의한 응답 클래스는 공유됩니다. 각 요청은 상태 코드, 헤더, 본문이 같은 자신만의 `Response`를 받으므로, 미들웨어는 각 응답을 평소대로 처리합니다. `HEAD` 응답은 자신의 `Content-Length`를 유지합니다. 엔드포인트가 주입된 `BackgroundTasks`로 추가한 백그라운드 작업은 엔드포인트 실행과 함께 한 번 실행되고, 각 요청 자신의 의존성이 추가한 백그라운드 작업은 그 요청에 대해 실행됩니다. 응답에 키에서 제외된 헤더(`ignore_headers`나 `public=True`로 제외된 헤더)를 나열한 `Vary` 헤더가 있으면, 그 헤더들의 값이 엔드포인트를 실행한 요청과 다른 요청은 그 응답을 받지 않고 엔드포인트를 직접 실행합니다.

예외는 절대 공유되지 않습니다. 기다리던 각 요청이 엔드포인트를 직접 실행하며, 다시 실패하면 자신의 예외를 받습니다. 장애가 난 업스트림 서비스를 기다리던 모든 요청이 호출하지 않도록 하려면, 엔드포인트에서 그 오류를 잡아 오류 응답을 직접 반환하십시오. `503`은 기본적으로 공유됩니다.

```python
@app.get('/rates')
@coalesce()
async def rates(request: Request) -> Response:
    try:
        return JSONResponse(await fetch_rates())
    except UpstreamUnavailable:
        return JSONResponse({'detail': 'Rates are unavailable'}, status_code=503)
```

### 대기, 기한, 취소

- **`wait_timeout`**(기본값 `None`, 제한 없음)은 각 요청이 다른 요청의 응답을 기다리는 시간으로, 요청이 같은 키를 가진 요청들에 합류한 때부터 셉니다. 각 요청에는 자신만의 기한(deadline)이 있습니다. 기한이 지난 요청은 엔드포인트를 직접 실행하며, 그 응답은 다른 어떤 요청에도 가지 않습니다. 시간이 다 된 것 자체로는 `503` 같은 오류가 생기지 않으며, 그 요청은 자신의 실행이 반환한 것을 받습니다. 기한은 대기만 제한하며, 실행 중인 엔드포인트를 절대 멈추지 않습니다. 기한은 응답을 나누어 줄 때 다시 확인되므로, 그 직전에 기한이 지난 요청은 응답을 받는 대신 엔드포인트를 직접 실행합니다.
- **엔드포인트를 실행하는 요청은 취소될 수 있습니다.** 서버가 취소할 수도 있고, anyio 취소 스코프(타임아웃 미들웨어, 또는 `call_next`를 기다리기를 포기하는 `BaseHTTPMiddleware`)가 취소할 수도 있습니다. 그러면 `async def` 엔드포인트는 데코레이터가 없을 때처럼 중단되고, 기다리던 다음 요청이 자신의 의존성으로 엔드포인트를 실행합니다. 엔드포인트가 시작된 뒤로 이런 일은 최대 세 번 일어나므로, 한 요청 그룹에서 엔드포인트는 최대 네 번 실행됩니다. 그 뒤에는 아직 기다리는 각 요청이 엔드포인트를 직접 실행하며, Redis `storage_backend`를 쓰면 그 실행이 해제되어, 요청이 그 실행을 기다리던 프로세스들이 그것을 다시 선점합니다. 엔드포인트가 시작되기 전에 취소된 요청은 횟수에 들어가지 않고 자기 자리를 넘깁니다.
- **일반 `def` 엔드포인트는** 워커 스레드 안에서 중단할 수 없습니다. 스레드가 시작된 뒤에 취소된 요청은 엔드포인트가 반환될 때까지 기다렸다가, 자신을 기다리는 요청들에게 그 응답을 나누어 주고(5초 이내이며, 그 시간이 지나면 기다리던 요청들이 엔드포인트를 직접 실행합니다), 그 뒤에야 끝납니다. Redis `storage_backend`를 쓰면 응답은 그 워커의 요청들에게만 갑니다(‘Redis 장애 시 또는 Redis가 느릴 때’ 참고). 엔드포인트가 시작되기 전, 워커 스레드를 기다리는 동안 기한이 지난 요청은 엔드포인트를 시작하지 않습니다. 실행할 차례를 넘기고 엔드포인트를 직접 실행합니다.
- **`max_in_flight`**(기본값 `1024`, 엔드포인트와 이벤트 루프마다)는 동시에 병합될 수 있는 서로 다른 키의 수이며, 아직 응답을 나누어 주고 있는 요청 그룹도 여기에 포함됩니다. 그 수에 이르면 다른 키를 가진 요청은 엔드포인트를 혼자 실행합니다. 이미 병합되고 있는 키를 가진 요청은 항상 기다립니다. 한 키를 기다리는 요청의 수는 제한하지 않습니다.

### `@idempotent`와 함께 쓰기

`Idempotency-Key`가 있는 재시도는 재생하고 키가 없는 동시 요청은 병합하려면, 두 데코레이터를 이 순서로, 그리고 이 순서로만 쌓으십시오. 라우트, 그다음 `@idempotent(..., required=False)`, 그다음 `@coalesce(...)`, 그다음 `async def` 엔드포인트입니다.

```python
async def tenant_scope(request: Request) -> str:
    return f'tenant-v1:{request.state.tenant_id}'


@app.get('/orders')
@idempotent(storage_backend=redis_backend, required=False, key_scope=tenant_scope)
@coalesce(key_scope=tenant_scope)
async def orders(request: Request) -> list[Order]:
    return await list_orders(request.state.tenant_id)
```

- `Idempotency-Key`가 있는 요청에는 `@coalesce`가 없을 때와 똑같이 `@idempotent`만 적용됩니다. 락, 캐시, `key_scope`, 그리고 `409`와 `422` 응답입니다. 키가 없는 요청에는 락이나 캐시 작업 없이 `@coalesce`만 적용됩니다. 각 요청에 대해 두 `key_scope` 함수 중 최대 하나만 호출됩니다.
- `required=True`이면 키가 없는 모든 요청이 `400`을 받으므로, `@coalesce`는 어떤 요청도 병합하지 않습니다. 데코레이터를 적용할 때 경고가 로그에 기록됩니다.
- 빈 `Idempotency-Key` 헤더는 `@idempotent`에게는 키가 없는 것으로, `@coalesce`에게는 키가 있는 것으로 취급됩니다. `required=True`이면 요청은 `400`을 받고, `required=False`이면 캐시되지도 병합되지도 않습니다.
- `@idempotent` 위에 둔 `@coalesce`, 둘 사이에 둔 다른 데코레이터, 또는 둘 아래에 둔 일반 `def` 엔드포인트는 적용될 때 `TypeError`를 발생시킵니다. 둘 사이에 있는 데코레이터는, 그 래퍼가 `functools.wraps`처럼 감싸는 함수를 `__wrapped__`로 가리키면 감지됩니다. 그렇게 하지 않는 데코레이터는 감지할 수 없으며, 이 역시 지원되지 않습니다. 메서드에 사용할 때는 두 데코레이터를 모두 클래스 안에서 적용하거나, 모두 바인딩된 메서드(`obj.method`)에 적용하세요. `@coalesce`에서 바인딩된 메서드에 `@idempotent`를 적용하면 메서드가 바인딩된 객체 없이 엔드포인트를 호출하게 되므로, 이 역시 `TypeError`를 발생시킵니다.

### 최신성과 범위

| 경우 | 요청이 받는 것 |
|---|---|
| 한 이벤트 루프 안 | 요청이 도착하기 전에 나누어 준 응답은 절대 받지 않음 |
| 프로세스 간, Redis가 정상일 때 | 위와 같음. 단, Redis의 데이터가 과거로 되돌아간 경우는 제외(아래 참고) |
| 프로세스 간, Redis 장애 시 | 각 워커 안에서는 위와 같음. 워커 간에는 Redis가 없을 때와 같음 |
| Lua 스크립트를 실행하지 않는 Redis에서 | 각 워커 안에서는 위와 같음. 워커 간에는 Redis가 없을 때와 같음 |
| 동일한 읽기가 실행되는 동안의 쓰기 | 그 읽기의 응답(그 읽기는 쓰기 전에 읽었을 수 있음) |

요청 그룹은 그 실행의 응답을 나누어 줄 때 닫힙니다. 그때부터 도착하는 요청은 새 실행을 시작합니다. 따라서 응답은 길어야 엔드포인트 실행 한 번만큼 오래된 것입니다. 동일한 요청이 실행되는 동안 도착한 요청은, 그 사이에 쓰기가 있었더라도 그 요청의 응답을 받습니다. 이것이 병합의 의미입니다. 클라이언트가 방금 쓴 것을 읽으려면 병합되지 않는 요청을 보내십시오. 예를 들어 그런 요청에는 `key_func`가 `None`을 반환하게 합니다.

Redis `storage_backend`가 없거나, 그 서버가 Lua 스크립트를 실행하지 않으면 요청은 이벤트 루프마다 병합됩니다. 워커가 여러 개라면, 각 워커는 자신에게 도달한 동시 요청 그룹마다 엔드포인트를 한 번 실행합니다.

Lua 스크립트를 실행하는 Redis `storage_backend`가 있으면, 여러 프로세스에 걸친 요청 그룹은 그중 어느 요청도 응답을 받기 전에 Redis에서 스크립트 하나로 닫힙니다. 그때부터 도착하는 요청은 어느 프로세스에서든 새 실행을 시작합니다. 실행은 닫힌 뒤, 응답을 나누어 준 다음에야 그 응답을 Redis에 게시하며, 응답은 2초 동안 남습니다. 게시는 실행이 닫히기 전에 다른 프로세스의 요청이 합류한 경우에만 하며, 그 요청들만 응답을 받습니다. 실행을 닫는 데 실패하거나 전체적으로 100 ms(그 왕복을 모두 포함하며, Redis가 스크립트를 잃었을 때는 2번 더 있습니다)보다 오래 걸리면, 응답은 그대로 나누어 주지만 아무것도 게시하지 않습니다. 그 실행을 기다리던 다른 프로세스의 요청과, 실행이 닫혔다는 것을 Redis가 알기 전에 Redis에서 그 실행에 합류한 요청은 새 실행으로 넘어갑니다. 이는 Redis가 데이터를 유지하는 동안에만 성립합니다. Redis의 상태가 과거로 되돌아가면, 즉 어떤 그룹의 실행 카운터를 잃은 상태에서 시계가 뒤로 조정되었거나, 더 오래된 스냅숏에서 복원되었거나, 페일오버로 이미 확인한 쓰기를 잃으면, 이미 나누어 준 실행이 Redis에서 다시 시작될 수 있고, 그 실행에 합류한 요청은 그 응답을 받습니다. Redis 서버의 시계가 뒤로 건너뛰지 않게 하고(NTP가 slew 방식으로 서서히 조정하게 하십시오), 병합에 쓰는 Redis를 오래된 스냅숏에서 복원하지 마십시오. Redis 장애 중에는 각 워커가 자신의 요청만 병합하며, 두 워커가 같은 요청 그룹에 대해 각각 엔드포인트를 실행할 수 있습니다.

### 병합의 제한 사항

- **기다리는 요청은 자신의 의존성을 계속 보유합니다.** FastAPI는 데코레이터가 실행되기 전에 엔드포인트의 의존성을 해석하므로, 기다리는 각 요청은 자신의 `yield` 의존성이 연 것(예: 데이터베이스 연결)을 요청이 끝날 때까지 보유하며, 기한이 지나 엔드포인트를 직접 실행할 때도 계속 보유합니다. 기다리는 요청이 많으면 연결 풀이 바닥날 수 있습니다. 엔드포인트가 자신의 의존성이 보유한 연결 외에 그 풀에서 연결을 하나 더 가져온다면, 기다리는 요청들이 보유한 연결을 기다리게 될 수 있고, 그동안 그 요청들은 엔드포인트를 기다립니다. 그러면 풀의 타임아웃이나 `wait_timeout`이 될 때까지 아무것도 진행되지 않습니다. 워커에 동시에 도달하는 요청의 수를 제한하거나, `wait_timeout`을 설정하거나, 연결을 의존성이 아니라 엔드포인트에서 가져오십시오.
- **응답을 바꾸는 의존성.** 의존성이 FastAPI의 임시 `Response`에 상태 코드, 헤더, 쿠키를 설정한 요청은 병합되지 않습니다.
- **스트리밍 응답과 파일 응답은** 절대 공유되지 않습니다.
- **`Range` 요청과 조건부 요청은** 절대 병합되지 않습니다.
- **요청 본문.** 64 KiB는 요청을 병합할 수 있는지만 결정할 뿐, 메모리를 제한하지 않습니다. `Content-Length`가 없는 요청(예를 들어 HTTP/2를 통한 요청)의 본문은 크기를 알기 전에 `request.body()`가 전부 메모리로 읽어 들입니다. 요청 본문의 크기는 요청이 들어오는 곳, 즉 신뢰하는 프록시에서 제한하십시오.
- **여러 워커.** Redis `storage_backend`가 없으면 각 워커는 자신의 요청만 병합합니다. 워커가 N개면, 한꺼번에 몰린 동일한 요청에 대해 엔드포인트가 N번 실행될 수 있습니다.

### 워커와 파드 간 병합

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

`storage_backend`로 `RedisBackend`나 `AsyncRedisBackend`를 지정하면, 같은 Redis 데이터베이스, 백엔드의 같은 `prefix`, 같은 `namespace`, 같은 라우트를 쓰는 워커와 파드 사이에서도 요청이 병합됩니다. 엔드포인트를 실행하는 요청은 다른 요청이 더는 합류하지 않도록 Redis에서 실행을 닫고, 응답을 나누어 준 다음 그 응답을 Redis에 게시합니다. 실행이 닫히기 전에 그 실행에 요청이 합류한 각 프로세스는 자신의 응답을 검사할 때처럼 자신의 설정으로 그 응답을 검사한 뒤 그 요청들에 나누어 줍니다. 공유할 수 없는 응답이나 예외는 엔드포인트를 직접 실행하라는 신호로 다른 프로세스에 전달됩니다. `namespace`는 `storage_backend`와 함께라면 필수이고, `storage_backend`와 함께일 때만 지정할 수 있습니다. `InMemoryBackend`는 `storage_backend`가 없을 때처럼 각 이벤트 루프 안에서만 병합합니다.

**Lua 스크립트.** Redis에서의 각 단계는 Lua 스크립트이며, Redis는 그 사이에 다른 명령을 끼우지 않고 실행합니다. 프로세스 간 병합에는 Redis를 쓰는 다른 방법이 없습니다. `EVALSHA`나 `SCRIPT`를 모른다고 답하는 서버(이 명령들의 이름이 바뀌었거나 비활성화된 서버)는 스크립트를 실행하지 않습니다. 이때 그 백엔드 객체에 대해 경고가 한 번 로그에 기록되고, 그 뒤로 그 객체를 쓰는 동안에는 Redis가 없을 때처럼 요청을 각 워커 안에서만 병합합니다. 새 백엔드 객체, 예를 들어 시작하는 프로세스의 객체는 다시 시도합니다. ACL이 거부한 권한(`NOPERM`)이나 그 밖의 오류는 다른 장애와 똑같이 처리되며(아래 참고), 스크립트가 없는 서버로 간주되지 않습니다. `@idempotent`의 락은 같은 백엔드가 스크립트를 실행하는지를 스스로 판단하며, 어느 쪽의 판단도 다른 쪽을 바꾸지 않습니다.

**`namespace`에 넣을 것.** idemptx는 선언된 그대로의 경로(`/{x:int}`와 `/{x:str}`는 서로 다른 라우트입니다), 엔드포인트의 모듈과 정규화된 이름(qualified name), 라우트의 응답 모델(Pydantic 2에서 `Page[Item]` 같은 제네릭 모델은 그 모델과 각 인자의 모듈과 이름으로 구별합니다)과 설정으로 라우트를 구별합니다. 두 응답을 다르게 만드는 그 밖의 요소는 보지 못합니다. 논리적인 앱, 그 데이터 소스, 배포의 리전과 환경, 응답 형식의 버전입니다. 이것들을 `namespace`에 넣고(UTF-8로 최대 1,024바이트이며, 해시되어 Redis 키에 들어갑니다), 롤링 배포의 이전 프로세스와 새 프로세스가 응답을 공유하면 안 될 때 바꾸십시오. 하나의 팩토리가 같은 라우트로 만드는 두 앱이 서로 다른 데이터를 읽는다면 각각 네임스페이스(namespace)가 필요합니다.

```python
def create_app(region: str) -> FastAPI:
    app = FastAPI()

    @app.get('/products')
    @coalesce(storage_backend=redis_backend, namespace=f'catalog/{region}/prod/v3')
    async def products(request: Request) -> list[Product]:
        return await list_products(region)

    return app
```

idemptx는 모든 프로세스에서 같다고 알고 있는 것만으로 응답 모델을 인코딩합니다. 클래스는 모듈과 정규화된 이름으로(단, 그 모듈이 그 이름으로 바로 그 클래스를 담고 있을 때만입니다. 아래 참고), `None`, `Any`, `Union`, `Literal`, 그리고 `list[Item]`이나 `Item | None` 같은 제네릭 별칭(generic alias)과 Pydantic 2의 제네릭 모델은 그 구성 요소로, 그리고 메타데이터(metadata)를 인코딩할 수 있는 `Annotated`입니다. 인코딩할 수 있는 메타데이터는 `None`, 불리언, 정수, 문자열과 이들의 리스트, 튜플, 집합, 딕셔너리, 그런 값을 가진 `annotated_types`의 제약 `Gt`, `Ge`, `Lt`, `Le`, `Interval`, `MultipleOf`, `MinLen`, `MaxLen`, `Len`, 그리고 인자가 그런 값이고 제약이 `gt`, `ge`, `lt`, `le`, `multiple_of`, `min_length`, `max_length` 중에 있는 pydantic `Field`입니다(Pydantic 2에서는 `pattern`이나 `strict` 같은 다른 제약은 인코딩되지 않으며, 부동소수점 수, 함수, `AliasPath`도 마찬가지입니다). 응답 모델이나 설정을 이렇게 인코딩할 수 없는 라우트는 각 이벤트 루프 안에서만 병합되고, 경고가 한 번 로그에 기록됩니다. 예를 들어 응답 모델이 함수 안에서 정의된 클래스, 타입 별칭(`TypeAliasType`이나 `type Items = ...`), 타입 변수, 이름으로 하는 참조(forward reference), Pydantic 1의 제네릭 모델인 라우트, 또는 `Annotated`에 직렬화기나 검증기 같은 다른 메타데이터를 담은 라우트입니다.

클래스를 찾을 수 있는지는 그것이 어떻게 만들어졌는지가 아니라 그 모듈이 무엇을 담고 있는지로 정해집니다. 모듈의 최상위에서 정의된 클래스는 찾을 수 있고, pydantic의 `create_model`이 만든 클래스도 모듈이 만들 때의 이름으로 그것을 담고 있으면 찾을 수 있습니다: `Page = create_model('Page', ...)`, 또는 함수 `make`가 `create_model('Page', ...)`를 반환할 때의 `Page = make()`(Pydantic 1에서는 `__module__=__name__`을 넘기세요. 그렇지 않으면 그 클래스는 `pydantic.main`을 자신의 모듈로 삼습니다). `Rows = create_model('Page', ...)`나 `Rows = make()`처럼 다른 이름으로 담긴 클래스는 찾을 수 없고, 함수 본문에서 `class` 문이 정의한 클래스(정규화된 이름에 `<locals>`가 들어 있습니다)도 함수가 그것을 반환하고 모듈이 그 이름으로 담고 있더라도 찾을 수 없습니다. 그 라우트는 각 이벤트 루프 안에서만 병합됩니다. idemptx는 이를 요청마다, 그리고 Redis에서 선점할 때마다 다시 확인합니다. 모듈이 그 이름으로 다른 클래스를 담게 되거나 아무것도 담지 않게 된 순간부터 그 라우트의 요청은 각 이벤트 루프 안에서만 병합되며, 다른 프로세스의 실행을 기다리는 요청 그룹에 합류하지 않습니다. idemptx가 확인할 수 없는 것은 한 이름이 모든 프로세스에서 같은 클래스를 가리킨다는 점입니다. 한 실행에 참여하는 각 프로세스는 선점부터 마지막 응답을 나누어 줄 때까지 그 이름으로 같은 클래스를 담고 있어야 합니다. 다른 프로세스가 아직 이전 클래스로 실행되는 동안 이름이 가리키는 클래스를 바꾸려면(롤링 배포처럼) `namespace`도 함께 바꾸세요(위 참고).

|  | `@idempotent` | Redis를 쓰는 `@coalesce` |
|---|---|---|
| 목적 | 키마다 한 번 실행하고, 재시도에 재생 | 동시에 들어온 동일한 요청이 한 번의 실행을 공유 |
| Redis 장애 시 | 요청이 `500`을 받음 | 각 워커 안에서 병합, 오류 없음 |
| Redis가 느릴 때 | 요청이 Redis를 기다림 | 작업마다 최대 100 ms, 그 뒤에는 장애로 취급 |
| Redis에 저장하는 것 | 응답(`key_ttl`)과 락 | 선점(3초, 갱신됨), 카운터, 응답(2초) |
| 보장 | Redis가 정상인 동안 한 키에 대해 두 번째 실행 없음 | 최선의 노력(‘최신성과 범위’ 참고) |

**Redis 장애 시 또는 Redis가 느릴 때.** 병합은 fail-open입니다. Redis 오류나 100 ms보다 오래 걸리는 작업은 요청을 실패시키지 않으며, 요청은 대신 자신의 워커 안에서 병합됩니다. 작업마다 자신만의 100 ms가 있으며, 이는 그 작업의 모든 왕복을 포함합니다. 선점, 폴링, 응답을 나누어 주기 전에 실행을 닫는 단계, 그리고 나누어 준 뒤 백그라운드에서 하는 응답 게시나 실행 해제입니다. 여기서는 세 가지를 구분해야 합니다. 100 ms는 요청이 작업을 기다리는 시간이며, 그 뒤 요청은 작업을 포기합니다. 요청이 작업을 포기한 뒤, 또는 작업이 속한 처리가 멈춘 뒤에는 idemptx가 그 작업을 위해 새 명령을 보내지 않습니다. 예를 들어 `NOSCRIPT` 응답 뒤에 오는 `SCRIPT LOAD`와 두 번째 `EVALSHA`가 그렇습니다. idemptx가 요청이 취소되었다는 것을 알게 되면, 그때부터 그 요청을 위해 어떤 Redis 명령도 시작하지 않습니다. 예외는 자신이 선점한 실행의 해제와, 닫는 단계를 이미 보낸 실행의 응답 게시뿐입니다. 또한 같은 그룹의 다른 요청이 넘겨받을 수 없는 실행에 대해서는 선점 갱신을 멈춥니다. 그래도 이미 보낸 명령의 응답은 그 100 ms 안에서 기다려 반영하므로, 그 선점이 시작한 실행은 같은 그룹의 다른 요청에게 넘어가거나 해제됩니다. idemptx가 직접 기다리는 동안(Redis, 일반 `def` 엔드포인트의 워커 스레드, 실행을 닫거나 넘기는 일을 기다리는 동안) 도착한 취소는, 요청이 다음으로 진행하기 전에 idemptx가 알게 됩니다. 그때부터는 취소가 아직 요청에 전달되지 않았더라도 선점, 폴링, 닫는 단계 중 어느 것도 시작되지 않으며, `NOSCRIPT` 응답 뒤에 오는 `SCRIPT LOAD`와 두 번째 `EVALSHA`도 시작되지 않습니다. 실행의 선점은 이와 별도로 자신만의 task에서 갱신됩니다. 이 task는 요청이 취소된 순간이 아니라 idemptx가 취소를 알게 된 시점에 멈춥니다. 따라서 그 사이에 이 task가 시작한 갱신이나 갱신에 필요한 `SCRIPT LOAD`는 여전히 Redis에 도달해 선점을 갱신할 수 있습니다. 그 뒤 요청은 원래대로 그 실행을 해제하거나 닫으며, 요청이 그 실행을 기다리는 프로세스들은 그것을 다시 선점하거나 그 응답을 받습니다. `async def` 엔드포인트는 요청 자신의 task에서 실행됩니다. 취소는 엔드포인트의 코드로 전달되며, idemptx는 취소가 엔드포인트 밖으로 나온 뒤에야 그것을 알게 됩니다. 그때까지 엔드포인트는 여전히 실행 중이고(예: `finally` 블록의 정리 작업), 선점은 평소처럼 갱신됩니다. 다음 두 경우는 그대로 둡니다. 자신의 task를 취소한 뒤 정상적으로 반환하는 엔드포인트는 그 실행이 여전히 닫히고 게시될 수 있습니다. 취소를 잡아서 다른 예외(`HTTPException` 등)를 발생시키는 엔드포인트는 idemptx가 그 예외만 보게 되며, 엔드포인트의 다른 예외와 똑같이 처리합니다(anyio 취소 스코프의 취소가 아직 대기 중이면 실행을 닫기 전에 그것을 받습니다). 취소된 요청이 실행하던 일반 `def` 엔드포인트는 끝까지 실행되고, 그 응답은 그 워커에 있는 같은 그룹의 요청들에게는 가지만 다른 프로세스에는 가지 않습니다. 그 실행은 닫히지도 게시되지도 않으며, 선점은 더 이상 갱신되지 않고, 엔드포인트가 반환된 뒤에(그때까지 만료되지 않았다면) 해제됩니다. 요청이 그 실행을 기다리던 프로세스들은 선점이 만료되거나 해제되는 시점 중 더 이른 때에 그것을 다시 선점합니다. 따라서 취소된 요청이 아직 엔드포인트를 실행하는 동안 다른 워커가 그 엔드포인트를 실행할 수 있습니다. 이미 redis-py에 넘긴 명령은 클라이언트의 몫입니다. 클라이언트 풀의 연결로 나가며, 클라이언트의 `retry` 설정에 따라 다시 보내질 수 있고, 요청이 포기한 뒤에 Redis에 도착할 수도 있습니다. 스크립트는 이를 고려합니다(늦게 도착한 선점은 새 실행을 시작하며 닫힌 실행을 다시 열지 않고, 실행이 끝난 소유자의 쓰기는 아무것도 바꾸지 않습니다). 실패하거나 너무 오래 걸린 선점이나 폴링은 서킷 브레이커(circuit breaker)를 엽니다. 서킷 브레이커는 5초 동안 새 선점과 폴링을 Redis로 보내지 않고(열릴 때 경고를, 다시 닫힐 때 info 메시지를 로그에 기록합니다), 그다음 하나를 통과시켜 Redis를 확인합니다. 실행이 선점을 갱신하거나, 닫거나, 게시하거나, 해제하려고 보내는 것은 서킷 브레이커를 열지 않으며, 열려 있는 동안에도 Redis로 보내지므로 그 실행을 기다리는 프로세스들은 기다림을 멈춥니다. 엔드포인트를 실행하는 중에 종료된 프로세스는 1초마다 하던 선점 갱신을 멈춥니다. Redis에 도달한 마지막 갱신(프로세스가 종료될 때 아직 전송 중이던 것일 수도 있습니다) 후 3초가 지나면 선점이 만료되고, 요청이 기다리던 프로세스가 그 실행을 선점해 엔드포인트를 실행합니다. 요청 그룹은 Redis에서 실행 선점을 최대 3번 시도하며, 그 뒤에는 자신의 워커 안에서 엔드포인트를 실행합니다.

**클라이언트.** 동기 `RedisBackend`의 클라이언트에는 `socket_timeout`을 설정하십시오. 응답하지 않게 된 Redis에 대한 호출은 타임아웃될 때까지 이벤트 루프마다 40개인 워커 스레드 중 하나를 차지하며, `socket_timeout`이 없는 클라이언트에 데코레이터를 적용하면 경고가 로그에 기록됩니다. 백엔드는 `@idempotent`의 백엔드와 같아도 되며, 이때 병합은 그 연결 풀을 공유합니다. 둘의 키는 서로 분리됩니다(`prefix` 뒤에 `coalesce:`). `BlockingConnectionPool`을 쓰면 병합의 폴링과 `@idempotent`의 락 갱신이 같은 연결을 기다리게 됩니다. 병합에는 전용 클라이언트 위에 만든 백엔드를 쓰십시오.

**효과가 있는 경우.** 다른 요청이 합류하지 않는 요청은 Redis 왕복 2번(선점, 그리고 응답을 받기 전에 기다리는, 실행을 닫는 단계)이 들고, 엔드포인트가 실행되는 동안 1초마다 1번이 더 듭니다. 다른 프로세스가 합류한 실행은 응답 게시로 1번이 더 듭니다. 자신의 프로세스에 있는 요청은 이것을 기다리지 않지만, 다른 프로세스의 요청은 기다리며, 게시 뒤의 첫 폴링에서 응답을 받습니다. Redis가 스크립트를 다시 로드해야 할 때(재시작이나 `SCRIPT FLUSH` 뒤)는 스크립트 하나마다 2번 더 듭니다. 다른 프로세스의 실행을 기다리는 요청은 처음 0.5초 동안 10 ms마다, 5초까지 50 ms마다, 그 뒤에는 100 ms마다 폴링합니다. 50~100 ms 이상 걸리는 엔드포인트는 측정을 시작할 지점이지 기준선이 아닙니다. 병합을 쓸 때와 쓰지 않을 때의 지연 시간, 그리고 `DEBUG` 로그에서 공유된 응답을 받은 요청의 비율을 비교하십시오.

**느린 파드 하나가 다른 파드를 느리게 합니다.** 다른 파드의 실행에 합류한 요청은 그 파드를 기다립니다. 엔드포인트가 호출하는 대상에는 자체 기한을 두십시오. 반환되지 않는 엔드포인트는 선점을 계속 살려 두고 다른 프로세스를 계속 기다리게 하기 때문입니다. `wait_timeout`도 설정하십시오.

**Redis.** 병합에는 Redis 7 또는 8이 필요하며, Lua 스크립트를 실행하는 Redis여야 합니다. 선점 스크립트는 쓰기 전에 `TIME`을 읽는데, Redis는 7부터 이를 스크립트의 효과로 복제합니다. 필요한 권한은 ‘Redis 호환성’에 있습니다. 요청 그룹마다 Redis는 수명이 짧은 키 몇 개를 보관합니다. 실행의 선점(최대 3초, 실행 중에는 갱신됨), 실행 카운터(마지막 쓰기 후 5초), 다른 프로세스가 합류한 실행이 닫힌 뒤 응답으로 대체되는 표시(최대 3초), 그리고 본문과 헤더보다 3분의 1 정도 큰 응답(2초 동안)입니다. 동시에 처리 중일 수 있는 라우트의 가장 큰 응답을 기준으로 메모리를 계획하고, `@idempotent`처럼 축출에 경보를 설정하십시오.

엣지(edge)에서 병합하는 편이 더 맞다면, 프록시와 CDN도 이 기능을 제공합니다. 예를 들어 nginx의 `proxy_cache_lock`입니다.

---

## 🔀 비동기 Redis 백엔드

```python
import redis.asyncio as aioredis
from idemptx.backend import AsyncRedisBackend

async_client = aioredis.Redis(host='localhost', port=6379, db=0)
async_backend = AsyncRedisBackend(async_client)
```

---

## 🧩 Redis 호환성

| 지원 | CI에서 테스트 |
|---|---|
| redis-py `>=4.5.5,<9` | 4.5.5, 최신 5.x·6.x·7.x, 그리고 범위가 허용하는 최신 릴리스 |
| Redis 서버 7.x, 8.x | `redis:7-alpine` 및 `redis:8-alpine`, 단독(standalone) 구성 |
| 백엔드 | `RedisBackend`(동기) 및 `AsyncRedisBackend`(`redis.asyncio`) |
| 클라이언트 설정 | RESP2 및 RESP3(`protocol=2` / `3`), `decode_responses` 켜기 또는 끄기 |

idemptx는 전달받은 클라이언트를 있는 그대로 사용합니다. 프로토콜, 재시도, 타임아웃, 풀을 절대 변경하지 않습니다. 아래에서는 그 설정들이 idemptx에 어떤 의미인지 설명합니다.

- **4.5.5인 이유**: idemptx는 정상 동작 중에도 진행 중인 Redis 명령을 취소합니다. 예를 들어 요청이 끝날 때 아직 회신을 기다리고 있는 락 갱신이 그렇습니다. 그보다 이전 redis-py 버전에서는 비동기 명령을 취소하면 같은 연결의 이후 명령이 그 회신을 읽게 되어, 어떤 요청이 다른 요청의 캐시된 응답을 받을 수 있습니다(4.2.0부터 4.4.3까지와 4.5.0부터 4.5.3까지, [CVE-2023-28858](https://github.com/advisories/GHSA-24wv-mv5m-xv4h) 및 [CVE-2023-28859](https://github.com/advisories/GHSA-8fww-64cx-x8p5)). 또는 연결을 사용할 수 없게 될 수 있습니다(4.4.4와 4.5.4, 아래에서 설명하는 락의 `WATCH`/`MULTI` 폴백에서).
- **Lua 스크립트**: 락 작업은 Lua 스크립트로 실행됩니다(`EVALSHA`, 그리고 서버가 `NOSCRIPT`로 응답할 때, 예를 들어 `SCRIPT FLUSH`나 재시작 후에는 `SCRIPT LOAD`). 이 명령들을 전혀 모르는 서버에서만 폴백이 사용되며, 락에만 해당합니다. 경고가 한 번 로그에 기록되고, 대신 동등한 `WATCH`/`MULTI`/`EXEC` 트랜잭션이 실행됩니다. 이 명령들을 거부하는 ACL(`NOPERM`)은 우회하지 않으며, 해당 작업은 예외를 발생시킵니다. Redis 사용자에게 필요한 권한은 아래 ‘ACL 권한’에 나와 있습니다. `@coalesce`에는 폴백이 없습니다. 아래 해당 항목을 참고하십시오.

  폴백은 각 트랜잭션의 읽기와 명령을 그 `WATCH`를 보낸 연결에서 보내거나, 아예 보내지 않습니다. 그 사이에 그 연결이 다시 연결해야 하게 되면(예를 들어 애플리케이션이 클라이언트의 연결 풀에 `disconnect()`를 호출했을 때), idemptx는 이를 거부하므로 거부한 것은 새 연결에서 보내지지 않으며, 작업을 `WATCH`부터 다시 시작합니다. 트랜잭션 동안 연결이 실패한 경우(연결 오류나 타임아웃으로, redis-py는 감시하는 동안 이에 대해 `WatchError`를 발생시킵니다)에도 다시 시작합니다. 이러한 연결 문제는 함께 세며, 다시 시작은 최대 세 번이고, 네 번째에서 작업은 `redis.ConnectionError`를 발생시키는데, 이는 스토리지 장애입니다(‘스토리지 장애’ 참고). 감시 중인 키의 변경이나 애플리케이션의 응답 콜백(response callback)이 발생시킨 `WatchError`는 횟수에 포함되지 않으며, 이전과 마찬가지로 발생할 때마다 횟수 제한 없이 작업을 다시 시작하게 합니다. 이 `redis.ConnectionError`는 아무것도 기록되지 않았다는 뜻이 아닙니다. 그 전에 보낸 각 `MULTI` ... `EXEC`는 각자의 `WATCH` 아래에서, 그 `WATCH`의 연결에서 실행되고 그 응답만 유실되었을 수 있으므로(모든 응답이 유실되면 `WATCH`마다 하나씩 최대 네 개), 결과는 알 수 없습니다.

  트랜잭션 동안 idemptx는 그 연결 객체에 `connect`, `connect_check_health`, `retry`를 설정합니다. 연결은 다시 연결하기를 거부하고, 클라이언트의 재시도 정책은 관여하지 않으므로, redis-py가 트랜잭션의 명령을 스스로 다시 보내는 일은 없습니다(redis-py 5.0.2부터는 `WatchError`나 모든 예외에 재시도하는 클라이언트가, 감시 중인 키가 변경된 것을 `EXEC`가 발견한 뒤 `WATCH` 없이 `MULTI` ... `EXEC`를 다시 보냅니다). 이 때문에 트랜잭션 동안 redis-py가 어떤 오류를 `WatchError`로 바꾸는지도 달라집니다. 클라이언트의 정책이 어떤 오류를 나열하든 감시하는 동안의 연결 오류나 타임아웃은 변환되므로, 예를 들어 클라이언트가 `TimeoutError`에만 재시도하더라도 그때 응답이 유실되면 연결 문제가 되어 작업이 다시 시작됩니다. 다른 오류가 어떻게 나오는지는 redis-py에 달려 있습니다. `MULTI` ... `EXEC`가 실행된 뒤 애플리케이션의 응답 콜백이 발생시킨 `ValueError`는 한 번만 나오며, 트랜잭션은 한 번만 반영됩니다. 나머지는 redis-py에 맡깁니다. 새 연결을 설정하는 명령, 애플리케이션의 연결 콜백(connect callback)이 보내는 명령, 트랜잭션을 끝내는 `UNWATCH`, 그리고 연결이 풀로 돌아간 뒤의 클라이언트 재시도 정책입니다. 직접 만든 `connection_class`는 redis-py의 연결처럼 `connect`와 `connect_check_health`를 통해서만 연결해야 하며, 그 객체에 이 메서드들과 `retry`를 설정할 수 있게 해야 합니다. 설정할 수 없으면 작업은 트랜잭션의 어떤 내용도 보내기 전에 `TypeError`를 발생시킵니다. 이때 요청은 이미 락을 가지고 있을 수 있고(트랜잭션이 필요 없는 `SET NX`로 얻습니다), 락을 확인하거나 해제할 때 실패합니다. 그러면 락은 `lock_ttl`이 끝날 때까지 남으며, 다른 스토리지 장애와 마찬가지로 처리됩니다.

  트랜잭션 동안 클라이언트의 재시도 정책을 바꾸는 것은 지원하지 않습니다. `set_retry()`는 락 작업이 진행 중이지 않을 때 클라이언트에 호출하세요. `set_retry()`는 사용 중인 연결에도 정책을 설정하므로, 트랜잭션 동안 호출하면 새 정책이 트랜잭션의 나머지 단계에 적용되고, 트랜잭션이 끝난 뒤에도 남습니다. 새 정책이 거부를 `WatchError`로 바꾸더라도 거부는 여전히 한 번 한 번 횟수에 포함되며, 이때는 감시 중인 키의 변경도 횟수에 포함될 수 있습니다. 새 정책은 제어를 돌려주기 전에 여러 번 거부를 겪을 수 있고 그 하나하나가 횟수에 포함되므로, 작업이 더 일찍 포기할 수 있습니다. 다만 정책이 바뀐 트랜잭션 안에서 연결이 실패하면(연결 오류나 타임아웃) 횟수에 포함되지 않을 수 있으므로, 작업이 세 번보다 많이 다시 시작될 수 있습니다. ‘최대 세 번 다시 시작’이라는 한도는 클라이언트 설정이 바뀌지 않는 동안에만 성립합니다. 모든 예외에 끝없이 재시도하는 새 정책은 작업을 클라이언트 자신의 재시도 안에 묶어 두어 idemptx가 손쓸 수 없게 만들 수 있으며, 이는 그 설정이 어떤 명령에든 그렇게 하는 것입니다.
- **ACL 권한**: idemptx는 자신의 `prefix`(기본값 `idempotency:`)로 시작하는 키만 사용합니다. `GET`, `SET`, `DEL`, `PEXPIRE`, `EXISTS`를 실행하며(그중 일부는 Lua 스크립트 안에서 실행됩니다. Redis는 스크립트가 실행하는 명령도 사용자의 권한과 대조합니다), 스크립트를 실행하기 위해 `EVALSHA`와 `SCRIPT LOAD`를 실행합니다. idemptx용 Redis 사용자에게는 다음 권한만 필요하며, 다른 권한은 필요하지 않습니다(비밀번호는 직접 정한 것으로, 키 패턴은 사용하는 `prefix`로 바꾸십시오):

  ```text
  ACL SETUSER idemptx on >password ~idempotency:* +get +set +del +pexpire +exists +evalsha +script|load
  ```

  Lua 스크립트를 지원하지 않는 서버에서는 락의 폴백이 스크립트 대신 `WATCH`, `MULTI`, `EXEC`, `UNWATCH`를 실행하므로, `+evalsha +script|load` 대신 `+watch +multi +exec +unwatch`가 필요합니다. 이것들이 idemptx 자체가 사용하는 명령입니다. 연결하는 데 redis-py는 추가 권한이 필요하지 않습니다(`AUTH`와 `HELLO`에는 권한이 필요 없습니다). redis-py 5 이상은 `CLIENT SETINFO`도 보내고, 거부되면 무시합니다. 이때 Redis는 그 거부를 `ACL LOG`에 기록하는데, `+client|setinfo`를 부여하면 이를 피할 수 있습니다. 0이 아닌 데이터베이스, `client_name` 또는 `health_check_interval`로 생성한 클라이언트에는 각각 `+select`, `+client|setname`, `+ping`도 필요합니다. 애플리케이션이 같은 클라이언트로 하는 그 밖의 작업에는 각각 필요한 권한이 따로 있어야 합니다.

  권한이 없다고 해서 항상 오류 응답으로 드러나지는 않습니다. `EVALSHA`가 없으면(또는 재시작 후처럼 서버에 스크립트가 로드되어 있지 않을 때 `SCRIPT LOAD`가 없으면), 요청은 락을 획득하지만 갱신하지도 해제하지도 못합니다. 그 요청은 엔드포인트가 실행되기 전에 `500`으로 실패하고, 같은 키로 한 재시도는 `lock_ttl`이 만료될 때까지 `409`를 받으며, 그 뒤에는 다시 `500`을 받습니다. `DEL`이 없으면 응답은 평소처럼 저장되고 재생되지만, 저장할 때마다 오류가 로그에 기록되고(`Could not confirm storing the response ...`), 그 락은 `lock_ttl`이 만료될 때까지 남습니다.
- **`HELLO`를 지원하지 않는 서버와 프록시**: redis-py 8은 기본적으로 RESP3을 사용하며, 모든 연결을 `HELLO`로 시작합니다. Redis 6 이전 버전과 일부 프록시 및 Redis 호환 서비스는 이를 지원하지 않습니다. 이 경우 redis-py 8.2는 경고와 함께 RESP2로 폴백하지만, 8.0과 8.1은 `unknown command 'HELLO'`로 실패하며, Python 3.10에서 pip이 설치하는 버전이 바로 8.1입니다(8.2는 Python 3.11이 필요합니다). 이런 서버에는 `protocol=2`로 클라이언트를 생성하십시오: `redis.Redis(host='localhost', port=6379, protocol=2)`(redis-py 5 이상).
- **redis-py 8의 연결 수 제한**: redis-py 8 클라이언트는 최대 100개의 연결을 엽니다(`max_connections`, 이전 버전에는 제한이 없음). 연결이 하나 더 필요한 명령은 `MaxConnectionsError`로 즉시 실패하며, 이는 idemptx에게 스토리지 장애입니다(‘스토리지 장애’ 참고). `AsyncRedisBackend`는 동시에 클라이언트를 사용하는 요청의 수를 제한하지 않습니다(`RedisBackend`는 이벤트 루프당 최대 40개의 워커 스레드에서 호출을 실행합니다). 하나의 클라이언트에서 애플리케이션 자체의 명령을 포함해 100개가 넘는 명령이 동시에 진행될 수 있다면, `max_connections`를 늘리거나 `BlockingConnectionPool`을 사용해 추가 명령이 연결을 기다리게 하고, 무한정 기다리지 않도록 `timeout`을 지정하십시오:

  ```python
  pool = aioredis.BlockingConnectionPool.from_url('redis://localhost:6379/0', max_connections=100, timeout=2)
  async_client = aioredis.Redis(connection_pool=pool)
  ```

- **재시도와 타임아웃**은 redis-py 버전과 클라이언트 생성 방식에 따라 다릅니다(동기와 비동기 모두 같으며, 타임아웃은 `socket_connect_timeout`과 `socket_timeout`을 말합니다):

  | redis-py | 재시도, `Redis(...)` | 재시도, `Redis.from_url(...)` | 연결 및 읽기 타임아웃 |
  |---|---|---|---|
  | 4.5.5–5.x | 없음(`retry_on_timeout=True`이면 1회) | 없음 | 없음(무한정 대기) |
  | 6.x, 7.x | 3 | 없음 | 없음(무한정 대기) |
  | 8.x | 10 | 없음 | 5초 |

  요청은 `lock_ttl / 3`초마다 락을 갱신합니다(기본값 `lock_ttl=30`에서는 10초). 하나의 명령이 모든 재시도를 포함해 그 시간 안에 충분히 여유 있게 끝나도록 `socket_timeout`을 정하십시오. 그렇지 않으면 멈춘 연결이 락이 만료될 때까지 갱신을 지연시킬 수 있고, 그러면 같은 키로 재시도할 때 엔드포인트가 두 번째로 실행됩니다. 재시도는 연결할 수 없는 Redis에 대한 호출이 실패하기까지의 시간도 늘리며, `wait_timeout`은 호출을 중간에 끊지 않습니다. 버전마다 바뀌는 기본값에 의존하기보다, 클라이언트에 `retry`와 `socket_timeout`을 직접 설정하십시오.

  재시도는 Redis가 재시작되거나 페일오버될 때도 중요합니다. 이때 클라이언트의 연결 풀에 있는 연결이 닫히며, 재시도가 없으면 각 연결의 첫 번째 명령이 `ConnectionError`로 실패할 수 있습니다. idemptx에게 이는 스토리지 장애입니다(‘스토리지 장애’ 참고). 요청은 엔드포인트가 실행되기 전에 `500`을 받으므로 아무것도 두 번 실행되지 않지만, 각 프로세스는 연결이 교체될 때까지 몇몇 요청에 `500`으로 응답합니다. 테스트에서는 redis-py 4.5.5, 4.6, 5.3의 비동기 클라이언트(5.3은 `Redis(...)`로 생성한 경우에만)와 redis-py 8.1의 `redis.asyncio.Redis.from_url(...)`에서 이런 일이 일어났고, 동기 클라이언트는 스스로 다시 연결했습니다. `ConnectionError`와 `TimeoutError`에 대해 재시도하면, 테스트한 모든 redis-py 버전에서 이를 피할 수 있었습니다. 예를 들어 다음과 같이 20~100 ms 간격으로 두 번 재시도합니다.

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

  비동기 클라이언트에는 `redis.asyncio.retry`의 `Retry`가, 동기 클라이언트에는 `redis.retry`의 `Retry`가 필요하며, `Redis.from_url(...)`도 같은 인수를 받습니다. `retry_on_error`를 빼지 마십시오. redis-py 4.x에서는 `retry`만으로는 실패를 막지 못했습니다. `socket_connect_timeout`도 설정하십시오. 그렇지 않으면 redis-py 8은 연결에 최대 5초를 기다립니다.

  재시도는 실패하는 명령에 걸리는 시간을 늘리며, 타임아웃은 그 합계를 제한하지 않습니다. 각 타임아웃은 한 단계에만 적용됩니다. 재시도는 다시 연결하는데, 연결에 최대 `socket_connect_timeout`이 걸리고, redis-py가 연결을 준비하려고 보내는 각 명령(redis-py 버전과 클라이언트 설정에 따라 `HELLO`, `CLIENT SETINFO`, `CLIENT MAINT_NOTIFICATIONS`, `SELECT` 등)마다 최대 `socket_timeout`이 걸리며, 그 뒤에 명령 자체가 다시 최대 `socket_timeout`을 기다립니다. 위 설정과, 그 명령에 전혀 회신하지 않는 서버로 한 테스트(동기 클라이언트와 비동기 클라이언트의 결과가 같았습니다)에서, 서버가 준비 명령에 바로 회신하면 테스트한 모든 redis-py 버전(4.5.5, 4.6, 5.3, 6.4, 7.4, 8.1, 8.2)에서 명령이 3.1초 뒤에 실패했습니다. 서버가 각 준비 명령에 0.9초 뒤에 회신하면, 명령은 redis-py 4.5.5와 4.6에서 3.1초, 5.3, 6.4, 7.4에서 8.5초, 8.1과 8.2에서 14초(기본값 `db=0` 대신 `db=1`이면 16.7초) 뒤에 실패했습니다. 이는 기본값 `lock_ttl=30`에서 락 갱신 사이의 간격인 10초보다 깁니다. redis-py 8.1과 8.2는 기본적으로 `CLIENT MAINT_NOTIFICATIONS ON`도 보내며, Redis 7.4와 8.12가 이 명령에 오류로 회신하는데도 그 회신을 기다립니다. 클라이언트에서 유지 보수 알림(maintenance notifications)을 끄거나 서버가 그 오류를 바로 보낸 경우에는 명령이 11.3초(`db=1`이면 14초) 뒤에 실패했습니다. 실패하는 명령이 얼마나 걸리는지 사용하는 클라이언트, 네트워크, Redis로 측정하고, 위에서 설명한 대로 그 시간이 `lock_ttl / 3`보다 충분히 짧도록 타임아웃, 재시도 횟수, `lock_ttl`을 고르십시오.
- **메모리 한도와 축출**: idemptx가 저장하는 모든 키에는 TTL이 있으므로(캐시된 응답에는 `key_ttl`, 락에는 `lock_ttl`), Redis가 `maxmemory`에 도달하면 `noeviction`을 제외한 모든 `maxmemory-policy`가 `volatile-*` 정책을 포함해 이 키들을 축출할 수 있습니다. 응답이 축출되면 재시도가 엔드포인트를 다시 실행합니다. 락이 축출되면 첫 번째 요청이 아직 엔드포인트를 실행하는 동안 재시도가 엔드포인트를 실행합니다. 첫 번째 요청은 다음 갱신 시점에 엔드포인트가 아직 실행 중이면 `Lost idempotency lock ...`을 로그에 기록합니다. Redis 7.4와 8.12를 `maxmemory` 이상으로 채운 테스트에서, 축출하는 모든 정책이 저장된 응답을 축출했고, `allkeys-lfu`와 `volatile-lfu`를 제외한 모든 정책이 엔드포인트가 실행 중인 요청의 락도 축출해, 재시도가 엔드포인트를 두 번째로 실행했습니다.

  `noeviction`에서는 Redis가 모든 키를 유지하는 대신, 메모리를 더 쓸 수 있는 명령을 거부합니다. Redis는 `OOM command not allowed when used memory > 'maxmemory'`로 회신하며, redis-py는 이를 `ResponseError`의 일종인 `OutOfMemoryError`로 발생시킵니다(redis-py 4.5.5는 일반 `ResponseError`를 발생시킵니다).

  - 락이 필요한 요청은 `500`으로 실패하고 엔드포인트를 실행하지 않습니다. 아직 락을 보유한 요청의 재시도도 마찬가지입니다. Redis가 그 `SET NX`도 거부하므로 `409` 대신 `500`을 받습니다.
  - 저장된 응답은 계속 재생됩니다.
  - 이미 엔드포인트를 실행 중인 요청은 락을 유지하지만(락 갱신은 계속 동작합니다), 응답 저장은 실패합니다. 이는 스토리지 장애입니다(위의 ‘스토리지 장애’ 참고). 클라이언트는 그래도 응답을 받고, 오류는 로그에 기록되며(`Could not confirm storing the response ...`), `on_cache_error`가 적용됩니다. 따라서 락이 만료되고 Redis에 다시 공간이 생긴 뒤에 오는 재시도는 엔드포인트를 다시 실행합니다.

  따라서 idemptx가 사용하는 Redis에는 `maxmemory-policy noeviction`을 사용하고, 가능하면 idemptx 전용 Redis를 두십시오. 이 정책은 서버 전체에 적용되므로, 축출에 의존하는 캐시와 함께 쓸 수 없습니다. `maxmemory`는 [`key_ttl` 선택하기](#key_ttl-선택하기)의 추정치보다 넉넉한 여유를 두고 설정하고, `used_memory`(`INFO memory`의 항목)가 그 값에 이르기 훨씬 전에 경보가 울리게 하십시오. `evicted_keys`(`INFO stats`의 항목)는 0으로 유지되어야 합니다. Redis의 기본값은 `noeviction`이지만, 캐시로 구성된 서버는 그렇지 않을 수 있고, Amazon ElastiCache의 기본 파라미터 그룹은 `volatile-lru`를 사용합니다([Engine specific parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html)). `CONFIG GET maxmemory-policy`나 사용하는 서비스의 설정을 확인하십시오.
- **Redis `storage_backend`를 쓰는 `@coalesce`.** 이 경우에도 Lua 스크립트를 실행하며, 그 밖에는 아무것도 실행하지 않습니다. 트랜잭션은 없고, Lua 스크립트가 없는 서버에서의 폴백도 없습니다. 그런 서버에서는 각 워커 안에서만 병합합니다(경고를 한 번 로그에 기록합니다. ‘워커와 파드 간 병합’ 참고). 백엔드의 `prefix` 아래에 있는 키만 쓰며, `EVALSHA`, `SCRIPT LOAD`(서버가 `NOSCRIPT`로 응답할 때)를 실행하고, 스크립트 안에서 `GET`, `SET`, `DEL`, `PEXPIRE`, `EXISTS`, `TYPE`, `STRLEN`, `PTTL`, `TIME`을 실행합니다. 이를 위한 Redis 사용자에게는 위의 권한 외에 `+type +strlen +pttl +time`이 더 필요합니다. `INCR`도, `WATCH`, `MULTI`, `EXEC`도 필요하지 않습니다. 거부된 명령은 작업을 실패시키고, 병합은 이를 다른 Redis 장애와 똑같이 처리하며, 스크립트가 없는 서버로 간주하지 않습니다. 예를 들어 `SCRIPT LOAD`가 없으면, 병합은 서버가 스크립트를 잃을 때(재시작, `SCRIPT FLUSH`)까지 동작하고, 그 뒤로는 스크립트를 다시 로드해야 하는 작업마다 실패합니다.
- **테스트하지 않았고 지원하지 않는 것**: Redis Cluster, Redis Sentinel, TLS(`rediss://`), hiredis 파서, 클라이언트 측 캐싱. `@coalesce`도 `@idempotent`와 마찬가지입니다. 특히 Redis Cluster에서는 락의 `WATCH`/`MULTI` 폴백이 동작하지 않으며, 락 스크립트는 한 요청의 캐시 항목과 락이 같은 슬롯(slot)에 있어야 합니다. 이를 위해 키는 멱등성 키를 `{...}` 해시 태그(hash tag)에 넣는데, `{`나 `}`가 들어간 `prefix`는 이를 깨뜨립니다. `prefix`에는 중괄호를 쓰지 마십시오.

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

- **Request 매개변수**: 엔드포인트에는 `Request` 타입 어노테이션이 붙은 매개변수가 필요하며, 이름은 상관없습니다. `async def`와 일반 `def` 엔드포인트를 모두 지원합니다(일반 함수는 FastAPI에서처럼 스레드 풀에서 실행됩니다).
- **반환값**: 반환한 `Response`는 그대로 캐시됩니다. 그 밖의 값(dict, list, Pydantic 모델)은 데코레이터가 FastAPI와 같은 방식으로 직렬화하며, 라우트의 `response_model`(및 그 `response_model_include` / `exclude` / `by_alias` / `exclude_*` 옵션), `response_class`, `status_code`를 사용합니다. 엔드포인트(`response: Response`)나 그 의존성이 FastAPI의 임시 `Response`에 설정한 상태 코드, 헤더, 쿠키는 FastAPI와 똑같이 적용되며, 거기서 설정한 5xx는 캐시되지 않습니다. 엔드포인트가 그 응답을 선언하지 않아도 얻을 수 있도록, 데코레이터는 FastAPI가 검사하는 함수 시그니처에 숨겨진 키워드 전용 매개변수(`_idemptx_response`, 엔드포인트에 같은 이름의 매개변수가 이미 있으면 숫자 접미사가 붙음)를 추가합니다. 이 매개변수는 OpenAPI 스키마에 나타나지 않습니다. FastAPI와 마찬가지로, 엔드포인트가 직접 `Response`를 반환하면 그 임시 응답에 가한 변경은 무시됩니다. 데코레이트된 함수는 엔드포인트가 일반 `def`인 경우에도 항상 코루틴 함수이므로, 직접 호출하면 코루틴이 반환됩니다. 이를 await하면 `Response`를 얻으며, 함수를 자신의 라우트 밖에서 호출하면 엔드포인트가 반환한 값 중 `Response`가 아닌 값은 일반 JSON으로 렌더링됩니다. 예외는 `required=False`이고 요청에 `Idempotency-Key`가 없는 경우입니다. 이때 엔드포인트는 락도 캐시도 없이 실행되며(`required` 참고), await하면 엔드포인트 자신의 반환값(예: `dict`)을 그대로 얻습니다.
- **재생되는 내용**: 정확히 같은 본문 바이트, 상태 코드, 헤더가 원래 순서대로 재생됩니다(여러 개의 `Set-Cookie`처럼 반복되는 헤더도 포함). `Content-Length`만은 저장되지 않으며, 본문으로부터 다시 계산되어 저장된 헤더 뒤에 붙습니다. `StreamingResponse`와 `FileResponse`는 절대 캐시되지 않습니다. 그대로 통과시키고 엔드포인트마다 한 번 경고를 로그에 기록하므로, 재시도하면 엔드포인트가 다시 실행됩니다. 발생한 예외(예: `HTTPException`)도 캐시되지 않습니다.
- **상태 코드**: 기본적으로 5xx 응답은 캐시되지 않으므로, 재시도하면 다시 실행됩니다. 무엇을 캐시할지는 `cache_status_codes`로 고르십시오. 예를 들어 `cache_status_codes=range(200, 300)`, 또는 모두 캐시하려면 `range(100, 600)`을 씁니다. 캐시되지 않은 응답 뒤나 엔드포인트가 예외를 발생시킨 뒤의 재시도는 엔드포인트를 다시 실행하므로, 첫 번째 시도가 실패하기 전에 한 일, 예를 들어 확인이 유실된 결제를 반복합니다. 그런 변경을 하는 서비스가 멱등성 키를 지원하면 `Idempotency-Key`를 그 서비스에 넘기거나, 변경을 기록하는 곳에서 중복을 제거하십시오. `key_scope`를 쓸 때는 그 서비스가 스코프와 같은 신원으로 키를 구분하는 경우에만 키를 그대로 넘기십시오(‘`key_scope` 켜기, 바꾸기, 끄기’ 참고).
- **요청 시그니처**: 메서드, 경로, 쿼리 매개변수(이름순 정렬), 원시 본문, `signature_headers`에 나열된 헤더(기본값: `('authorization', 'cookie')`)입니다. 그 밖의 헤더(`User-Agent`, 추적 ID 등)는 재시도 사이에 바뀔 수 있습니다. `validate_signature=False`이면 시그니처를 계산하지 않으며, 새 응답에는 `X-Idempotency-Signature`가 붙지 않습니다.
- **사용자 간 격리**: `key_scope`가 없으면 캐시 키는 메서드, 경로, `Idempotency-Key`로만 이루어지며 사용자는 포함하지 않습니다. 이 경우 두 사용자가 같은 키를 보낼 때 한 사용자가 다른 사용자의 캐시된 응답(본문과 `Set-Cookie`를 포함해 그대로 재생됨)을 받지 않도록 막는 것은 시그니처 검사이며, 이는 자격 증명이 `signature_headers`에 들어 있을 때만 작동합니다. `key_scope`를 사용하면 스코프가 다른 요청은 캐시된 응답을 절대 공유하지 않으며, 다음 내용은 스코프가 같은 요청에만 적용됩니다([`key_scope`로 사용자 또는 테넌트별로 키 분리하기](#key_scope로-사용자-또는-테넌트별로-키-분리하기) 참고):
  - `Cookie`가 기본값에 포함된 것은 쿠키 기반 세션도 `Authorization`과 같은 방식으로 격리하기 위해서입니다. 키를 재사용한 다른 사용자는 첫 번째 사용자의 응답 대신 `ConflictRequestException`(`install_exception_handlers`를 사용하면 422)을 받습니다.
  - 그 대가로, `Cookie` 헤더가 바뀐 재시도(예를 들어 첫 번째 응답이 새 쿠키를 설정했거나 추적 쿠키가 바뀐 경우)도 `ConflictRequestException`(422)을 받습니다. `signature_headers=('authorization',)`처럼 목록을 줄일 수도 있지만, 그러면 `Idempotency-Key`가 사용자 간에 절대 공유되지 않도록 보장해야 합니다(예: 클라이언트가 무작위 키를 생성하고 재사용하지 않음). 또는 `key_scope`로 서로 다른 사용자가 항상 서로 다른 스코프를 갖도록 보장해야 합니다.
  - `Authorization`에도 같은 대가가 있습니다. 클라이언트가 같은 요청의 두 시도 사이에 액세스 토큰을 갱신하면(OAuth와 JWT 클라이언트는 토큰이 만료되면 그렇게 합니다) 재시도는 다른 `Authorization` 헤더로 전송되고, 같은 사용자에게서 온 재시도인데도 `ConflictRequestException`(422)을 받습니다. 이를 피하려면 토큰이 유효한 동안 같은 요청의 모든 시도를 같은 토큰으로 보내십시오. 예를 들어 곧 만료될 토큰은 시도와 시도 사이가 아니라 첫 시도 전에 갱신합니다. `signature_headers`에서 `authorization`을 빼도 피할 수 있지만, 그러면 `Cookie`의 경우와 마찬가지로 `Idempotency-Key`가 사용자 간에 절대 공유되지 않도록 보장해야 합니다. `key_scope`를 인증된 사용자로 설정하면 서로 다른 사용자가 키를 공유하는 일은 없으며, 저장된 응답을 같은 사용자의 모든 토큰과 세션에 보내도 된다면 `authorization`을 뺄 수 있습니다. 재시도는 자신의 토큰이나 세션의 권한과 관계없이, 저장된 그대로의 응답을 `Set-Cookie`까지 포함해 받습니다(‘`key_scope`와 함께 쓰는 `signature_headers`’ 참고).
  - 클라이언트가 다른 헤더(API 키, 테넌트 헤더 등)로 인증한다면, 그 헤더를 `signature_headers`에 추가하십시오. `key_scope`가 없으면 빈 목록이나 `validate_signature=False`는 격리를 전혀 제공하지 않습니다.
  - 클라이언트는 작업마다 무작위이고 예측할 수 없는 키(예: UUID v4)를 생성해야 합니다. 예측할 수 있는 키(예: 주문 번호)는 다른 클라이언트도 같은 메서드와 경로로 사용할 수 있습니다. 기본값인 `wait_timeout=0`에서는 같은 키를 가진 두 요청 중 두 번째 요청이, 첫 번째 요청이 실행되는 동안 `409`를 받습니다. 첫 번째 요청의 응답이 저장된 뒤에는 그 응답이 만료될 때(`key_ttl`)까지, 두 요청의 시그니처가 다르고 `validate_signature`가 켜져 있으면(기본값) 두 번째 요청은 `422`를 받고, 그렇지 않으면 첫 번째 요청의 응답이 두 번째 요청에 재생됩니다. 어느 경우든 두 번째 요청은 실행되지 않습니다. 따라서 다른 클라이언트가 키를 먼저 사용하면 그 키를 쓰려던 요청은 실행되지 않고, 나중에 사용한 클라이언트는 시그니처가 일치하면 그 요청의 응답을 받을 수 있습니다. 이는 키가 사용자 간에 공유될 때와 같습니다. `key_scope`를 사용하면 이런 일은 스코프가 같은 클라이언트만 할 수 있습니다. 스코프가 다른 클라이언트가 그 키를 사용하면 그 클라이언트 자신의 요청이 실행됩니다.
  - 시그니처에 의존하지 않는 격리가 필요하다면, `key_scope`를 사용자나 테넌트처럼 애플리케이션이 인증한 신원으로 설정하십시오. 그러면 `signature_headers`가 비어 있거나 `validate_signature=False`이더라도, 스코프가 다른 요청은 락이나 캐시된 응답을 절대 공유하지 않습니다.
- **0.2.x에서 업그레이드**: 0.3.0은 0.2.x가 저장한 응답과 락을 읽지 않으므로, 두 버전이 같은 요청을 동시에 처리해서는 안 됩니다. [변경 내역의 업그레이드 절차](https://github.com/pypy-riley/idemptx/blob/main/CHANGELOG.md#upgrading-from-02x)를 따르십시오.

### 락의 알려진 제한 사항

락은 리스입니다. 락을 보유한 요청이 제때 갱신하지 않으면 `lock_ttl` 동안만 유지됩니다. idemptx는 요청의 리스가 유효한 동안에만 엔드포인트를 시작하지만, 리스가 엔드포인트의 부수 효과를 정확히 한 번만 일어나게 할 수는 없습니다. 절대 두 번 일어나서는 안 되는 일(카드 결제, 주문 발송)이라면, 그 부수 효과를 저장하는 시스템에서도 이를 강제하십시오. 예를 들어 같은 데이터베이스 트랜잭션 안에서 멱등성 키(`key_scope`를 쓸 때는 키와 스코프의 신원, 예를 들어 테넌트 ID의 조합)에 고유 제약 조건을 걸거나, 그 시스템이 검사하는 fencing token을 사용할 수 있습니다.

- **락을 잃으면 두 번째 요청이 실행됩니다.** 엔드포인트가 실행되는 동안 락이 사라지면, 같은 키로 재시도할 때 엔드포인트가 동시에 다시 실행됩니다. 이런 일은 Redis가 락을 잃었을 때(영속성 없이 재시작, 락을 받지 못한 레플리카로의 페일오버, `maxmemory`에 따른 축출), 락의 남은 수명보다 오래 Redis에 연결할 수 없을 때, 다른 무언가가 락을 삭제했을 때, 또는 프로세스가 리스를 제때 갱신할 수 없을 만큼 오래 멈췄을 때(긴 일시 정지, 차단된 이벤트 루프, 멈춘 Redis 연결) 일어납니다. idemptx는 잃은 락을 로그에 기록하며(`Lost idempotency lock ...`), 락을 잃은 요청은 다른 요청이 락을 보유하고 있거나 응답을 저장한 경우 자신의 응답을 저장하지 않습니다. Redis가 락을 축출하지 않게 하려면 [Redis 호환성](#-redis-호환성)의 ‘메모리 한도와 축출’을 참고하십시오.
- **엔드포인트 시작 전의 마지막 확인은 로컬에서 이루어집니다.** 요청은 엔드포인트를 시작하기 전에 백엔드에서 락을 확인합니다. 그 뒤 워커 스레드를 기다리는 일반 `def` 엔드포인트는 스레드를 얻을 때 다시 확인되지만, 요청이 스스로 아는 정보만을 근거로 합니다. 즉 마지막 갱신이 언제 성공했는지와, 갱신 중에 락이 사라진 것을 발견한 적이 있는지입니다. 그 사이에 Redis에서 삭제된 락은 그 시점에 감지되지 않습니다.
- **`wait_timeout=0`(기본값)은 키를 두 번 획득하지 않습니다.** 엔드포인트가 시작되기 전에 리스를 잃으면, 요청은 저장된 응답을 재생하거나 `409`로 응답합니다. `wait_timeout`은 한 요청이 다른 요청을 기다리는 시간의 상한일 뿐, 백엔드 호출을 중간에 끊지 않습니다([Redis 호환성](#-redis-호환성)의 ‘재시도와 타임아웃’ 참고).
- **회신이 유실되면 결과를 알 수 없습니다.** 예외를 발생시키거나 아무것도 바꾸지 않았다고 보고한 캐시 쓰기나 해제도, 아무것도 바뀌지 않았다는 증거가 되지 않습니다. 회신이 유실된 명령이 응답을 저장했거나 락을 해제했을 수 있습니다. 요청이 끝날 때 락을 해제하거나 유지하는 것은 최선의 노력(best effort)이며, 요청은 이를 최대 5초 기다립니다.
- **`key_ttl`은 마지막으로 성공한 쓰기부터 계산됩니다.** Redis 클라이언트가 회신이 유실된 캐시 쓰기를 재시도하고, 그 재시도가 첫 번째 시도가 저장한 응답이 만료된 뒤에 Redis에 도달하면, 그때 다른 요청이 키를 보유하고 있거나 응답을 저장한 경우가 아닌 한, 응답을 다시 저장하여 `key_ttl` 전체 기간 동안 유지합니다. 클라이언트의 재시도와 백오프, 또는 멈춘 프로세스 때문에 `key_ttl`의 남은 시간보다 오래 지연된 재시도가 한 번만 있어도 이런 일이 일어나므로, 기본값 3600초를 포함해 어떤 `key_ttl`에서도 일어날 수 있습니다. idemptx는 캐시 쓰기에 걸리는 시간을 제한하지 않습니다.
- **사용자 정의 백엔드**는 `idemptx.backend.base`([소스 코드](https://github.com/pypy-riley/idemptx/blob/main/src/idemptx/backend/base.py))의 락 계약을 따라야 합니다. 즉 소유자 토큰을 원자적으로 비교해야 하고, 같은 토큰이 이미 락을 보유하고 있으면 `acquire_lock`이 락을 연장하지 않고 `True`를 반환해야 합니다. 그렇지 않으면 회신이 유실되어 `acquire_lock` 명령이 재시도된 요청이 자기 자신의 락 때문에 `409`를 받게 됩니다.

---

## 📄 라이선스

MIT License © 2025 [pypy-riley](https://github.com/pypy-riley)
