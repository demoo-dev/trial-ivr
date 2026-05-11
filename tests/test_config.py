"""Unit tests for bot.config module."""

import os
import pytest
from unittest.mock import patch

from bot.config import load_config, Config, _require_env


class TestRequireEnv:
    """Tests for the _require_env helper."""

    def test_returns_value_when_set(self):
        with patch.dict(os.environ, {"TEST_VAR": "hello"}):
            assert _require_env("TEST_VAR") == "hello"

    def test_raises_when_missing(self):
        with patch.dict(os.environ, {}, clear=True):
            with pytest.raises(EnvironmentError, match="TEST_VAR"):
                _require_env("TEST_VAR")

    def test_raises_when_empty_string(self):
        with patch.dict(os.environ, {"TEST_VAR": ""}):
            with pytest.raises(EnvironmentError, match="TEST_VAR"):
                _require_env("TEST_VAR")


# Minimal valid environment for load_config
_VALID_ENV = {
    "BOT_TOKEN": "123:ABC",
    "SUPER_ADMIN_ID": "999",
    "DATABASE_URL": "sqlite+aiosqlite:///test.db",
    "ENCRYPTION_KEY": "dGVzdGtleQ==",
    "FILE_ENCRYPTION_KEY": "ZmlsZWtleQ==",
}


class TestLoadConfig:
    """Tests for load_config()."""

    def test_loads_valid_config(self):
        with patch.dict(os.environ, _VALID_ENV, clear=True):
            cfg = load_config()
            assert isinstance(cfg, Config)
            assert cfg.bot_token == "123:ABC"
            assert cfg.super_admin_id == 999
            assert cfg.encryption_key == "dGVzdGtleQ=="
            assert cfg.file_encryption_key == "ZmlsZWtleQ=="

    def test_defaults_applied(self):
        with patch.dict(os.environ, _VALID_ENV, clear=True):
            cfg = load_config()
            assert cfg.db_pool_size == 20
            assert cfg.db_max_overflow == 10
            assert cfg.ami_host == "localhost"
            assert cfg.ami_port == 5038
            assert cfg.ari_host == "localhost"
            assert cfg.ari_port == 8088
            assert cfg.ari_app == "trial_ccaas"
            assert cfg.recording_store_path == "/var/spool/asterisk/recording"
            assert cfg.disk_threshold == 0.9
            assert cfg.ami_ari_rate_limit == 50

    def test_custom_values_override_defaults(self):
        custom = {
            **_VALID_ENV,
            "DB_POOL_SIZE": "30",
            "DB_MAX_OVERFLOW": "15",
            "AMI_HOST": "10.0.0.1",
            "AMI_PORT": "5039",
            "ARI_HOST": "10.0.0.2",
            "ARI_PORT": "8089",
            "ARI_APP": "my_app",
            "RECORDING_STORE_PATH": "/tmp/recordings",
            "DISK_THRESHOLD": "0.8",
            "AMI_ARI_RATE_LIMIT": "100",
        }
        with patch.dict(os.environ, custom, clear=True):
            cfg = load_config()
            assert cfg.db_pool_size == 30
            assert cfg.db_max_overflow == 15
            assert cfg.ami_host == "10.0.0.1"
            assert cfg.ami_port == 5039
            assert cfg.ari_host == "10.0.0.2"
            assert cfg.ari_port == 8089
            assert cfg.ari_app == "my_app"
            assert cfg.recording_store_path == "/tmp/recordings"
            assert cfg.disk_threshold == 0.8
            assert cfg.ami_ari_rate_limit == 100

    def test_refuses_to_start_without_encryption_key(self):
        env = {k: v for k, v in _VALID_ENV.items() if k != "ENCRYPTION_KEY"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(SystemExit):
                load_config()

    def test_refuses_to_start_without_file_encryption_key(self):
        env = {k: v for k, v in _VALID_ENV.items() if k != "FILE_ENCRYPTION_KEY"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(SystemExit):
                load_config()

    def test_refuses_to_start_without_bot_token(self):
        env = {k: v for k, v in _VALID_ENV.items() if k != "BOT_TOKEN"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(SystemExit):
                load_config()

    def test_refuses_to_start_without_super_admin_id(self):
        env = {k: v for k, v in _VALID_ENV.items() if k != "SUPER_ADMIN_ID"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(SystemExit):
                load_config()

    def test_config_is_immutable(self):
        with patch.dict(os.environ, _VALID_ENV, clear=True):
            cfg = load_config()
            with pytest.raises(AttributeError):
                cfg.bot_token = "changed"

    def test_invalid_super_admin_id_type(self):
        env = {**_VALID_ENV, "SUPER_ADMIN_ID": "not_a_number"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(SystemExit):
                load_config()
