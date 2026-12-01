from __future__ import annotations

import hashlib


def should_sample(
    task_id: str,
    rate: float,
    *,
    salt: str = "shadow",
    stratum: str | None = None,
) -> bool:
    """
    Deterministic sampler in [0, 1].

    Optional stratum (e.g. task_class) keeps sampling fair within each bucket.
    """
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    key = f"{salt}:{stratum or ''}:{task_id}"
    digest = hashlib.sha256(key.encode()).hexdigest()
    bucket = int(digest[:8], 16) / 0xFFFFFFFF
    return bucket < rate
