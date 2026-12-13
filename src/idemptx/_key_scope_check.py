"""
The check that `@idempotent` runs on `key_scope` when it is applied: that key_scope is a function that takes the Request
as its only parameter, but for those that a partial binds.

idemptx calls key_scope with the Request alone and, unlike FastAPI for a dependency, resolves none of its parameters. A
parameter with Depends(...), Header(), a pydantic Field() or another FastAPI marker as its default or in Annotated[...]
would keep the marker as its value, the same for every request, and so would a scope built from it. Rather than read
annotations, which can say that in more ways than a check could follow (aliases, strings, names imported only for type
checking), the check refuses every parameter but the one the Request goes to, whatever its default or annotation, unless
a partial binds it: by position the parameters before the Request, or by keyword. idemptx then never leaves it to its
default, and the value bound is checked instead.

The rule: calling key_scope(request) is followed step by step, from the actual type of each object on the way (never
its `__class__`), and each step must be one whose call the check can follow:

- a functools.partial, with what it binds, read from the partial itself; a subclass that overrides `__call__` is
  refused;
- a bound method, with the object it binds;
- the `__call__` method-wrapper of an object, to that object, if it is the call that the object's type uses;
- a staticmethod, to its function;
- an object whose class defines `__call__` in Python, bound as Python binds it (a method to the object, a classmethod
  to its class, a staticmethod not at all); a partial set as `__call__` itself is refused, since Python 3.14 and later
  bind it to the object and earlier versions do not: `staticmethod(partial(...))` says which is meant.

It must end in a Python function, whose parameters are read from its code object with what is bound on the way (never
from its annotations, which are neither read nor evaluated), or in a builtin written in C (a builtin function or method,
a method descriptor, a slot wrapper or method-wrapper, or an operator.attrgetter, itemgetter or methodcaller), whose
signature is checked when inspect can read one. A callable that such a builtin gets, which it may call with the Request
(operator.call, Context.run), is checked as a key_scope of its own. Anything else is refused: what the call of another
C type runs cannot be read. On top of that, each function that functools.wraps names (`__wrapped__`) and each Signature
set as `__signature__` on the way is checked the same way: a claim can refuse what the code takes, never accept it.

Each of these must be callable with one positional argument, with no other named parameter but those bound on the way
(*args and **kwargs are fine). No value that a partial or a method binds on the way may be a FastAPI marker, and nothing
on the way may be a class. The messages of the TypeErrors hold no repr of key_scope or of what it binds.
"""

import inspect
import operator
import types
from collections.abc import Callable, Collection, Mapping
from functools import partial
from typing import Any, NamedTuple, cast

from fastapi import params

# What FastAPI resolves for a dependency's parameters: Depends and Security (a subclass of Depends), and FieldInfo, the
# class of Path, Query, Header, Cookie, Body, Form and File (through params.Param and params.Body) and of a bare
# pydantic Field(). fastapi.params uses pydantic's FieldInfo without exporting it, hence the ignore for type checkers,
# and idemptx does not depend on pydantic directly: test_markers_idemptx_refuses_are_the_classes_fastapi_resolves checks
# that fastapi.params still has it, and that it is still pydantic's.
FASTAPI_MARKERS: tuple[type, ...] = (params.Depends, params.FieldInfo)  # type: ignore[attr-defined]

# Calls followed at most (partials, methods, __call__ and __wrapped__), against cycles.
_MAX_STEPS = 64

# Builtins written in C: what they run is C code, which calls nothing but what they get.
_C_FUNCTIONS = (
    types.BuiltinFunctionType,
    types.MethodDescriptorType,
    types.WrapperDescriptorType,
    types.ClassMethodDescriptorType,
    types.MethodWrapperType,
)
# Callable objects of C types that call nothing they hold, and the signature of their call, which inspect cannot read.
_C_GETTERS = (operator.attrgetter, operator.itemgetter, operator.methodcaller)
_ONE_ARGUMENT = inspect.Signature([inspect.Parameter('obj', inspect.Parameter.POSITIONAL_ONLY)])

