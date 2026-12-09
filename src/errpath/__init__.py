"""errpath: see every error path in your Python code. Optional Result types."""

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

__version__ = "0.3.0"
