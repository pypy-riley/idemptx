"""
The check that `@idempotent` runs on `key_scope` when it is applied: that key_scope is a function that takes the Request
as its only parameter, but for those that a partial binds by keyword.

idemptx calls key_scope with the Request alone and, unlike FastAPI for a dependency, resolves none of its parameters. A
parameter with Depends(...), Header(), a pydantic Field() or another FastAPI marker as its default or in Annotated[...]
would keep the marker as its value, the same for every request, and so would a scope built from it. Rather than read
annotations, which can say that in more ways than a check could follow (aliases, strings, names imported only for type
checking), the check refuses every parameter but the one the Request goes to, whatever its default or annotation, unless
a partial binds it by keyword: idemptx then never leaves it to its default, and the value bound is checked instead. It
looks at the code that runs, not only at what a signature claims, and each of these must be callable with one positional
argument, with no other named parameter but those bound by keyword (*args and **kwargs are fine):

- the signature inspect reads for key_scope, as it is and as functools.wraps describes it, with the names in its
  annotations that cannot be resolved left as forward references, when inspect can read it, and unless a callable object
  on the way has a `__call__` that is not a plain function (a classmethod, a staticmethod, a partial, another callable
  object...): inspect on Python 3.10 reads such a `__call__` without its first parameter, and the code alone decides for
  it then, on every version of Python;
- the signature that the code of each function behind key_scope declares (not its `__signature__`), with what is bound
  on the way: through partials and what they bind, bound methods, the `__call__` of callable objects in its every form,
  and each function of a `__wrapped__` chain.

No value that a partial (by position or by keyword) or a method binds on the way may be a FastAPI marker, and nothing on
the way may be a class. A builtin whose signature cannot be read is called as it is. The messages of the TypeErrors hold
no repr of key_scope or of what it binds.
"""

import inspect
import sys
import types
from collections.abc import Callable, Collection
from functools import partial
from typing import Any, NamedTuple

from fastapi import params

if sys.version_info >= (3, 14):
    import annotationlib

# What FastAPI resolves for a dependency's parameters: Depends and Security (a subclass of Depends), and FieldInfo, the
# class of Path, Query, Header, Cookie, Body, Form and File (through params.Param and params.Body) and of a bare
# pydantic Field(). fastapi.params uses pydantic's FieldInfo without exporting it, hence the ignore for type checkers,
# and idemptx does not depend on pydantic directly: test_markers_idemptx_refuses_are_the_classes_fastapi_resolves checks
# that fastapi.params still has it, and that it is still pydantic's.
FASTAPI_MARKERS: tuple[type, ...] = (params.Depends, params.FieldInfo)  # type: ignore[attr-defined]

# Calls followed at most (partials, methods, __call__ and __wrapped__), against cycles.
_MAX_STEPS = 64

# From Python 3.14, inspect.signature() evaluates annotations when it reads them, and raises NameError for a name
# imported only for type checking unless asked for FORWARDREF, which makes such a name a ForwardRef.
_SIGNATURE_OPTIONS: dict[str, Any] = {}
if sys.version_info >= (3, 14):
    _SIGNATURE_OPTIONS['annotation_format'] = annotationlib.Format.FORWARDREF

_NAMED = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
_MISSING = object()

_NOT_DEPENDS = (
    'key_scope takes a function that receives the Request and returns the scope, not Depends(...) or Security(...): '
    'pass the function itself, and have a dependency put the identity it verified in request.state for it to read.'
)
_NOT_A_CLASS = (
    'key_scope takes a function that receives the Request and returns the scope, not a class: pass a function, or an '
    'instance whose __call__ takes the Request.'
)
_ONE_PARAMETER = (
    'key_scope must take the Request as its only parameter (it may also take *args, **kwargs and parameters that a '
    'functools.partial binds by keyword): idemptx calls it with the Request alone and resolves none of its other '
    'parameters, so one with Depends(...), Header(...) or another FastAPI parameter as its default or in '
    'Annotated[...] would stay the same for every request. Have a dependency put the verified identity in '
    'request.state and read it there, and give key_scope any other value through a closure, or bind it by keyword '
    'with functools.partial.'
)
_BINDS_A_MARKER = (
    'key_scope is not a FastAPI dependency: a partial or a method binds Depends(...), Header(...) or another FastAPI '
    'parameter to it, which idemptx would pass as it is, the same for every request. Have a dependency put the '
    'verified identity in request.state, and read it there.'
)
_TOO_DEEP = (
    f'key_scope cannot be checked: it goes through more than {_MAX_STEPS} partials, methods, callable objects or '
    'wrappers. Pass a plain function.'
)