# Read through the descriptors of the C types themselves: whatever a subclass or a metaclass defines under these names,
# they give what Python uses to call the object.
_PARTIAL_FIELDS = tuple(vars(partial)[name] for name in ('func', 'args', 'keywords'))
_STATIC_FUNCTION = vars(staticmethod)['__func__']
_STATIC_CALL = vars(staticmethod)['__call__']
_TYPE_MRO = type.__dict__['__mro__']
_TYPE_DICT = type.__dict__['__dict__']
_TYPE_NAME = type.__dict__['__name__']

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
    'functools.partial binds: by position those before the Request, or by keyword): idemptx calls it with the Request '
    'alone and resolves none of its other parameters, so one with Depends(...), Header(...) or another FastAPI '
    'parameter as its default or in Annotated[...] would stay the same for every request. Have a dependency put the '
    'verified identity in request.state and read it there, and give key_scope any other value through a closure, or '
    'bind it with functools.partial.'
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
_PARTIAL_SUBCLASS = (
    'key_scope cannot be checked: it goes through a subclass of functools.partial that overrides __call__, whose code '
    'is not what the partial binds. Pass a plain function, or a functools.partial itself.'
)
_PARTIAL_AS_CALL = (
    'key_scope cannot be checked: a class on the way sets a functools.partial as its __call__, which Python 3.14 and '
    'later call with the instance first, and earlier versions without it. Write staticmethod(partial(...)) to call it '
    'without the instance, or define __call__ as a method.'
)
_CANNOT_FOLLOW = (
    'key_scope cannot be checked: calling it runs a callable object written in C, or the call of another type, whose '
    'code idemptx cannot read. Pass a plain function, a functools.partial of one, a bound method, or an instance whose '
    'class defines __call__.'
)


class _Refused(Exception):
    """Raised while following key_scope, to refuse it with its message."""


def check_key_scope(key_scope: object) -> None:
    """Raises TypeError if key_scope is not None and not a function that takes the Request as its only parameter."""
    if key_scope is None:
        return
    # Before the check for callable: Depends(...) is not callable, and deserves its own message.
    if issubclass(type(key_scope), params.Depends):  # Security(...) too
        raise TypeError(_NOT_DEPENDS)
    if issubclass(type(key_scope), type):
        raise TypeError(_NOT_A_CLASS)
    if not callable(key_scope):
        raise TypeError(
            'key_scope must be a function that receives the Request and returns the scope, '
            f'got an object of type {_TYPE_NAME.__get__(type(key_scope))}.'
        )
    try:
        code = _CodeBehind(key_scope)
    except _Refused as refused:
        message = str(refused)
    else:
        if any(_is_marker(value) for value in code.bound_values):
            raise TypeError(_BINDS_A_MARKER)
        if code.calls_a_class:
            raise TypeError(_NOT_A_CLASS)
        if all(signature is not None and _takes_the_request_alone(signature) for signature in code.signatures):
            return
        message = _ONE_PARAMETER
    raise TypeError(message)


def _is_marker(value: object) -> bool:
    """Whether value is a FastAPI marker, from its actual type, or claims to be one through `__class__`."""
    if issubclass(type(value), FASTAPI_MARKERS):
        return True
    try:
        return isinstance(value, FASTAPI_MARKERS)
    except Exception:  # its __class__ raises: no FastAPI marker does
        return False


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


class _Call(NamedTuple):
    """A callable, and what it gets besides the Request: arguments before it, and keywords."""

    target: object
    args: tuple[object, ...]
    kwargs: dict[str, object]


