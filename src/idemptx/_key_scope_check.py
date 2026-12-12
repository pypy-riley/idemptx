"""
The check that `@idempotent` runs on `key_scope` when it is applied: that key_scope is a function idemptx can call with
the Request alone, and not a FastAPI dependency.

FastAPI resolves the parameters of a dependency, idemptx never resolves those of key_scope. A parameter whose default or
Annotated[...] metadata is a FastAPI marker (Depends(...), Security(...), Header(), Query(), a pydantic Field(), ...)
would keep the marker itself as its value, the same for every request, and a scope built from it would be the same for
every user. So the check looks at the code that actually runs, not only at what a signature claims:

- the signature of key_scope as it is called, and as functools.wraps describes it (`__wrapped__`), each of which must
  take one positional argument;
- the defaults and annotations of every Python function behind it: a wrapper and the functions it wraps, the function
  of a partial and the arguments the partial binds, the `__call__` of a callable object;
- each annotation on its own, without the others or the return annotation, so that a name that cannot be resolved in
  one annotation hides nothing in another. An Annotated[...] whose metadata cannot be resolved is refused, since it
  cannot be told apart from one with a marker, and so is a subscript whose base cannot be resolved and whose items
  include a marker or a call that cannot be resolved (it may be Annotated, imported only for type checking). Any other
  annotation that cannot be resolved, such as a class imported only for type checking, is fine.

The messages of the TypeErrors hold no repr of key_scope or of its parameters' values.
"""

import ast
import inspect
import sys
import types
from collections.abc import Callable
from functools import partial
from typing import Annotated, Any, ForwardRef, Literal, get_args, get_origin

from fastapi import params

if sys.version_info >= (3, 14):
    import annotationlib

# What FastAPI resolves for a dependency's parameters: Depends and Security (a subclass of Depends), and FieldInfo, the
# class of Path, Query, Header, Cookie, Body, Form and File (through params.Param and params.Body) and of a bare
# pydantic Field(). fastapi.params uses pydantic's FieldInfo without exporting it, hence the ignore for type checkers,
# and idemptx does not depend on pydantic directly: test_markers_idemptx_refuses_are_the_classes_fastapi_resolves checks
# that fastapi.params still has it, and that it is still pydantic's.
FASTAPI_MARKERS: tuple[type, ...] = (params.Depends, params.FieldInfo)  # type: ignore[attr-defined]

# Wrappers, partials, functions and nested annotations followed at most, against cycles.
_MAX_STEPS = 64

_MARKER = 'marker'
_UNRESOLVED = 'unresolved'

_NOT_DEPENDS = (
    'key_scope takes a function that receives the Request and returns the scope, not Depends(...) or Security(...): '
    'pass the function itself, and have a dependency put the identity it verified in request.state for it to read.'
)
_NOT_A_CLASS = (
    'key_scope takes a function that receives the Request and returns the scope, not a class: pass a function, or an '
    'instance whose __call__ takes the Request.'
)
_ONE_ARGUMENT = (
    'key_scope must be a function that can be called with the Request as its only argument: idemptx passes it nothing '
    'else.'
)
_NOT_A_DEPENDENCY = (
    'key_scope is not a FastAPI dependency: idemptx calls it with the Request alone and resolves none of its '
    'parameters, so a default or an Annotated[...] with Depends(...), Security(...), Header(...), Query(...), Field(...) '
    'or another FastAPI parameter would stay as it is, the same for every request. Have a dependency put the verified '
    'identity in request.state, and read it there.'
)
_UNRESOLVED_ANNOTATED = (
    'key_scope cannot be checked: a parameter has an annotation that may be an Annotated[...] with a FastAPI parameter '
    'such as Header() or Depends(...), which idemptx would not resolve, but that cannot be resolved when the decorator '
    'is applied (it uses a name defined inside a function, say, or imported only for type checking). Use names defined '
    'at module level in that annotation, or have key_scope take the Request alone.'
)
_TOO_DEEP = (
    f'key_scope cannot be checked: it goes through more than {_MAX_STEPS} wrappers, partials, methods or callable '
    'objects. Pass a plain function.'
)
_NO_SIGNATURE = (
    'key_scope cannot be checked: its signature cannot be read, so idemptx cannot tell whether it takes the Request '
    'alone. Pass a plain function, or an object whose __call__ takes the Request.'
)


