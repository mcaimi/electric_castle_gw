from tests.conftest import ADMIN, text_turn


async def test_requires_api_key(client, setup):
    r = await client.post("/v1/responses", json={"model": "llama-3", "input": "hi"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_api_key"
    r = await client.post(
        "/v1/responses",
        headers={"authorization": "Bearer ecg_nope"},
        json={"model": "llama-3", "input": "hi"},
    )
    assert r.status_code == 401


async def test_admin_requires_admin_key(admin, client, setup):
    assert (await admin.get("/admin/keys")).status_code == 401
    assert (await admin.get("/admin/keys", headers=setup["auth"])).status_code == 401


async def test_models_list_is_filtered_by_key(client, setup):
    r = await client.get("/v1/models", headers=setup["auth"])
    assert [m["id"] for m in r.json()["data"]] == ["llama-3"]


async def test_forbidden_model_is_404(client, setup, upstream):
    r = await client.post(
        "/v1/responses", headers=setup["auth"], json={"model": "qwen-2", "input": "hi"}
    )
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "model_not_found"
    assert upstream.requests == []


async def test_x_api_key_header_and_upstream_auth(client, setup, upstream):
    upstream.turns.append(text_turn("hello"))
    r = await client.post(
        "/v1/responses",
        headers={"x-api-key": setup["key"]},
        json={"model": "llama-3", "input": "hi"},
    )
    assert r.status_code == 200, r.text
    assert upstream.requests[0]["model"] == "llama-3"


async def test_revoked_key(admin, client, setup):
    assert (await admin.delete(f"/admin/keys/{setup['key_id']}", headers=ADMIN)).status_code == 204
    r = await client.post(
        "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "hi"}
    )
    assert r.status_code == 401


async def test_expired_key(admin, client, setup):
    r = await admin.post(
        "/admin/keys",
        headers=ADMIN,
        json={"name": "old", "allow_all_models": True, "expires_at": "2020-01-01T00:00:00Z"},
    )
    r = await client.post(
        "/v1/responses",
        headers={"authorization": f"Bearer {r.json()['key']}"},
        json={"model": "llama-3", "input": "hi"},
    )
    assert r.status_code == 401
    assert "expired" in r.json()["error"]["message"]


async def test_grant_change_takes_effect_immediately(admin, client, setup, upstream):
    r = await admin.patch(
        f"/admin/keys/{setup['key_id']}", headers=ADMIN, json={"models": ["qwen-2"]}
    )
    assert r.json()["models"] == ["qwen-2"]
    upstream.turns.append(text_turn("ok"))
    r = await client.post(
        "/v1/responses", headers=setup["auth"], json={"model": "qwen-2", "input": "hi"}
    )
    assert r.status_code == 200
    r = await client.post(
        "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "hi"}
    )
    assert r.status_code == 404


async def test_alias_maps_to_upstream_name(admin, client, setup, upstream):
    r = await admin.post(
        "/admin/models",
        headers=ADMIN,
        json={"public_name": "fast", "backend_id": 1, "upstream_name": "qwen-2"},
    )
    assert r.status_code == 201
    await admin.patch(f"/admin/keys/{setup['key_id']}", headers=ADMIN, json={"models": ["fast"]})
    upstream.turns.append(text_turn("ok"))
    r = await client.post(
        "/v1/responses", headers=setup["auth"], json={"model": "fast", "input": "hi"}
    )
    assert r.json()["model"] == "fast"
    assert upstream.requests[0]["model"] == "qwen-2"


async def test_backend_secrets_not_exposed(admin, client, setup):
    r = await admin.get("/admin/backends", headers=ADMIN)
    assert r.json()[0]["has_api_key"] is True
    assert "sk-up" not in r.text


async def test_listeners_are_separated(client, admin, setup):
    # admin API is not reachable on the public listener, even with the admin key
    assert (await client.get("/admin/keys", headers=ADMIN)).status_code == 404
    assert (await client.post("/admin/keys", headers=ADMIN, json={"name": "x"})).status_code == 404
    # inference APIs are not reachable on the admin listener
    assert (await admin.get("/v1/models", headers=setup["auth"])).status_code == 404
    assert (
        await admin.post(
            "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "x"}
        )
    ).status_code == 404
    assert (await admin.post("/mcp", headers=setup["auth"], json={})).status_code == 404
    for c in (client, admin):
        assert (await c.get("/healthz")).json() == {"status": "ok"}


async def test_admin_change_invalidates_public_auth_cache(client, admin, setup, upstream):
    upstream.turns.append(text_turn("ok"))
    assert (
        await client.post(
            "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "x"}
        )
    ).status_code == 200
    await admin.delete(f"/admin/keys/{setup['key_id']}", headers=ADMIN)
    # shared runtime: the revocation is effective at once, despite the 30 s auth cache
    assert (
        await client.post(
            "/v1/responses", headers=setup["auth"], json={"model": "llama-3", "input": "x"}
        )
    ).status_code == 401


async def test_regrant_keeps_existing_grants(admin, client, setup):
    """Re-sending a grant the key already has must not violate the unique constraint."""
    r = await admin.patch(
        f"/admin/keys/{setup['key_id']}", headers=ADMIN, json={"models": ["llama-3", "qwen-2"]}
    )
    assert r.status_code == 200
    assert r.json()["models"] == ["llama-3", "qwen-2"]
    r = await admin.patch(
        f"/admin/keys/{setup['key_id']}", headers=ADMIN, json={"models": ["qwen-2"]}
    )
    assert r.status_code == 200
    assert r.json()["models"] == ["qwen-2"]
