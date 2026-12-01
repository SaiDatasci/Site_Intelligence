"""Acquisition: network and file access only. No interpretation of content."""
from .ctgov_client import CTGOV_API, CtgovClient
from .files import iter_json_records
from .transport import (
    AutoTransport,
    CurlTransport,
    RetryPolicy,
    Transport,
    TransportError,
    UrllibTransport,
    make_transport,
)

__all__ = [
    "CTGOV_API", "CtgovClient", "iter_json_records", "AutoTransport", "CurlTransport", "RetryPolicy",
    "Transport", "TransportError", "UrllibTransport", "make_transport",
]
