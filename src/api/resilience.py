import math
import random


def exponential_backoff_seconds(attempt: int, base: float = 0.5, cap: float = 30.0, jitter: bool = True) -> float:
    """Backoff bounded by *cap*; very large attempts clamp before exponentiation."""
    # 2**64 already exceeds any sane cap; clamping avoids OverflowError on huge ints.
    exponent = min(max(attempt, 0), 64)
    try:
        value = min(cap, math.ldexp(base, exponent))
    except (OverflowError, ValueError, TypeError):
        value = cap
    if not math.isfinite(value):
        value = cap
    if not jitter:
        return value
    return value * (0.5 + random.random() * 0.5)  # nosec B311


def should_trigger_proxy_fallback(status_code: int) -> bool:
    return status_code in {403, 429}
