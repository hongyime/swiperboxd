"""Regression tests for resilience helpers."""

from src.api.resilience import exponential_backoff_seconds


def test_backoff_without_jitter_matches_exponential_value():
    assert exponential_backoff_seconds(2, jitter=False) == 2.0


def test_backoff_with_jitter_stays_between_half_and_full_value():
    value = exponential_backoff_seconds(3, jitter=True)
    assert 2.0 <= value <= 4.0


def test_backoff_never_exceeds_cap():
    assert exponential_backoff_seconds(20, jitter=False) == 30.0
    assert exponential_backoff_seconds(20, jitter=True) <= 30.0


def test_huge_attempt_does_not_overflow():
    value = exponential_backoff_seconds(10 ** 9, jitter=True)
    assert 0 <= value <= 30.0
