import pytest
from pydantic import ValidationError

from agenda_bot.config import Settings
from agenda_bot.__main__ import main


@pytest.fixture(autouse=True)
def isolate_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)


def test_example_works_without_credentials(tmp_path):
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=\nTELEGRAM_USER_ID=\nGOOGLE_CALENDAR_ID=\n",
        encoding="utf-8",
    )
    settings = Settings()
    assert settings.telegram_user_id is None
    assert settings.telegram_bot_token is None
    assert settings.default_duration_minutes == 60


@pytest.mark.parametrize("values", [
    {"timezone": "Invalid/Timezone"},
    {"default_duration_minutes": 0},
    {"telegram_user_id": -1},
])
def test_invalid_settings_are_rejected(values):
    with pytest.raises(ValidationError):
        Settings(**values)


def test_environment_overrides_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("DEFAULT_DURATION_MINUTES=30\n", encoding="utf-8")
    monkeypatch.setenv("DEFAULT_DURATION_MINUTES", "90")
    assert Settings().default_duration_minutes == 90


def test_diagnostic_never_prints_secret(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "private-test-secret")
    monkeypatch.setenv("TELEGRAM_USER_ID", "123")
    assert main() == 0
    assert "private-test-secret" not in capsys.readouterr().out


def test_invalid_input_is_not_printed(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_USER_ID", "private-invalid-value")
    assert main() == 1
    output = capsys.readouterr().out
    assert "telegram_user_id" in output
    assert "private-invalid-value" not in output
