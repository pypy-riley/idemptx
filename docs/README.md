# idemptx documentation

[← idemptx README](../README.md)

These pages describe the idemptx of the branch or tag you are reading them in. They are in English only.
Up to 0.5.1, their content was part of the README: for those versions, read the README at the version's tag.

| Page | What it covers |
|---|---|
| [Advanced usage](advanced-usage.md) | Every option of `@idempotent`, choosing `key_ttl`, the lock, storage failures, logging |
| [`key_scope`](key-scope.md) | Keeping the keys of different users or tenants apart |
| [Coalescing](coalescing.md) | `@coalesce`: sharing one run between concurrent identical requests |
| [Redis compatibility](redis-compatibility.md) | Supported versions, ACL permissions, client timeouts and retries, memory and eviction |
| [Limitations](limitations.md) | What is cached and replayed, isolation between users, what the lock does not guarantee |

For contributors: [Translating the README](https://github.com/pypy-riley/idemptx/blob/main/docs/readme-translations.md).