def check_key_scope(key_scope: object) -> None:
    """Raises TypeError if key_scope is not None and not a function that takes the Request alone."""
    if key_scope is None:
        return
    # Before the check for callable: Depends(...) is not callable, and deserves its own message.
    if isinstance(key_scope, params.Depends):  # Security(...) too
        raise TypeError(_NOT_DEPENDS)
    if inspect.isclass(key_scope):
        raise TypeError(_NOT_A_CLASS)
    if not callable(key_scope):
        raise TypeError(
            'key_scope must be a function that receives the Request and returns the scope, '
            f'got an object of type {type(key_scope).__name__}.'
        )
    for signature in _signatures(key_scope):
        try:
            signature.bind(object())
        except TypeError:
            raise TypeError(_ONE_ARGUMENT) from None
    functions, bound_arguments = _code_behind(key_scope)
    if any(isinstance(argument, FASTAPI_MARKERS) for argument in bound_arguments):
        raise TypeError(_NOT_A_DEPENDENCY)
    problems = {_function_problem(function) for function in functions}
    if _MARKER in problems:
        raise TypeError(_NOT_A_DEPENDENCY)
    if _UNRESOLVED in problems:
        raise TypeError(_UNRESOLVED_ANNOTATED)


def _signature(callable_: Callable[..., Any], *, follow_wrapped: bool) -> inspect.Signature:
    """inspect.signature, without evaluating annotations (which Python 3.14+ would do, raising for unknown names)."""
    if sys.version_info >= (3, 14):
        return inspect.signature(
            callable_, follow_wrapped=follow_wrapped, annotation_format=annotationlib.Format.FORWARDREF
        )
    return inspect.signature(callable_, follow_wrapped=follow_wrapped)


def _signatures(key_scope: Callable[..., Any]) -> list[inspect.Signature]:
    """
    The signatures key_scope must take one argument with: as it is called (`follow_wrapped=False`), as functools.wraps
    describes it, and, for an object whose class defines `__call__` in Python, that of its bound `__call__`, whatever
    the object's `__signature__` claims. Raises TypeError if none of them can be read for a callable written in Python:
    only a builtin without a signature is called as it is.
    """
    candidates: list[Callable[..., Any]] = [key_scope]
    call = _python_call(key_scope)
    if call is not None:
        candidates.append(call)
    signatures = []
    for candidate in candidates:
        for follow_wrapped in (False, True):
            try:
                signatures.append(_signature(candidate, follow_wrapped=follow_wrapped))
            except Exception:  # ValueError, TypeError, or whatever a broken __signature__ raises
                continue
    if not signatures and _is_python_callable(key_scope):
        raise TypeError(_ONE_ARGUMENT if _partial_binding_wrong_arguments(key_scope) else _NO_SIGNATURE)
    return signatures


def _partial_binding_wrong_arguments(callable_: object) -> bool:
    """
    Whether callable_ is a partial whose function's signature can be read: inspect then failed to read the partial's
    because the arguments it binds do not fit that function (too many, say).
    """
    if not isinstance(callable_, partial):
        return False
    try:
        _signature(callable_.func, follow_wrapped=False)
    except Exception:
        return False
    return True


def _python_call(callable_: object) -> Callable[..., Any] | None:
    """The bound `__call__` of an object whose class defines it in Python, or None."""
    if inspect.isroutine(callable_) or isinstance(callable_, partial):
        return None
    call = getattr(type(callable_), '__call__', None)
    return types.MethodType(call, callable_) if inspect.isfunction(call) else None


def _is_python_callable(callable_: object) -> bool:
    """Whether callable_ (or the function of a partial) is written in Python, as opposed to a builtin."""
    while isinstance(callable_, partial):
        callable_ = callable_.func
    return inspect.isfunction(callable_) or inspect.ismethod(callable_) or _python_call(callable_) is not None


def _code_behind(key_scope: object) -> tuple[list[types.FunctionType], list[object]]:
    """
    The Python functions whose defaults and annotations decide what calling key_scope does, and the arguments that
    partials bind: through partials, bound methods, the `__call__` of callable objects and `__wrapped__` chains.
    """
    functions: list[types.FunctionType] = []
    bound_arguments: list[object] = []
    visited: list[object] = []
    pending: list[object] = [key_scope]
    while pending:
        if len(visited) >= _MAX_STEPS:
            raise TypeError(_TOO_DEEP)
        current = pending.pop()
        if any(current is seen for seen in visited):
            continue
        visited.append(current)
        if isinstance(current, partial):
            bound_arguments.extend(current.args)
            bound_arguments.extend(current.keywords.values())
            pending.append(current.func)
            continue
        if inspect.ismethod(current):
            pending.append(current.__func__)
        elif inspect.isfunction(current):
            functions.append(current)
        elif callable(current) and not inspect.isclass(current):
            call = getattr(type(current), '__call__', None)
            if inspect.isfunction(call):
                pending.append(call)
        wrapped = getattr(current, '__wrapped__', None)  # set by functools.wraps: the function this one stands for
        if callable(wrapped):
            pending.append(wrapped)
    return functions, bound_arguments


if sys.version_info >= (3, 14):

    def _raw_annotations(function: types.FunctionType) -> dict[str, Any]:
        # Names that cannot be resolved become ForwardRefs instead of raising NameError.
        return annotationlib.get_annotations(function, format=annotationlib.Format.FORWARDREF)

