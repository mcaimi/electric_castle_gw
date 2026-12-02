import stat

import pytest
from pydantic import SecretStr, ValidationError

from electric_castle_gw.config import AdminListenerSettings, ConfigError, Settings, load_settings
from electric_castle_gw.crypto import Cipher, resolve_encryption_key

TOML = """
data_dir = "{data_dir}"

[public]
host = "10.0.0.5"
port = 9000

[admin]
host = "127.0.0.1"
port = 9001
api_key = "s3cret"

[mcp]
max_tool_iterations = 3
"""


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "gateway.toml"
    path.write_text(TOML.format(data_dir=tmp_path / "data"))
    return path


def test_load_from_toml(config_file, tmp_path):
    s = load_settings(config_file)
    assert (s.public.host, s.public.port) == ("10.0.0.5", 9000)
    assert (s.admin.host, s.admin.port) == ("127.0.0.1", 9001)
    assert s.admin.api_key.get_secret_value() == "s3cret"
    assert s.mcp.max_tool_iterations == 3
    assert s.database_url == f"sqlite+aiosqlite:///{tmp_path / 'data' / 'gateway.db'}"


def test_env_overrides_toml(config_file, monkeypatch):
    monkeypatch.setenv("ECG_PUBLIC__PORT", "9100")
    assert load_settings(config_file).public.port == 9100


def test_config_file_from_env(config_file, monkeypatch):
    monkeypatch.setenv("ECG_CONFIG_FILE", str(config_file))
    assert load_settings().public.port == 9000


def test_explicit_missing_file_is_an_error(tmp_path):
    with pytest.raises(ConfigError):
        load_settings(tmp_path / "nope.toml")


def test_unknown_keys_rejected(tmp_path):
    path = tmp_path / "gateway.toml"
    path.write_text('[public]\nhots = "x"\n[admin]\napi_key = "k"\n')
    with pytest.raises(ValidationError):
        load_settings(path)


def test_admin_key_required_when_admin_enabled(tmp_path):
    with pytest.raises(ValidationError, match="api_key is required"):
        Settings(data_dir=tmp_path)
    Settings(data_dir=tmp_path, admin=AdminListenerSettings(enabled=False))


def test_listeners_must_differ(tmp_path):
    with pytest.raises(ValidationError, match="different addresses"):
        Settings(
            data_dir=tmp_path,
            public={"host": "127.0.0.1", "port": 8001},
            admin={"host": "127.0.0.1", "port": 8001, "api_key": "k"},
        )


def test_encryption_key_generated_once(tmp_path):
    s = Settings(data_dir=tmp_path / "d", admin=AdminListenerSettings(api_key=SecretStr("k")))
    first = resolve_encryption_key(s)
    key_file = tmp_path / "d" / "secret.key"
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert resolve_encryption_key(s) == first
    token = Cipher.from_settings(s).encrypt("hello")
    assert Cipher.from_settings(s).decrypt(token) == "hello"
