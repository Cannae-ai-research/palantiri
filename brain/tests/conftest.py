import pytest


@pytest.fixture(autouse=True)
def _private_memory(tmp_path, monkeypatch):
    """Every test gets its own memory file: never the user's real one."""
    monkeypatch.setenv("PALANTIRI_MEMORY_FILE", str(tmp_path / "memory.json"))
    monkeypatch.setenv("PALANTIRI_SOUNDS_FILE", str(tmp_path / "sounds.json"))
    monkeypatch.setenv("PALANTIRI_AUDIO_MODELS_FILE", str(tmp_path / "audio-models.json"))
