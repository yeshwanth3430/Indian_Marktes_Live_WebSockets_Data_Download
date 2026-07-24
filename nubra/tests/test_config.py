"""Configuration and credential loading."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from nubra_capture.config import (
    Credentials,
    build_config,
    load_dotenv,
    parse_stop_time,
)
from nubra_capture.errors import ConfigError


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("PHONE_NO", "MPIN", "TOTP_SECRET"):
        monkeypatch.delenv(name, raising=False)


def base_config(**over: object):
    kwargs = {
        "underlying": "nifty",
        "exchange": "nse",
        "strikes": 15,
        "expiries": 1,
        "fut_months": 3,
        "interval": "1s",
        "login_mode": "otp",
        "poll_seconds": 60,
        "until": "15:32",
        "out_dir": "out",
        "cred_dir": None,
        "write_csv": False,
        "script_dir": Path("/tmp/proj"),
    }
    kwargs.update(over)
    return build_config(**kwargs)  # type: ignore[arg-type]


class TestBuildConfig:
    def test_defaults_and_normalisation(self) -> None:
        script_dir = Path("/opt/nubra-proj")  # non-symlinked, so resolve() is stable
        config = base_config(script_dir=script_dir)

        assert config.underlying == "NIFTY"  # upper-cased
        assert config.exchange == "NSE"
        assert config.stop_time == dt.time(15, 32)
        assert config.out_dir == script_dir / "out"  # resolved against script dir
        assert config.requires_totp is False

    def test_absolute_out_dir_is_respected(self) -> None:
        config = base_config(out_dir="/data/nubra")

        assert config.out_dir == Path("/data/nubra")

    def test_totp_login_mode_flags_requirement(self) -> None:
        assert base_config(login_mode="totp").requires_totp is True

    @pytest.mark.parametrize(
        ("field", "value", "match"),
        [
            ("interval", "5m", "interval"),
            ("login_mode", "sso", "login-mode"),
            ("strikes", -1, "strikes"),
            ("expiries", 0, "expiries"),
            ("fut_months", -2, "fut-months"),
            ("poll_seconds", 0, "poll"),
        ],
    )
    def test_rejects_bad_values(self, field: str, value: object, match: str) -> None:
        with pytest.raises(ConfigError, match=match):
            base_config(**{field: value})

    def test_describe_excludes_secrets(self) -> None:
        described = base_config().describe()

        assert "NIFTY" in described
        assert "MPIN" not in described
        assert "TOTP" not in described


class TestParseStopTime:
    def test_parses_hh_mm(self) -> None:
        assert parse_stop_time("15:32") == dt.time(15, 32)

    @pytest.mark.parametrize("value", ["", "3pm", "25:00", "15"])
    def test_rejects_bad_time(self, value: str) -> None:
        with pytest.raises(ConfigError, match="until"):
            parse_stop_time(value)


class TestCredentials:
    def test_reads_from_environment(self, clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PHONE_NO", "9876543210")
        monkeypatch.setenv("MPIN", "1234")

        creds = Credentials.from_env(require_totp=False)

        assert creds.phone == "9876543210"
        assert creds.mpin == "1234"
        assert creds.totp_secret is None

    def test_missing_credentials_are_rejected(self, clean_env: None) -> None:
        with pytest.raises(ConfigError, match="PHONE_NO"):
            Credentials.from_env(require_totp=False)

    def test_totp_required_but_absent(
        self, clean_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PHONE_NO", "9876543210")
        monkeypatch.setenv("MPIN", "1234")

        with pytest.raises(ConfigError, match="TOTP_SECRET"):
            Credentials.from_env(require_totp=True)

    def test_redacted_hides_everything_but_the_last_two_digits(
        self, clean_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PHONE_NO", "9876543210")
        monkeypatch.setenv("MPIN", "1234")

        redacted = Credentials.from_env(require_totp=False).redacted()

        assert "9876543210" not in redacted
        assert "1234" not in redacted
        assert "*******10" in redacted  # only the last two digits survive


class TestLoadDotenv:
    def test_loads_without_overriding_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env = tmp_path / ".env"
        env.write_text('PHONE_NO=111\nexport MPIN="2222"\nTOTP_SECRET=abc\n', encoding="utf-8")
        monkeypatch.delenv("PHONE_NO", raising=False)
        monkeypatch.setenv("MPIN", "already-set")

        load_dotenv(env)

        import os

        assert os.environ["PHONE_NO"] == "111"
        assert os.environ["MPIN"] == "already-set"  # not overridden
        assert os.environ["TOTP_SECRET"] == "abc"

    def test_missing_file_is_not_an_error(self, tmp_path: Path) -> None:
        load_dotenv(tmp_path / "absent")
