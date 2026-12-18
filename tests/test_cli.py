import json

import httpx
import pytest
import respx
from typer.testing import CliRunner

from electric_castle_gw.cli import app

runner = CliRunner()


@pytest.fixture
def cfg(tmp_path):
    path = tmp_path / "gateway.toml"
    path.write_text(
        f'data_dir = "{tmp_path / "data"}"\n'
        '[logging]\nformat = "console"\n'
        '[admin]\napi_key = "adm"\n'
    )
    return path


def run(cfg, *args, ok=True):
    result = runner.invoke(app, ["--config", str(cfg), *args])
    if ok:
        assert result.exit_code == 0, result.output
    return result


def test_version():
    assert runner.invoke(app, ["version"]).exit_code == 0


def test_invalid_config_exits_2(tmp_path):
    bad = tmp_path / "gateway.toml"
    bad.write_text('[admin]\napi_key = ""\n')
    r = runner.invoke(app, ["--config", str(bad), "backend", "list"])
    assert r.exit_code == 2
    assert "invalid configuration" in r.output
    r = runner.invoke(app, ["--config", str(tmp_path / "missing.toml"), "db", "current"])
    assert r.exit_code == 2


def test_db_upgrade_and_current(cfg):
    from electric_castle_gw.db.migrate import head_revision

    head = head_revision()
    assert "current: <none>" in run(cfg, "db", "current").output
    assert f"database at revision {head}" in run(cfg, "db", "upgrade").output
    assert f"current: {head}  head: {head}" in run(cfg, "db", "current").output


@respx.mock
def test_backend_model_key_lifecycle(cfg):
    respx.get("http://up/v1/models").mock(
        return_value=httpx.Response(200, json={"data": [{"id": "llama-3"}, {"id": "qwen-2"}]})
    )
    assert (
        "backend local added"
        in run(
            cfg,
            "backend",
            "add",
            "local",
            "--url",
            "http://up/v1",
            "--api-key",
            "sk",
            "-H",
            "X-Team=ai",
        ).output
    )
    out = run(cfg, "backend", "discover", "local").output
    assert "llama-3" in out
    assert "published" in out
    listed = json.loads(run(cfg, "backend", "list", "--json").output)
    assert listed[0]["has_api_key"]
    assert listed[0]["header_names"] == ["X-Team"]
    assert "sk" not in json.dumps(listed)

    run(cfg, "model", "add", "fast", "--backend", "local", "--upstream", "qwen-2")
    names = [m["public_name"] for m in json.loads(run(cfg, "model", "list", "--json").output)]
    assert names == ["llama-3", "qwen-2", "fast"]
    assert "disabled" in run(cfg, "model", "disable", "qwen-2").output

    created = run(
        cfg, "apikey", "create", "--name", "alice", "-m", "fast", "-m", "llama-3", "--quota", "1000"
    )
    token = next(
        line.split()[-1] for line in created.output.splitlines() if line.startswith("token:")
    )
    assert token.startswith("ecg_")
    assert "Store the token now" in created.output
    shown = json.loads(run(cfg, "apikey", "show", token[:12], "--json").output)
    assert shown["models"] == ["fast", "llama-3"]
    assert shown["token_quota"] == 1000

    run(cfg, "apikey", "update", token[:12], "-m", "fast", "--no-quota", "--rpm", "5")
    shown = json.loads(run(cfg, "apikey", "show", str(shown["id"]), "--json").output)
    assert shown["models"] == ["fast"]
    assert shown["token_quota"] is None
    assert shown["rpm_limit"] == 5

    assert "revoked" in run(cfg, "apikey", "revoke", token).output
    assert json.loads(run(cfg, "apikey", "list", "--json").output)[0]["enabled"] is False

    assert run(cfg, "usage").output.strip() == "no usage"
    assert json.loads(run(cfg, "usage", "--json").output) == {"group_by": "key", "data": []}


def test_unknown_references_fail_cleanly(cfg):
    r = run(cfg, "model", "add", "x", "--backend", "nope", ok=False)
    assert r.exit_code == 1
    assert "error: Backend 'nope' not found" in r.output
    r = run(cfg, "apikey", "create", "--name", "a", "-m", "missing", ok=False)
    assert r.exit_code == 1
    assert "Unknown models" in r.output
    r = run(cfg, "apikey", "update", "1", ok=False)
    assert r.exit_code == 2


def test_mcp_commands(cfg, monkeypatch):
    from mcp.server.mcpserver import MCPServer

    from electric_castle_gw.mcp_support import client_manager

    srv = MCPServer("calc")

    @srv.tool()
    def add(a: int, b: int) -> str:
        """Add two integers."""
        return str(a + b)

    original = client_manager.McpClientManager.__init__

    def init(self, *a, **kw):
        original(self, *a, **kw)
        self.inprocess["inproc://calc"] = srv

    monkeypatch.setattr(client_manager.McpClientManager, "__init__", init)
    assert (
        "MCP server calc added" in run(cfg, "mcp", "add", "calc", "--url", "inproc://calc").output
    )
    assert "add" in run(cfg, "mcp", "tools", "calc").output
    r = run(cfg, "mcp", "add", "bad_label", "--url", "x", ok=False)
    assert r.exit_code == 2
    run(cfg, "apikey", "create", "--name", "m", "--mcp", "calc:add")
    keys = json.loads(run(cfg, "apikey", "list", "--json").output)
    assert keys[0]["mcp_servers"] == [{"label": "calc", "allowed_tools": ["add"]}]
    assert "removed" in run(cfg, "mcp", "remove", "calc").output


def test_openapi_command(cfg, tmp_path):
    public = json.loads(run(cfg, "openapi").output)
    assert "/v1/responses" in public["paths"]
    assert "/admin/keys" not in public["paths"]
    out = tmp_path / "admin.json"
    run(cfg, "openapi", "--api", "admin", "-o", str(out))
    admin = json.loads(out.read_text())
    assert "/admin/keys" in admin["paths"]
    assert "/v1/responses" not in admin["paths"]


def test_serve_rejects_conflicting_overrides(cfg):
    r = run(cfg, "serve", "--public-host", "127.0.0.1", "--public-port", "8001", ok=False)
    assert r.exit_code == 2
    assert "different addresses" in r.output
