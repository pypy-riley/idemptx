"""
What `@idempotent` resolves of `key_scope` when it is applied: whether key_scope is a function that takes the Request as
its only parameter, but for those that a partial binds, and whether calling it runs a coroutine function, which then
runs on the event loop, or a plain function, which then runs in a worker thread. One resolution tells both.

idemptx calls key_scope with the Request alone and, unlike FastAPI for a dependency, resolves none of its parameters. A
parameter with Depends(...), Header(), a pydantic Field() or another FastAPI marker as its default or in Annotated[...]
would keep the marker as its value, the same for every request, and so would a scope built from it. Rather than read
annotations, which can say that in more ways than a check could follow (aliases, strings, names imported only for type
checking), the resolver refuses every parameter but the one the Request goes to, whatever its default or annotation,
unless a partial binds it, leaving one position, for the Request: by keyword, or by position the parameters before the
Request and, on Python 3.14 and later, those after a functools.Placeholder that holds the Request's place. idemptx then
never leaves such a parameter to its default, and the value bound is checked instead.

The rule: calling key_scope(request) is followed step by step, from the actual type of each object on the way (never
its `__class__`), without running any code of the application (no property or other descriptor, no `__repr__`,
`__eq__` or `__hash__`, no annotation), and each step must be one whose call the resolver can follow:

- a functools.partial, with what it binds, read from the partial itself (a functools.Placeholder keeps its meaning); a
  subclass that overrides `__call__` is refused;
- a bound method, with the object it binds;
- the `__call__` method-wrapper of an object, to that object, if it is the call that the object's type uses;
- a staticmethod, to its function;
- an object whose class defines `__call__` as a function, a staticmethod, a classmethod of a function, a bound method,
  or a callable that is not a descriptor, bound as Python binds it. A partial set as `__call__` is refused, since
  Python 3.14 and later bind it to the object and earlier versions do not (`staticmethod(partial(...))` says which is
  meant), and so is any other descriptor, whose `__get__` is code of the application, such as a property.

The call must end in a Python function, whose parameters are read from its code object with what is bound on the way
(never from its annotations, which are neither read nor evaluated), or in an operator.attrgetter, itemgetter or
methodcaller, which take one object and call nothing they hold. Anything else is refused: a builtin or another
callable written in C, whose code cannot be read, may pass the Request on to code that the resolver cannot check
(operator.call, Context.run); a step that leads back to one already on the way never reaches a function; and a call is
followed for at most _MAX_STEPS steps in all, each partial, method, callable object, wrapper and function on the way
counting as one, the function it ends in included, with at most _MAX_ARGUMENTS arguments bound. Whether key_scope runs
a coroutine function is read from the code flags of the Python function it ends in, and from nothing else.

On top of that, each function that functools.wraps names (`__wrapped__`) is followed the same way, and each Signature
set as `__signature__` on the way is checked, from the names and kinds of its parameters alone, read through the
slots of inspect.Signature: a claim can refuse what the code takes, never accept it, nor end a call. A subclass of
inspect.Signature that defines its parameters, or how its attributes are looked up, may claim other parameters than its
slots hold, and is refused. So is a `__signature__` that can be called, which idemptx does not run to get a signature:
one set on the object, a builtin or a Signature whose class defines __call__ say, or, unless the object's own value
hides it, a function, staticmethod or classmethod that its class defines, whose function is read through the slots of
staticmethod and classmethod. What a descriptor of the application computes, such as a property, is not run, and is no
claim; nor is anything else set there, a str say.

Each end and each claim must be callable with one positional argument, with no other named parameter but those bound on
the way (*args and **kwargs are fine); what is bound is checked with stand-ins for its values, whose repr is never
taken. No value bound on the way may be a FastAPI marker, from its actual type, and nothing on the way may be a class.
Whatever fails, even code of the application that runs after all, the resolver raises TypeError with a fixed message,
which holds no repr of key_scope or of what it binds.
"""

import collections
import functools
import gc
import inspect
import operator
import types
from collections.abc import Callable, Collection
from functools import partial
from typing import Any, NamedTuple, cast

from fastapi import params

