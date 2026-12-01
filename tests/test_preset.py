from pathlib import Path

from shadow_agent.preset import load_preset


def test_load_preset_sha_stable(repo_root: Path) -> None:
    preset = load_preset(repo_root / "presets" / "coding_v1_safe.yaml")
    assert preset.id == "coding-v1-safe"
    assert preset.content_sha() == preset.content_sha()
    assert "#" in preset.address


def test_load_aligned_preset(repo_root: Path) -> None:
    preset = load_preset(repo_root / "presets" / "coding_v2_aligned.yaml")
    assert preset.version == "2.0.0"
    assert preset.scripted_steps
