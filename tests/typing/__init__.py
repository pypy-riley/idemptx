"""
Type checking cases: idemptx's public API as a user's type checker sees it.

`make typecheck`, which CI runs, checks these files with mypy --strict; the `# pyright:` comment at the top of each
file makes pyright check them strictly too. Each `assert_type` states a type the checker must infer, and each
`# type: ignore[<code>]` marks an error it must report on that line: both checkers fail on an ignore that is not
needed. Code that would fail or need a server at runtime sits in functions that are never called, because
tests/test_typing_cases.py imports these modules, e.g. to check that FastAPI accepts the decorated endpoints as
routes.
"""