# What FastAPI resolves for a dependency's parameters: Depends and Security (a subclass of Depends), and FieldInfo, the
# class of Path, Query, Header, Cookie, Body, Form and File (through params.Param and params.Body) and of a bare
# pydantic Field(). fastapi.params uses pydantic's FieldInfo without exporting it, hence the ignore for type checkers,
# and idemptx does not depend on pydantic directly: test_markers_idemptx_refuses_are_the_classes_fastapi_resolves checks
# that fastapi.params still has it, and that it is still pydantic's.
FASTAPI_MARKERS: tuple[type, ...] = (params.Depends, params.FieldInfo)  # type: ignore[attr-defined]

# Steps followed at most, all calls and claims together, and arguments bound at most to one call, or parameters of one
# claimed Signature: whatever key_scope is made of, the resolver does a bounded amount of work.
_MAX_STEPS = 64
_MAX_ARGUMENTS = 256

# Callable objects of C types that take one object and call nothing they hold, and the signature of their call, which
# inspect cannot read. Their types cannot be subclassed.
_C_GETTERS = (operator.attrgetter, operator.itemgetter, operator.methodcaller)
_ONE_ARGUMENT = inspect.Signature([inspect.Parameter('obj', inspect.Parameter.POSITIONAL_ONLY)])

# Read through the descriptors of the C types themselves: whatever a subclass or a metaclass defines under these names,
# they give what Python uses to call the object.
_PARTIAL_FIELDS = tuple(vars(partial)[name] for name in ('func', 'args', 'keywords'))
_STATIC_FUNCTION = vars(staticmethod)['__func__']
_STATIC_CALL = vars(staticmethod)['__call__']
_CLASS_FUNCTION = vars(classmethod)['__func__']
_METHOD_FUNCTION = vars(types.MethodType)['__func__']
_METHOD_SELF = vars(types.MethodType)['__self__']
_FUNCTION_CODE = vars(types.FunctionType)['__code__']
_FUNCTION_CLOSURE = vars(types.FunctionType)['__closure__']
_FUNCTION_QUALNAME = vars(types.FunctionType)['__qualname__']
_TYPE_MRO = type.__dict__['__mro__']
_TYPE_DICT = type.__dict__['__dict__']
_TYPE_NAME = type.__dict__['__name__']
_TYPE_QUALNAME = type.__dict__['__qualname__']
# The slots of inspect's Signature and Parameter, which a claimed Signature is read through.
_SIGNATURE_PARAMETERS = vars(inspect.Signature)['_parameters']
_PARAMETER_FIELDS = tuple(vars(inspect.Parameter)[name] for name in ('_name', '_kind', '_default'))
# Descriptors that C code implements: reading through them runs no code of the application.
_C_DESCRIPTORS = (types.GetSetDescriptorType, types.MemberDescriptorType)

_KINDS = (
    inspect.Parameter.POSITIONAL_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
    inspect.Parameter.VAR_POSITIONAL,
    inspect.Parameter.KEYWORD_ONLY,
    inspect.Parameter.VAR_KEYWORD,
)
_NAMED = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
_MISSING = object()
# functools.Placeholder (Python 3.14+): a position that a partial leaves for the next positional argument.
_PLACEHOLDER = getattr(functools, 'Placeholder', _MISSING)
# What a subclass of inspect.Signature may define to claim other parameters than the slots of inspect.Signature hold.
_SIGNATURE_OVERRIDES = ('parameters', '_parameters', '__getattribute__')


class _Bound:
    """The stand-in for a value bound on the way, so that checking the shape of a call never takes a repr of it."""

    def __repr__(self) -> str:
        return '<bound value>'


