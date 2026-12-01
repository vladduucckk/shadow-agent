from shadow_agent.sampler import should_sample


def test_sample_rate_extremes() -> None:
    assert should_sample("any", 1.0) is True
    assert should_sample("any", 0.0) is False


def test_sample_deterministic() -> None:
    assert should_sample("task-42", 0.5) is should_sample("task-42", 0.5)