class _CodeBehind:
    """
    What calling key_scope(request) runs, followed through partials, bound methods, the `__call__` of callable objects
    and `__wrapped__` chains, with the arguments bound on the way (the rule is in the docstring of this module).
    Raises _Refused for a step that cannot be followed.
    """

    def __init__(self, key_scope: object) -> None:
        # The signature of each function, builtin and claim on the way, with the arguments bound on the way to it; None
        # where they do not fit it, or where it cannot be called.
        self.signatures: list[inspect.Signature | None] = []
        self.bound_values: list[object] = []
        self.calls_a_class = False
        self._followed: list[_Call] = []  # kept alive while following, so that no id in _seen is reused
        self._seen: set[tuple[object, ...]] = set()
        self._pending = [_Call(key_scope, (), {})]
        while self._pending:
            self._follow(self._pending.pop())

    def _follow(self, call: _Call) -> None:
        if not self._first_time(call):
            return
        target, args, kwargs = call
        cls = type(target)
        if not callable(target):
            self.signatures.append(None)
        elif issubclass(cls, type):
            self.calls_a_class = True
        elif cls is types.MethodType:
            # What a bound method claims is its function's, checked there with the object bound.
            method = cast(types.MethodType, target)
            self.bound_values.append(method.__self__)
            self._pending.append(_Call(method.__func__, (method.__self__, *args), kwargs))
        else:
            self._follow_call(target, args, kwargs)
            self._follow_claims(target, args, kwargs)

    def _follow_call(self, target: Any, args: tuple[object, ...], kwargs: dict[str, object]) -> None:
        cls = type(target)
        if issubclass(cls, partial):
            self._follow_partial(target, args, kwargs)
        elif cls is types.FunctionType:
            self.signatures.append(_code_signature(target, args, kwargs))
        elif cls is types.MethodWrapperType and target.__name__ == '__call__':
            # obj.__call__ for a type whose call is written in C: calling it calls obj, if it is the call that the
            # type of obj uses, not one that the type overrides.
            if _call_attribute(target.__self__) is not _class_dict(target.__objclass__).get('__call__', _MISSING):
                raise _Refused(_CANNOT_FOLLOW)
            self._pending.append(_Call(target.__self__, args, kwargs))
        elif any(cls is c_type for c_type in _C_FUNCTIONS):
            self.signatures.extend(_builtin_signature(target, args, kwargs))
            # A builtin may call what it gets with the Request: operator.call(func, request), Context.run(func, request).
            for value in (getattr(target, '__self__', None), *args, *kwargs.values()):
                if callable(value):
                    self._pending.append(_Call(value, (), {}))
        elif any(cls is c_type for c_type in _C_GETTERS):
            self.signatures.append(_fit(_ONE_ARGUMENT, args, kwargs))
        elif issubclass(cls, staticmethod) and _call_attribute(target) is _STATIC_CALL:
            self._pending.append(_Call(_STATIC_FUNCTION.__get__(target), args, kwargs))
        else:
            self._follow_call_attribute(target, args, kwargs)

    def _follow_partial(self, target: object, args: tuple[object, ...], kwargs: dict[str, object]) -> None:
        if any('__call__' in _class_dict(base) for base in _mro(type(target)) if base is not partial):
            raise _Refused(_PARTIAL_SUBCLASS)
        func, bound_args, keywords = (field.__get__(target) for field in _PARTIAL_FIELDS)
        # Called with what it binds first, and what it binds by keyword unless the call passes it.
        self.bound_values.extend((*bound_args, *keywords.values()))
        self._pending.append(_Call(func, (*bound_args, *args), {**keywords, **kwargs}))

    def _follow_call_attribute(self, target: object, args: tuple[object, ...], kwargs: dict[str, object]) -> None:
        attribute = _call_attribute(target)
        if attribute is _MISSING or issubclass(type(attribute), types.WrapperDescriptorType):
            raise _Refused(_CANNOT_FOLLOW)  # a call written in C
        if issubclass(type(attribute), partial):
            raise _Refused(_PARTIAL_AS_CALL)
        bind = _special_method(type(attribute), '__get__')
        try:
            call = attribute if bind is _MISSING else cast(Any, bind).__get__(attribute)(target, type(target))
        except Exception:  # binding its __call__ raises, and so would calling it
            self.signatures.append(None)
            return
        self._pending.append(_Call(call, args, kwargs))

    def _follow_claims(self, target: object, args: tuple[object, ...], kwargs: dict[str, object]) -> None:
        """Checks the Signature that target's `__signature__` claims, and follows what functools.wraps names."""
        claim = _explicit_signature(target)
        if claim is not None:
            self.signatures.append(_fit(claim, args, kwargs))
        wrapped = _wrapped(target)
        if wrapped is not None:
            # What a wrapper calls is not visible: functools.wraps says what it stands for, called as it is.
            self._pending.append(_Call(wrapped, args, kwargs))

    def _first_time(self, call: _Call) -> bool:
        key = (id(call.target), *map(id, call.args), *((name, id(value)) for name, value in call.kwargs.items()))
        if key in self._seen:
            return False
        if len(self._followed) >= _MAX_STEPS:
            raise _Refused(_TOO_DEEP)
        self._seen.add(key)
        self._followed.append(call)
        return True