def check_key_scope(key_scope: object) -> None:
    """Raises TypeError if key_scope is not None and not a function that takes the Request as its only parameter."""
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
    code = _CodeBehind(key_scope)
    if any(isinstance(value, FASTAPI_MARKERS) for value in code.bound_values):
        raise TypeError(_BINDS_A_MARKER)
    if code.calls_a_class:
        raise TypeError(_NOT_A_CLASS)
    claims = [] if code.has_a_call_inspect_may_misread else _claimed_signatures(key_scope)
    signatures = [*(_without(code.keywords, claim) for claim in claims), *code.signatures]
    if not all(signature is not None and _takes_the_request_alone(signature) for signature in signatures):
        raise TypeError(_ONE_PARAMETER)


def _without(keywords: Collection[str], signature: inspect.Signature) -> inspect.Signature:
    """
    signature without the parameters that a partial binds by keyword, which it shows as keyword-only parameters with
    the value bound as their default: idemptx never passes them, and the values bound are checked for markers.
    """
    return signature.replace(
        parameters=[
            parameter
            for parameter in signature.parameters.values()
            if parameter.kind is not inspect.Parameter.KEYWORD_ONLY or parameter.name not in keywords
        ]
    )


def _takes_the_request_alone(signature: inspect.Signature) -> bool:
    """Whether a call with one positional argument fits signature, and it has no named parameter but that one."""
    parameters = list(signature.parameters.values())
    named = [parameter for parameter in parameters if parameter.kind in _NAMED]
    if named:
        return len(named) == 1 and named[0].kind is not inspect.Parameter.KEYWORD_ONLY
    return any(parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters)


def _claimed_signatures(key_scope: Callable[..., Any]) -> list[inspect.Signature]:
    """
    The signatures inspect reads for key_scope, as it is and as functools.wraps describes it, with the names in their
    annotations that cannot be resolved left as forward references. One that inspect cannot read, such as a
    `__signature__` that is not a Signature, is left out, and that is safe: what a signature claims is never called, and
    the signatures of the code that runs, which _CodeBehind reads from `__code__` and the arguments bound on the way,
    decide whether key_scope takes the Request alone.
    """
    signatures = []
    for follow_wrapped in (False, True):
        try:
            signatures.append(inspect.signature(key_scope, follow_wrapped=follow_wrapped, **_SIGNATURE_OPTIONS))
        except Exception:  # ValueError, TypeError, or whatever a broken __signature__ or annotation raises
            continue
    return signatures


class _Call(NamedTuple):
    """A callable, and what it gets besides the Request: arguments before it, and keywords."""

    target: object
    args: tuple[object, ...]
    kwargs: dict[str, object]


