import urllib.error
from pathlib import Path

import pytest

from s5p_grits.resources import preflight_disk
from s5p_grits.retry import RetryPolicy, call_with_retry, is_retryable


def test_retry_policy_retries_transient_failure_without_sleep():
    calls = []

    def operation():
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError("temporary")
        return "ok"

    result, attempts = call_with_retry(
        operation, RetryPolicy(attempts=2, base_seconds=0), sleep=lambda _: None
    )
    assert result == "ok"
    assert attempts == 2


def test_value_error_is_not_retryable():
    assert not is_retryable(ValueError("bad shape"))


def test_disk_preflight_rejects_impossible_requirement(tmp_path: Path):
    with pytest.raises(RuntimeError, match="Insufficient disk"):
        preflight_disk(tmp_path, 10**30, minimum_free_gib=0)
