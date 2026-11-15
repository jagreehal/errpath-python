"""Decorators that wrap function returns in Result."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import Any, ParamSpec, TypeVar, overload

from errpath.result import Err, Ok, Result

P = ParamSpec("P")
R = TypeVar("R")
E1 = TypeVar("E1", bound=BaseException)
E2 = TypeVar("E2", bound=BaseException)
E3 = TypeVar("E3", bound=BaseException)


def safe(func: Callable[P, R]) -> Callable[P, Result[R, Exception]]:
    """Catch any Exception and return ``Result[R, Exception]``."""

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> Result[R, Exception]:
        try:
            return Ok(func(*args, **kwargs))
        except Exception as e:
            return Err(e)

    return wrapper


# Overloads keep the exact error types for up to three (e.g. Err[ValueError | KeyError]);
# with more, the error is typed as BaseException.
@overload
def safe_with(e1: type[E1], /) -> Callable[[Callable[P, R]], Callable[P, Result[R, E1]]]: ...
@overload
def safe_with(
    e1: type[E1], e2: type[E2], /
) -> Callable[[Callable[P, R]], Callable[P, Result[R, E1 | E2]]]: ...
@overload
def safe_with(
    e1: type[E1], e2: type[E2], e3: type[E3], /
) -> Callable[[Callable[P, R]], Callable[P, Result[R, E1 | E2 | E3]]]: ...
@overload
def safe_with(
    *exc_types: type[BaseException],
) -> Callable[[Callable[P, R]], Callable[P, Result[R, BaseException]]]: ...


def safe_with(
    *exc_types: type[BaseException],
) -> Callable[[Callable[P, R]], Callable[P, Result[R, Any]]]:
    """Catch only the given exception types; others propagate."""
    if not exc_types:
        raise TypeError("safe_with requires at least one exception type")

    def decorator(func: Callable[P, R]) -> Callable[P, Result[R, BaseException]]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> Result[R, BaseException]:
            try:
                return Ok(func(*args, **kwargs))
            except exc_types as e:
                return Err(e)

        return wrapper

    return decorator


def safe_async(
    func: Callable[P, Awaitable[R]],
) -> Callable[P, Awaitable[Result[R, Exception]]]:
    """Async variant of ``@safe``. Never catches ``CancelledError``."""

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> Result[R, Exception]:
        try:
            return Ok(await func(*args, **kwargs))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return Err(e)

    return wrapper


@overload
def safe_async_with(
    e1: type[E1], /
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[Result[R, E1]]]]: ...
@overload
def safe_async_with(
    e1: type[E1], e2: type[E2], /
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[Result[R, E1 | E2]]]]: ...
@overload
def safe_async_with(
    e1: type[E1], e2: type[E2], e3: type[E3], /
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[Result[R, E1 | E2 | E3]]]]: ...
@overload
def safe_async_with(
    *exc_types: type[BaseException],
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[Result[R, BaseException]]]]: ...


def safe_async_with(
    *exc_types: type[BaseException],
) -> Callable[
    [Callable[P, Awaitable[R]]],
    Callable[P, Awaitable[Result[R, Any]]],
]:
    """Async variant of ``@safe_with``. Never catches ``CancelledError``."""
    if not exc_types:
        raise TypeError("safe_async_with requires at least one exception type")

    def decorator(
        func: Callable[P, Awaitable[R]],
    ) -> Callable[P, Awaitable[Result[R, BaseException]]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> Result[R, BaseException]:
            try:
                return Ok(await func(*args, **kwargs))
            except asyncio.CancelledError:
                raise
            except exc_types as e:
                return Err(e)

        return wrapper

    return decorator