def _mro(cls: type) -> tuple[type, ...]:
    return cast(tuple[type, ...], _TYPE_MRO.__get__(cls))


def _class_dict(cls: type) -> Mapping[str, object]:
    return cast(Mapping[str, object], _TYPE_DICT.__get__(cls))


def _special_method(cls: type, name: str) -> object:
    """
    What cls defines under name, looked up as Python looks up a special method, in the classes of its MRO and not in its
    metaclass, or _MISSING.
    """
    return next((_class_dict(base)[name] for base in _mro(cls) if name in _class_dict(base)), _MISSING)


def _call_attribute(obj: object) -> object:
    """The `__call__` that the class of obj defines (`__call__ = None` is found too, and is not callable), or _MISSING."""
    return _special_method(type(obj), '__call__')


def _signature_holder(signature: inspect.Signature) -> Callable[..., None]:
    """A function that inspect reads as having signature: its annotations are values already, never evaluated."""

    def holder(*args: object, **kwargs: object) -> None:
        pass

    holder.__signature__ = signature  # type: ignore[attr-defined]
    return holder


def _fit(signature: inspect.Signature, args: tuple[object, ...], kwargs: dict[str, object]) -> inspect.Signature | None:
    """
    signature with args and kwargs bound as a partial binds them, and without the parameters bound by keyword; None if
    they do not fit it.
    """
    try:
        return _without(kwargs, inspect.signature(partial(_signature_holder(signature), *args, **kwargs)))
    except (TypeError, ValueError):
        return None


def _code_signature(
    function: types.FunctionType, args: tuple[object, ...], kwargs: dict[str, object]
) -> inspect.Signature | None:
    """
    The signature that the code of function declares, with args and kwargs bound as a partial binds them, and without
    the parameters bound by keyword; None if they do not fit it. Read from a function made of its code alone, without
    its `__signature__`, its `__wrapped__`, its defaults or its annotations, which are neither read nor evaluated.
    """
    code_only = types.FunctionType(function.__code__, {}, closure=function.__closure__)
    return _fit(inspect.signature(code_only), args, kwargs)


def _builtin_signature(
    builtin: Callable[..., Any], args: tuple[object, ...], kwargs: dict[str, object]
) -> list[inspect.Signature | None]:
    """
    The signature of a builtin written in C, with args and kwargs bound as a partial binds them, and without the
    parameters bound by keyword: [None] if they do not fit it, and [] if inspect cannot read it, the builtin then called
    as it is.
    """
    try:
        signature = inspect.signature(builtin)
    except Exception:
        return []
    return [_fit(signature, args, kwargs)]


def _explicit_signature(target: object) -> inspect.Signature | None:
    """The Signature that target's `__signature__` claims, if any: read as it is, without evaluating anything."""
    try:
        claim = getattr(target, '__signature__', None)
    except Exception:  # a property that raises: inspect could not read it either
        return None
    return cast(inspect.Signature, claim) if issubclass(type(claim), inspect.Signature) else None


def _wrapped(target: object) -> object:
    """What functools.wraps says that target stands for (its `__wrapped__`), if it is callable."""
    try:
        wrapped = getattr(target, '__wrapped__', None)
    except Exception:  # a property that raises: Python never reads it to call target
        return None
    return wrapped if callable(wrapped) else None