else:

    def _raw_annotations(function: types.FunctionType) -> dict[str, Any]:
        # Not evaluated: strings stay strings, e.g. under `from __future__ import annotations`.
        return inspect.get_annotations(function)


def _function_problem(function: types.FunctionType) -> str | None:
    """_MARKER if a parameter of function has a FastAPI marker as its default or annotation, _UNRESOLVED if one may."""
    defaults = (*(function.__defaults__ or ()), *(function.__kwdefaults__ or {}).values())
    if any(isinstance(default, FASTAPI_MARKERS) for default in defaults):
        return _MARKER
    try:
        annotations = _raw_annotations(function)
    except Exception:
        return _UNRESOLVED
    wrapped = getattr(function, '__wrapped__', None)
    if inspect.isfunction(wrapped):
        try:
            copied = _raw_annotations(wrapped) == annotations
        except Exception:
            copied = False
        if copied:
            # functools.wraps copied them from the function it wraps, which is checked with its own module's names.
            return None
    for name, annotation in annotations.items():
        if name == 'return':
            continue
        problem = _annotation_problem(annotation, function.__globals__, 0)
        if problem is not None:
            return problem
    return None


def _annotation_problem(annotation: object, namespace: dict[str, Any], depth: int) -> str | None:
    """_MARKER if annotation has a FastAPI marker in Annotated[...] metadata, _UNRESOLVED if it may, else None."""
    if depth > _MAX_STEPS:
        return _UNRESOLVED
    if isinstance(annotation, str):
        return _string_annotation_problem(annotation, namespace, depth)
    if isinstance(annotation, ForwardRef):  # Python 3.14+: what could not be evaluated
        # The values of the parts that could be evaluated, under the names the ForwardRef's text gives them.
        extra_names = getattr(annotation, '__extra_names__', None)
        if isinstance(extra_names, dict) and extra_names:
            namespace = {**namespace, **extra_names}
        return _string_annotation_problem(annotation.__forward_arg__, namespace, depth)
    if isinstance(annotation, list | tuple):  # e.g. the parameters of Callable[[...], ...]
        return _first_problem(annotation, namespace, depth)
    origin = get_origin(annotation)
    if origin is Literal:
        return None
    if origin is Annotated:
        annotated_type, *metadata = get_args(annotation)
        if any(isinstance(item, FASTAPI_MARKERS) for item in metadata):
            return _MARKER
        if any(isinstance(item, ForwardRef) for item in metadata):
            return _UNRESOLVED
        return _annotation_problem(annotated_type, namespace, depth + 1)
    return _first_problem(get_args(annotation), namespace, depth)


def _first_problem(annotations: tuple[object, ...] | list[object], namespace: dict[str, Any], depth: int) -> str | None:
    for annotation in annotations:
        problem = _annotation_problem(annotation, namespace, depth + 1)
        if problem is not None:
            return problem
    return None


def _string_annotation_problem(text: str, namespace: dict[str, Any], depth: int) -> str | None:
    """
    For an annotation written as a string (or a ForwardRef's text): evaluated in the function's module as
    typing.get_type_hints would, and if that fails, read as an expression whose subscripts `X[...]` are checked one by
    one (see _subscript_problem). Anything else that cannot be resolved, such as a class imported only for type
    checking, is fine.
    """
    try:
        value = eval(text, namespace)
    except Exception:
        pass
    else:
        return _annotation_problem(value, namespace, depth + 1)
    try:
        tree = ast.parse(text, mode='eval')
    except (SyntaxError, ValueError):
        return None  # not an expression, so not an Annotated[...] either
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript):
            problem = _subscript_problem(node, namespace)
            if problem is not None:
                return problem
    return None


def _subscript_problem(node: ast.Subscript, namespace: dict[str, Any]) -> str | None:
    """
    For `X[...]` in an annotation that could not be evaluated as a whole. If X is Annotated, metadata that is a marker
    is _MARKER, and metadata that cannot be evaluated is _UNRESOLVED. If X cannot be evaluated, it may be Annotated
    under a name imported only for type checking: an item after the first that is a marker is _MARKER, and one that is
    a call that cannot be evaluated (`Header()`, `Depends(get_user)`) is _UNRESOLVED; one that is not a call, such as
    the `int` of `Mapping[str, int]` or a class imported only for type checking, is fine. If X is anything else, such
    as `dict`, the subscript is not Annotated: fine.
    """
    try:
        annotated = _evaluate(node.value, namespace) is Annotated
    except Exception:
        annotated = None  # unknown
    if annotated is False:
        return None
    items = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
    for item in items[1:]:
        try:
            metadata = _evaluate(item, namespace)
        except Exception:
            if annotated or isinstance(item, ast.Call):
                return _UNRESOLVED
            continue
        if isinstance(metadata, FASTAPI_MARKERS):
            return _MARKER
    return None


def _evaluate(node: ast.expr, namespace: dict[str, Any]) -> object:
    return eval(compile(ast.Expression(body=node), '<annotation>', 'eval'), namespace)
