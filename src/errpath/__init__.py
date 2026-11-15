"""errpath: Result types for Python. See every error path."""

from errpath.result import Err, Ok, Result, err_type, ok, traceback_of
from errpath.safe import safe, safe_async, safe_async_with, safe_with

__all__ = [
    "Err",
    "Ok",
    "Result",
    "err_type",
    "ok",
    "safe",
    "safe_async",
    "safe_async_with",
    "safe_with",
    "traceback_of",
]

__version__ = "0.1.0"
