from __future__ import annotations

import hashlib


def should_sample(task_id: str, rate: float, *, salt: str = "shadow") -> bool:
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    digest = hashlib.sha256(f"{salt}:{task_id}".encode()).hexdigest()
    bucket = int(digest[:8], 16) / 0xFFFFFFFF
    return bucket < rate