_BOUND = _Bound()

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
    'functools.partial binds, as long as it leaves one position, for the Request: by keyword, or by position those '
    'before the Request and, on Python 3.14 and later, those after a functools.Placeholder that holds its place): '
    'idemptx calls it with the Request alone and resolves none of its other parameters, so one with Depends(...), '
    'Header(...) or another FastAPI parameter as its default or in Annotated[...] would stay the same for every '
    'request. Have a dependency put the verified identity in request.state and read it there, and give key_scope any '
    'other value through a closure, or bind it with functools.partial.'
)
_BINDS_A_MARKER = (
    'key_scope is not a FastAPI dependency: a partial or a method binds Depends(...), Header(...) or another FastAPI '
    'parameter to it, which idemptx would pass as it is, the same for every request. Have a dependency put the '
    'verified identity in request.state, and read it there.'
)
_TOO_DEEP = (
    f'key_scope cannot be checked: following its call takes more than {_MAX_STEPS} steps, each partial, method, '
    'callable object, wrapper and function on the way counting as one, the function it ends in included, or binds '
    f'more than {_MAX_ARGUMENTS} arguments. Pass a plain function.'
)
_CYCLE = (
    'key_scope cannot be checked: calling it leads back to a call already on the way, and never reaches a function. '
    'Pass a plain function.'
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
_CALLABLE_CLAIM = (
    'key_scope cannot be checked: a __signature__ on the way can be called, such as a method that its class defines, a '
    'builtin or a Signature whose class defines __call__, and idemptx does not run a callable to get a signature. Give '
    'an inspect.Signature as __signature__, or remove it.'
)
_CANNOT_FOLLOW = (
    'key_scope cannot be checked: calling it runs a builtin or another callable written in C (operator.attrgetter, '
    'itemgetter and methodcaller aside), or a __call__ that the application computes, such as a property, whose code '
    'idemptx cannot read: a builtin such as operator.call or Context.run would pass the Request on to code that '
    'idemptx cannot check. Write a plain function, or a closure, that makes the call.'
)


_NOT_CALLABLE = (
    'key_scope must be a function that receives the Request and returns the scope, got an object of type {}.'
)

# What the messages say that a function checked under each option returns: @coalesce checks its key_func, which takes
# the Request the same way, with the same rule.
_RETURNS = {'key_scope': 'the scope', 'key_func': 'what stands for the query in its key'}


class _Refused(Exception):
    """Raised while following key_scope, to refuse it with its message."""


def check_key_scope(key_scope: object, *, option: str = 'key_scope') -> bool:
    """
    Raises TypeError if key_scope is not None and not a function that takes the Request as its only parameter (see the
    rule in the docstring of this module). Otherwise returns whether calling it runs a coroutine function: False for
    None, a plain function or an operator getter.

    `option` is the name of the option that the function was given as, which the message names: 'key_scope', or
    'key_func' for @coalesce. With the default, the messages are those of idemptx 0.4.0.
    """
    if key_scope is None:
        return False
    # Before the check for callable: Depends(...) is not callable, and deserves its own message.
    if issubclass(type(key_scope), params.Depends):  # Security(...) too
        raise TypeError(_named(_NOT_DEPENDS, option))
    if issubclass(type(key_scope), type):
        raise TypeError(_named(_NOT_A_CLASS, option))
    if not callable(key_scope):
        raise TypeError(_named(_NOT_CALLABLE, option).format(_TYPE_NAME.__get__(type(key_scope))))
    is_async, refusal = _resolve(key_scope)
    if refusal is not None:
        raise TypeError(_named(refusal, option))
    return is_async


def _named(message: str, option: str) -> str:
    """A message of this module, which names key_scope and what it returns, for the function given as `option`."""
    if option == 'key_scope':
        return message
    return message.replace('returns the scope', f'returns {_RETURNS[option]}').replace('key_scope', option)


def _resolve(key_scope: object) -> tuple[bool, str | None]:
    """Whether calling key_scope runs a coroutine function, and the message it is refused with, or None."""
    try:
        code = _CodeBehind(key_scope)
    except _Refused as refused:
        return False, str(refused)
    except Exception:  # pragma: no cover - a last resort: what the check reads is read without code that could fail
        return False, _CANNOT_FOLLOW
    if any(issubclass(type(value), FASTAPI_MARKERS) for value in code.bound_values):
        return False, _BINDS_A_MARKER
    if code.calls_a_class:
        return False, _NOT_A_CLASS
    if all(signature is not None and _takes_the_request_alone(signature) for signature in code.signatures):
        return code.is_async, None
    return False, _ONE_PARAMETER


def key_scope_name(key_scope: object) -> str:
    """
    The name that idemptx logs key_scope by: the qualified name of a function, of the function of a bound method, or
    that set on the object, else that of its type. Read without running code of the application.
    """
    cls = type(key_scope)
    target = _METHOD_FUNCTION.__get__(key_scope) if cls is types.MethodType else key_scope
    target_cls = type(target)
    if target_cls is types.FunctionType:  # its type cannot be subclassed
        return cast(str, _FUNCTION_QUALNAME.__get__(target))
    name = _static_attribute(key_scope, '__qualname__')
    kind = type(name)
    if kind is str:
        return cast(str, name)
    return cast(str, _TYPE_QUALNAME.__get__(cls))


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
    """
    A callable, and what it gets besides the Request: arguments before it, and keywords, whose names are all plain
    strs.
    """

    target: object
    args: tuple[object, ...]
    kwargs: dict[str, object]


class _CodeBehind:
    """
    What calling key_scope(request) runs, followed one step at a time (the rule is in the docstring of this module),
    with the arguments bound on the way, then the functions that functools.wraps names on the way, followed the same
    way. Raises _Refused for a step that cannot be followed.
    """

    def __init__(self, key_scope: object) -> None:
        # The signature of each end and claim, with the arguments bound on the way to it; None where they do not fit it,
        # or where it cannot be called.
        self.signatures: list[inspect.Signature | None] = []
        self.bound_values: list[object] = []
        self.calls_a_class = False
        self._steps = 0
        self._followed: set[tuple[object, ...]] = set()
        self._kept: list[_Call] = []  # kept alive while following, so that no id in _followed is reused
        claims: list[_Call] = []
        self.is_async = self._follow(_Call(key_scope, (), {}), claims)
        while claims:
            self._follow(claims.pop(), claims)

    def _follow(self, call: _Call, claims: list[_Call]) -> bool:
        """
        Follows one call to its end, and returns whether it ends in a coroutine function. A step that an earlier call
        followed ends it: what comes after was checked then. A step already on this call is a cycle.
        """
        on_the_way: set[tuple[object, ...]] = set()
        while True:
            if len(call.args) + len(call.kwargs) > _MAX_ARGUMENTS:
                raise _Refused(_TOO_DEEP)
            # Identities, and the names of keywords, which are plain strs: nothing the application defines is hashed.
            key = (id(call.target), *map(id, call.args), *((name, id(value)) for name, value in call.kwargs.items()))
            if key in on_the_way:
                raise _Refused(_CYCLE)
            if key in self._followed:
                return False
            self._steps += 1
            if self._steps > _MAX_STEPS:
                raise _Refused(_TOO_DEEP)
            on_the_way.add(key)
            self._followed.add(key)
            self._kept.append(call)
            target_cls = type(call.target)
            if target_cls is not types.MethodType:  # what a bound method claims is its function's
                self._note_claims(call, claims)
            step = self._step(call)
            if not isinstance(step, _Call):
                return step
            call = step

    def _step(self, call: _Call) -> '_Call | bool':
        """The call that calling call.target makes, or, at the end, whether that is a coroutine function."""
        target, args, kwargs = call
        cls = type(target)
        if not callable(target):
            self.signatures.append(None)
            return False
        if issubclass(cls, type):
            self.calls_a_class = True
            return False
        if cls is types.MethodType:
            function, bound = _METHOD_FUNCTION.__get__(target), _METHOD_SELF.__get__(target)
            self.bound_values.append(bound)
            return _Call(function, (bound, *args), kwargs)
        if issubclass(cls, partial):
            return self._partial(target, args, kwargs)
        if cls is types.FunctionType:
            code = _FUNCTION_CODE.__get__(target)
            self.signatures.append(_code_signature(code, _FUNCTION_CLOSURE.__get__(target), args, kwargs))
            return bool(code.co_flags & inspect.CO_COROUTINE)
        if any(cls is getter for getter in _C_GETTERS):
            self.signatures.append(_fit(_ONE_ARGUMENT, args, kwargs))
            return False
        if cls is types.MethodWrapperType and cast(Any, target).__name__ == '__call__':
            # obj.__call__ for a type whose call is written in C: calling it calls obj, if it is the call that the
            # type of obj uses, not one that the type overrides.
            wrapper = cast(Any, target)
            if _call_attribute(wrapper.__self__) is not _entry(_class_dict(wrapper.__objclass__), '__call__'):
                raise _Refused(_CANNOT_FOLLOW)
            return _Call(wrapper.__self__, args, kwargs)
        if issubclass(cls, staticmethod) and _call_attribute(target) is _STATIC_CALL:
            return _Call(_STATIC_FUNCTION.__get__(target), args, kwargs)
        return self._call_attribute(target, args, kwargs)

    def _partial(self, target: object, args: tuple[object, ...], kwargs: dict[str, object]) -> _Call:
        if any(
            _entry(_class_dict(base), '__call__') is not _MISSING for base in _mro(type(target)) if base is not partial
        ):
            raise _Refused(_PARTIAL_SUBCLASS)
        function, bound_args, keywords = (field.__get__(target) for field in _PARTIAL_FIELDS)
        args_cls, keywords_cls = type(bound_args), type(keywords)
        if args_cls is not tuple or keywords_cls is not dict:
            raise _Refused(_CANNOT_FOLLOW)  # pragma: no cover - a partial holds nothing else
        if len(bound_args) + len(keywords) + len(args) + len(kwargs) > _MAX_ARGUMENTS:
            raise _Refused(_TOO_DEEP)
        bound_keywords: dict[str, object] = {}
        for name, value in dict.items(keywords):
            name_cls = type(name)
            if name_cls is not str:  # put in its keywords afterwards: such a partial cannot be called
                raise _Refused(_CANNOT_FOLLOW)
            bound_keywords[name] = value
        # Called with what it binds first, the arguments it gets filling its Placeholders, and what it binds by keyword
        # unless the call passes it.
        self.bound_values.extend((*bound_args, *bound_keywords.values()))
        return _Call(function, _fill(bound_args, args), {**bound_keywords, **kwargs})

    def _call_attribute(self, target: object, args: tuple[object, ...], kwargs: dict[str, object]) -> _Call:
        """The call that the `__call__` of target's class makes, bound as Python binds it."""
        attribute = _call_attribute(target)
        kind = type(attribute)
        if kind is types.FunctionType:
            self.bound_values.append(target)
            return _Call(attribute, (target, *args), kwargs)
        if kind is staticmethod:
            return _Call(_STATIC_FUNCTION.__get__(attribute), args, kwargs)
        if kind is classmethod:
            function = _CLASS_FUNCTION.__get__(attribute)
            function_cls = type(function)
            if function_cls is types.FunctionType:
                return _Call(function, (type(target), *args), kwargs)
        if issubclass(kind, partial):
            raise _Refused(_PARTIAL_AS_CALL)
        if attribute is not _MISSING and (kind is types.MethodType or _class_attribute(kind, '__get__') is _MISSING):
            return _Call(attribute, args, kwargs)  # a bound method, or a callable that is not a descriptor: as it is
        raise _Refused(_CANNOT_FOLLOW)  # written in C, or computed by a descriptor of the application

    def _note_claims(self, call: _Call, claims: list[_Call]) -> None:
        """Checks the Signature that call.target's `__signature__` claims, and notes what functools.wraps names."""
        target, args, kwargs = call
        claim = _signature_claim(target)
        if callable(claim):  # what it stands for is known only by calling it, a Signature that can be called included
            raise _Refused(_CALLABLE_CLAIM)
        if issubclass(type(claim), inspect.Signature):
            self.signatures.append(_fit(_claimed_shape(claim), args, kwargs))
        wrapped = _static_attribute(target, '__wrapped__')
        if wrapped is not _MISSING and callable(wrapped):
            # What a wrapper calls is not visible: functools.wraps says what it stands for, called as it is.
            claims.append(_Call(wrapped, args, kwargs))


def _fill(bound: tuple[object, ...], incoming: tuple[object, ...]) -> tuple[object, ...]:
    """The positional arguments that a partial passes on: those it gets fill its Placeholders, then follow its own."""
    rest = list(incoming)
    filled = [rest.pop(0) if value is _PLACEHOLDER and rest else value for value in bound]
    return (*filled, *rest)


def _mro(cls: type) -> tuple[type, ...]:
    return cast(tuple[type, ...], _TYPE_MRO.__get__(cls))


def _class_dict(cls: type) -> types.MappingProxyType[str, object]:
    return cast(types.MappingProxyType[str, object], _TYPE_DICT.__get__(cls))


def _entry(namespace: object, name: str) -> object:
    """
    What namespace, the `__dict__` of a class or of an object, holds under name, or _MISSING. Its items are compared one
    by one, as plain strs: a key of another type, which a namespace can hold, is never hashed or compared, since its
    `__hash__` and `__eq__` are code of the application.
    """
    namespace_cls = type(namespace)
    if namespace_cls is types.MappingProxyType:  # a class's: a proxy of its dict, a plain dict
        items = types.MappingProxyType.items(cast(types.MappingProxyType[object, object], namespace))
    else:
        items = dict.items(cast('dict[object, object]', namespace))
    for key, value in items:
        key_cls = type(key)
        if key_cls is str and key == name:
            return value
    return _MISSING


def _class_attribute(cls: type, name: str) -> object:
    """
    What cls defines under name, looked up as Python looks up a special method, in the classes of its MRO and not in its
    metaclass, or _MISSING.
    """
    for base in _mro(cls):
        value = _entry(_class_dict(base), name)
        if value is not _MISSING:
            return value
    return _MISSING


def _call_attribute(obj: object) -> object:
    """The `__call__` that the class of obj defines (`__call__ = None` is found too, and is not callable), or _MISSING."""
    return _class_attribute(type(obj), '__call__')


def _static_attribute(obj: object, name: str) -> object:
    """
    What obj.name gives, read without running code of the application: what a descriptor written in C gives, a value in
    obj's own `__dict__`, or a plain attribute of its class. _MISSING for anything else, a property say, and for
    nothing.
    """
    cls = type(obj)
    in_class = _class_attribute(cls, name)
    if in_class is not _MISSING:
        kind = type(in_class)
        if any(kind is descriptor for descriptor in _C_DESCRIPTORS):
            try:
                return cast(Any, in_class).__get__(obj, cls)
            except Exception:  # an empty slot, or a descriptor of another type
                return _MISSING
        if _class_attribute(kind, '__set__') is not _MISSING or _class_attribute(kind, '__delete__') is not _MISSING:
            return _MISSING  # a data descriptor of the application, such as a property
    own = _own_dict(obj)
    if own is not None:
        value = _entry(own, name)
        if value is not _MISSING:
            return value
    if in_class is not _MISSING and _class_attribute(type(in_class), '__get__') is _MISSING:
        return in_class
    return _MISSING


def _signature_claim(obj: object) -> object:
    """
    What obj's `__signature__` claims, read as _static_attribute reads it, obj's own value first. If there is none, and
    its class defines a staticmethod or a classmethod there, the function it holds, read through the slots of
    staticmethod and classmethod; or what the class defines, if it can be called, such as a function, which
    obj.__signature__ gives as a method. _MISSING for nothing, and for what a descriptor of the application computes,
    such as a property, which is not run.
    """
    claim = _static_attribute(obj, '__signature__')
    if claim is not _MISSING:
        return claim
    in_class = _class_attribute(type(obj), '__signature__')
    kind = type(in_class)
    if issubclass(kind, staticmethod):
        return _STATIC_FUNCTION.__get__(in_class)
    if issubclass(kind, classmethod):
        return _CLASS_FUNCTION.__get__(in_class)
    return in_class if callable(in_class) else _MISSING


def _own_dict(obj: object) -> 'dict[object, object] | None':
    """obj's own `__dict__`, read through the descriptor that C code implements for it, or None."""
    descriptor = _class_attribute(type(obj), '__dict__')
    kind = type(descriptor)
    if kind is not types.GetSetDescriptorType:
        return None
    try:
        own = cast(Any, descriptor).__get__(obj, type(obj))
    except Exception:
        return None
    return cast('dict[object, object]', own) if issubclass(type(own), dict) else None


def _claimed_shape(claim: object) -> inspect.Signature | None:
    """
    The shape of a Signature that `__signature__` claims: the names and kinds of its parameters, and whether they have a
    default, read through the slots of inspect's own classes, as a new Signature without annotations or the values of
    defaults. None if it is not made of inspect's Parameters with plain str names, or has more than _MAX_ARGUMENTS, or
    if it is of a subclass of inspect.Signature that defines its parameters, or how its attributes are looked up: what
    it claims may then not be what its slots hold.
    """
    for base in _mro(type(claim)):
        if base is inspect.Signature:
            break
        if any(_entry(_class_dict(base), name) is not _MISSING for name in _SIGNATURE_OVERRIDES):
            return None
    try:
        parameters = _proxied_dict(_SIGNATURE_PARAMETERS.__get__(claim))
        if parameters is None or len(parameters) > _MAX_ARGUMENTS:
            return None
        shape: list[inspect.Parameter] = []
        for parameter in dict.values(parameters):
            parameter_cls = type(parameter)
            if parameter_cls is not inspect.Parameter:
                return None
            name, kind, default = (field.__get__(parameter) for field in _PARAMETER_FIELDS)
            name_cls = type(name)
            if name_cls is not str or not any(kind is known for known in _KINDS):
                return None
            shape.append(
                inspect.Parameter(name, kind, default=_BOUND if default is not inspect.Parameter.empty else default)
            )
        return inspect.Signature(shape)
    except Exception:  # a claim that inspect itself would refuse
        return None


def _proxied_dict(proxy: object) -> 'dict[object, object] | None':
    """
    The dict (an OrderedDict, say) that a mappingproxy, such as the parameters of a Signature, reads from, as the
    garbage collector sees it, or None. Neither the proxy nor the mapping is read through their methods: an OrderedDict
    hashes each key again as it is iterated, through the key's own `__hash__`, which a parameter name of a subclass of
    str overrides; dict's own methods read what it holds without.
    """
    proxy_cls = type(proxy)
    if proxy_cls is not types.MappingProxyType:
        return None
    referents = gc.get_referents(proxy)  # what the proxy holds: the mapping it reads from, and nothing else
    if len(referents) != 1:
        return None  # pragma: no cover - a mappingproxy holds one mapping
    mapping = referents[0]
    kind = type(mapping)
    return cast('dict[object, object]', mapping) if kind is dict or kind is collections.OrderedDict else None


def _signature_holder(signature: inspect.Signature) -> Callable[..., None]:
    """A function that inspect reads as having signature: its annotations are values already, never evaluated."""

    def holder(*args: object, **kwargs: object) -> None:
        pass  # pragma: no cover - only its signature is read

    holder.__signature__ = signature  # type: ignore[attr-defined]
    return holder


def _fit(
    signature: inspect.Signature | None, args: tuple[object, ...], kwargs: dict[str, object]
) -> inspect.Signature | None:
    """
    signature with args and kwargs bound as a partial binds them, and without the parameters bound by keyword; None if
    they do not fit it, or if there is no signature. The values bound are replaced with stand-ins, Placeholders aside,
    so that no repr of them is taken, whatever goes wrong.
    """
    if signature is None:
        return None
    stand_ins = tuple(arg if arg is _PLACEHOLDER else _BOUND for arg in args)
    try:
        bound = partial(_signature_holder(signature), *stand_ins, **dict.fromkeys(kwargs, _BOUND))
        return _without(kwargs, inspect.signature(bound))
    except Exception:
        return None


def _code_signature(
    code: types.CodeType,
    closure: 'tuple[types.CellType, ...] | None',
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> inspect.Signature | None:
    """
    The signature that code declares, with args and kwargs bound as a partial binds them, and without the parameters
    bound by keyword; None if they do not fit it. Read from a function made of the code alone, without the
    `__signature__`, `__wrapped__`, defaults or annotations of the function it comes from, which are neither read nor
    evaluated.
    """
    try:
        signature = inspect.signature(types.FunctionType(code, {}, closure=closure))
    except Exception:  # pragma: no cover - the code and closure of a function make a function
        return None
    return _fit(signature, args, kwargs)
