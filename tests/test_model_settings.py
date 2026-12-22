import pytest
from pydantic import ValidationError

from data_agent.config import ModelSettings


def test_local_model_config(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "DATA_AGENT_MODEL", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text("OPENAI_API_KEY=offline-secret\nDATA_AGENT_MODEL=test-model\n"
                    "OPENAI_BASE_URL=https://example.invalid/v1\n")
    config = ModelSettings(_env_file=path)
    assert config.openai_api_key.get_secret_value() == "offline-secret"
    assert "offline-secret" not in repr(config)
    assert config.data_agent_model == "test-model"
    assert config.openai_base_url == "https://example.invalid/v1"
    monkeypatch.setenv("DATA_AGENT_MODEL", "override")
    assert ModelSettings(_env_file=path).data_agent_model == "override"
    path.write_text("OPENAI_API_KEY=\n")
    with pytest.raises(ValidationError):
        ModelSettings(_env_file=path)
