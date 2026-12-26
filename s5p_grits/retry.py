"""Bounded retry policy for Earth Engine interactive requests."""

from __future__ import annotations

import http.client
import random
import socket
import ssl
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 5
    base_seconds: float = 1.0
    maximum_seconds: float = 30.0


def http_status(error: BaseException) -> int | None:
    response = getattr(error, "resp", None)
    value = getattr(response, "status", None)
    if value is None:
        value = getattr(error, "code", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def is_retryable(error: BaseException) -> bool:
    status = http_status(error)
    if status in {408, 409, 425, 429} or (status is not None and 500 <= status <= 599):
        return True
    if status is not None:
        return False
    if isinstance(
        error,
        (
            TimeoutError,
            ConnectionError,
            socket.timeout,
            ssl.SSLError,
            http.client.IncompleteRead,
            urllib.error.URLError,
        ),
    ):
        return True
    message = str(error).lower()
    return any(
        token in message
        for token in (
            "connection reset",
            "connection aborted",
            "connection closed",
            "remote end closed",
            "incomplete read",
            "ssl eof",
            "timed out",
            "temporarily unavailable",
            "internal error",
            "backend error",
        )
    )


def call_with_retry(
    function: Callable[[], T], policy: RetryPolicy, sleep: Callable[[float], None] = time.sleep
) -> tuple[T, int]:
    if policy.attempts < 1:
        raise ValueError("Retry attempts must be positive")
    for attempt in range(1, policy.attempts + 1):
        try:
            return function(), attempt
        except Exception as error:
            if attempt >= policy.attempts or not is_retryable(error):
                raise
            upper = min(policy.maximum_seconds, policy.base_seconds * 2 ** (attempt - 1))
            sleep(random.uniform(0.5 * upper, upper))
    raise AssertionError("unreachable")
