import httpx
from openapi_spec_validator import validate
from pydantic import SecretStr

from electric_castle_gw.apps import create_admin_app, create_public_app
from electric_castle_gw.config import AdminListenerSettings, PublicListenerSettings
from electric_castle_gw.runtime import Runtime


async def test_public_spec(client):
    r = await client.get("/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    validate(spec)
    assert spec["openapi"].startswith("3.1")
    assert all(not p.startswith("/admin") for p in spec["paths"])
    assert {"/v1/responses", "/v1/models", "/mcp", "/healthz"} <= set(spec["paths"])

    schemes = spec["components"]["securitySchemes"]
    assert set(schemes) == {"ApiKey", "ApiKeyHeader"}
    assert schemes["ApiKeyHeader"]["in"] == "header"
    assert schemes["ApiKeyHeader"]["name"] == "x-api-key"

    post = spec["paths"]["/v1/responses"]["post"]
    assert {"ApiKey": []} in post["security"]
    ok = post["responses"]["200"]["content"]
    assert ok["application/json"]["schema"]["$ref"].endswith("/ResponseObject")
    assert "text/event-stream" in ok
    assert {"400", "401", "404", "429", "502"} <= set(post["responses"])
    assert "mcp_tool" in post["requestBody"]["content"]["application/json"]["examples"]
    assert '"422"' not in r.text
    assert "HTTPValidationError" not in r.text
    assert all(not t["name"].startswith("Admin") for t in spec["tags"])


async def test_admin_spec(admin):
    r = await admin.get("/openapi.json")
    spec = r.json()
    validate(spec)
    assert all(p.startswith("/admin") or p == "/healthz" for p in spec["paths"])
    assert set(spec["components"]["securitySchemes"]) == {"AdminKey"}
    created = spec["paths"]["/admin/keys"]["post"]["responses"]["201"]
    assert created["content"]["application/json"]["schema"]["$ref"].endswith("/KeyCreatedOut")
    assert spec["paths"]["/admin/keys"]["post"]["security"] == [{"AdminKey": []}]
    assert '"422"' not in r.text
    assert "JsonRpcRequest" not in r.text


async def test_doc_pages_served(client, admin):
    for c in (client, admin):
        for path in ("/docs", "/redoc"):
            r = await c.get(path)
            assert r.status_code == 200
            assert "/openapi.json" in r.text


async def test_docs_can_be_disabled_per_listener(settings):
    settings = settings.model_copy(
        update={
            "public": PublicListenerSettings(openapi_enabled=False),
            "admin": AdminListenerSettings(api_key=SecretStr("x"), openapi_enabled=True),
        }
    )
    rt = Runtime(settings)
    pub, adm = create_public_app(rt), create_admin_app(rt)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=pub), base_url="http://p") as p,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=adm), base_url="http://a") as a,
    ):
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await p.get(path)).status_code == 404
        assert (await a.get("/openapi.json")).status_code == 200
        assert (await p.get("/healthz")).status_code == 200
    await rt.engine.dispose()