class _CodeBehind:
    """
    What calling key_scope(request) runs, followed through partials, bound methods, the `__call__` of callable objects
    and `__wrapped__` chains, with the arguments bound on the way.
    """

    def __init__(self, key_scope: object) -> None:
        # The signature of each function on the way, and of each builtin whose signature can be read, with the
        # arguments bound on the way to it; None where they do not fit, or where it cannot be called.
        self.signatures: list[inspect.Signature | None] = []
        self.bound_values: list[object] = []
        self.keywords: set[str] = set()  # the names that partials on the way bind by keyword
        self.calls_a_class = False
        # Whether a callable object on the way has a __call__ that is not a plain function: Python 3.10's
        # inspect.signature() drops its first parameter, the Request, and would refuse it there alone.
        self.has_a_call_inspect_may_misread = False
        self._followed: list[_Call] = []  # kept alive while following, so that no id in _seen is reused
        self._seen: set[tuple[object, ...]] = set()
        self._pending = [_Call(key_scope, (), {})]
        while self._pending:
            self._follow(self._pending.pop())

    def _follow(self, call: _Call) -> None:
        if not self._first_time(call):
            return
        target, args, kwargs = call
        if not callable(target):
            self.signatures.append(None)
        elif inspect.isclass(target):
            self.calls_a_class = True
        elif isinstance(target, partial) and type(target).__call__ is partial.__call__:
            # Called with what it binds first, and what it binds by keyword unless the call passes it.
            self.bound_values.extend((*target.args, *target.keywords.values()))
            self.keywords.update(target.keywords)
            self._pending.append(_Call(target.func, (*target.args, *args), {**target.keywords, **kwargs}))
        elif isinstance(target, types.MethodType):
            self.bound_values.append(target.__self__)
            self._pending.append(_Call(target.__func__, (target.__self__, *args), kwargs))
        else:
            self._follow_code(target, args, kwargs)

    def _follow_code(self, target: Callable[..., Any], args: tuple[object, ...], kwargs: dict[str, object]) -> None:
        if inspect.isfunction(target):
            self.signatures.append(_code_signature(target, args, kwargs))
        else:
            attribute = _call_attribute(target)
            if attribute is not _MISSING and not isinstance(
                attribute, types.FunctionType | types.WrapperDescriptorType
            ):
                self.has_a_call_inspect_may_misread = True
            try:
                calls = _calls_of(target, attribute)
            except Exception:  # binding its __call__ raises, and so would calling it
                self.signatures.append(None)
                calls = []
            if calls is None:
                self.signatures.extend(_builtin_signature(target, args, kwargs))
            else:
                self._pending.extend(_Call(call, args, kwargs) for call in calls)
        wrapped = _wrapped(target)
        if wrapped is not None:
            # What a wrapper calls is not visible: functools.wraps says what it stands for, called as it is.
            self._pending.append(_Call(wrapped, args, kwargs))

    def _first_time(self, call: _Call) -> bool:
        key = (id(call.target), *map(id, call.args), *((name, id(value)) for name, value in call.kwargs.items()))
        if key in self._seen:
            return False
        if len(self._followed) >= _MAX_STEPS:
            raise TypeError(_TOO_DEEP)
        self._seen.add(key)
        self._followed.append(call)
        return True


def _code_signature(
    function: types.FunctionType, args: tuple[object, ...], kwargs: dict[str, object]
) -> inspect.Signature | None:
    """
    The signature that the code of function declares, without its `__signature__`, its `__wrapped__` or its annotations
    (which Python 3.14+ would evaluate), with args and kwargs bound as a partial binds them, and without the parameters
    bound by keyword; None if they do not fit it.
    """
    code_only = types.FunctionType(function.__code__, function.__globals__, closure=function.__closure__)
    try:
        return _without(kwargs, inspect.signature(partial(code_only, *args, **kwargs)))
    except ValueError:
        return None


def _call_attribute(obj: object) -> object:
    """
    The `__call__` that the class of obj defines, looked up on the class as Python looks up special methods (`__call__
    = None` is found too, and is not callable), or _MISSING.
    """
    return next((vars(cls)['__call__'] for cls in type(obj).__mro__ if '__call__' in vars(cls)), _MISSING)


def _calls_of(obj: object, attribute: object) -> list[object] | None:
    """
    What calling obj runs: attribute, the `__call__` that its class defines, bound as Python binds it (a method to obj,
    a classmethod to its class, a staticmethod not at all), or None if its class is written in C. A partial binds like
    a method only from Python 3.14, where it became a method descriptor: it is followed both bound and not, so that the
    same key_scope is accepted or refused on every version of Python.
    """
    if attribute is _MISSING or isinstance(attribute, types.WrapperDescriptorType):
        return None
    if isinstance(attribute, partial):
        return [attribute, types.MethodType(attribute, obj)]
    bind = getattr(type(attribute), '__get__', None)
    return [attribute if bind is None else bind(attribute, obj, type(obj))]


def _builtin_signature(
    builtin: Callable[..., Any], args: tuple[object, ...], kwargs: dict[str, object]
) -> list[inspect.Signature | None]:
    """
    The signature of a callable whose code is not written in Python, with args and kwargs bound as a partial binds
    them, and without the parameters bound by keyword: [None] if they do not fit it, and [] if inspect cannot read it, a
    builtin then called as it is.
    """
    try:
        inspect.signature(builtin)
    except Exception:
        return []
    try:
        return [_without(kwargs, inspect.signature(partial(builtin, *args, **kwargs)))]
    except ValueError:
        return [None]


def _wrapped(target: object) -> Callable[..., Any] | None:
    """What functools.wraps says that target stands for (its `__wrapped__`), if it is callable."""
    try:
        wrapped = getattr(target, '__wrapped__', None)
    except Exception:  # a property that raises: Python never reads it to call target
        return None
    return wrapped if callable(wrapped) else None
