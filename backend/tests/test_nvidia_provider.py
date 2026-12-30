"""NVIDIA provider: Nemotron thinking toggle, model-list filtering, env bootstrap into new and existing workspaces."""
import asyncio
import json

import httpx
import pytest

from app.llm import client as llm_client
from app.llm.client import LLMClient

NEMOTRON = "nvidia/nemotron-3.5-super-vl-120b-a12b"


def _capture(monkeypatch, response=None):
    """Route the shared HTTP client to a MockTransport; returns the list of captured request bodies."""
    sent: list[dict] = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=response)
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=response or {
            "choices": [{"message": {"content": '{"choice": "b"}', "reasoning_content": "hmm"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 4},
        })

    llm_client._http_by_loop.clear()
    transport = httpx.MockTransport(handler)

    def factory():
        loop = asyncio.get_running_loop()
        c = llm_client._http_by_loop.get(loop)
        if c is None:
            c = llm_client._http_by_loop[loop] = httpx.AsyncClient(transport=transport)
        return c

    monkeypatch.setattr(llm_client, "http_client", factory)
    return sent


def _nv(model=NEMOTRON, **extra):
    return LLMClient(kind="nvidia", base_url="https://integrate.api.nvidia.test/v1", api_key="nvapi-test",
                     model=model, extra=extra)


def test_nemotron_thinks_on_agent_turns_with_a_safe_token_floor(monkeypatch):
    sent = _capture(monkeypatch)
    res = asyncio.run(_nv().chat([{"role": "user", "content": "hi"}], max_tokens=20))
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": True}
    assert sent[0]["max_tokens"] == 2048  # reasoning would otherwise use up a tiny cap
    assert res.reasoning == "hmm"


def test_constrained_outputs_and_opt_out_disable_thinking(monkeypatch):
    sent = _capture(monkeypatch)
    picked, _ = asyncio.run(_nv().choose([{"role": "user", "content": "pick"}], ["a", "b"]))
    assert picked == ["b"]
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": False} and sent[0]["max_tokens"] == 300
    asyncio.run(_nv(reasoning_effort="none").chat([{"role": "user", "content": "hi"}]))
    assert sent[-1]["chat_template_kwargs"] == {"enable_thinking": False}


def test_stream_reasoning_effort_none_turns_thinking_off(monkeypatch):
    sent: list[dict] = []

    def handler(request):
        sent.append(json.loads(request.content))
        body = 'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    llm_client._http_by_loop.clear()
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(llm_client, "http_client", lambda: llm_client._http_by_loop.setdefault(
        asyncio.get_running_loop(), httpx.AsyncClient(transport=transport)))

    async def noop(_):
        return None

    asyncio.run(_nv().stream([{"role": "user", "content": "hi"}], on_delta=noop, reasoning_effort="low"))
    asyncio.run(_nv().stream([{"role": "user", "content": "hi"}], on_delta=noop, reasoning_effort="none"))
    assert [b["chat_template_kwargs"]["enable_thinking"] for b in sent] == [True, False]
    assert "reasoning" not in sent[0]  # OpenRouter's reasoning control is not sent to NVIDIA


def test_stream_retries_upstream_500_and_early_error_chunks(monkeypatch):
    replies = [
        httpx.Response(500, json={"message": "Failed to generate completions", "code": 500}),
        httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(
            'data: {"choices":[{"delta":{"reasoning_content":"partial"}}]}\n\n'
            'data: {"error":{"message":"Failed to generate completions"}}\n\n').encode()),
        httpx.Response(200, headers={"content-type": "text/event-stream"}, content=(
            'data: {"choices":[{"delta":{"reasoning_content":"think"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"84"}}]}\n\ndata: [DONE]\n\n').encode()),
    ]
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return replies[calls["n"] - 1]

    async def no_sleep(_):
        return None

    llm_client._http_by_loop.clear()
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(llm_client, "http_client", lambda: llm_client._http_by_loop.setdefault(
        asyncio.get_running_loop(), httpx.AsyncClient(transport=transport)))
    monkeypatch.setattr(llm_client.asyncio, "sleep", no_sleep)
    seen: list[str] = []

    async def on_delta(t):
        seen.append(t)

    res = asyncio.run(_nv().stream([{"role": "user", "content": "12*7?"}], on_delta=on_delta))
    assert calls["n"] == 3 and seen == ["84"] and res.content == "84"
    assert res.reasoning == "think"  # the failed attempt's partial reasoning is dropped


def test_other_models_keep_their_default(monkeypatch):
    sent = _capture(monkeypatch)
    asyncio.run(_nv(model="meta/llama-3.3-70b-instruct").chat([{"role": "user", "content": "hi"}], max_tokens=20))
    assert "chat_template_kwargs" not in sent[0] and sent[0]["max_tokens"] == 20


def test_model_list_drops_non_chat_models(monkeypatch):
    _capture(monkeypatch, response={"object": "list", "data": [
        {"id": NEMOTRON, "object": "model", "owned_by": "nvidia"},
        {"id": "nvidia/nemotron-3.5-embed-8b", "object": "model"},
        {"id": "nvidia/llama-3.2-nv-rerankqa-1b-v2", "object": "model"},
        {"id": "nvidia/nvclip", "object": "model"},
        {"id": "nvidia/nemotron-parse", "object": "model"},
        {"id": "z-ai/glm-5.3", "object": "model"},
    ]})
    ids = [m["id"] for m in asyncio.run(_nv().list_models())]
    assert ids == [NEMOTRON, "z-ai/glm-5.3"]


def test_env_client_prefers_nvidia(monkeypatch):
    from app.core.config import settings
    from app.llm.providers import env_client

    monkeypatch.setattr(settings, "nvidia_api_key", "nvapi-test")
    monkeypatch.setattr(settings, "openrouter_api_key", "sk-or-test")
    c = env_client()
    assert (c.kind, c.model, c.base_url) == ("nvidia", NEMOTRON, "https://integrate.api.nvidia.com/v1")


def test_sync_adds_nvidia_to_existing_workspaces_once(db_ready, monkeypatch):
    from app.core.config import settings
    from app.core.db import SessionLocal
    from app.models import Agent, Organization, Provider
    from app.services.seed import seed_org, sync_env_provider
    from sqlalchemy import select

    async def run():
        async with SessionLocal() as db:
            try:
                org = Organization(name="Legacy", slug="legacy-nv", mode="business", settings={})
                db.add(org)
                await db.flush()
                old = Provider(org_id=org.id, name="OpenRouter", kind="openrouter", base_url="https://or.test/v1",
                               default_model="google/gemma-4-26b-a4b-it:free", is_default=True)
                db.add(old)
                await db.flush()
                pinned = Agent(org_id=org.id, name="Pinned", slug="pinned-nv", role="r", model="qwen/qwen3.8-27b:free")
                db.add(pinned)
                org.settings = {"default_provider_id": old.id, "orchestrator_model": "google/gemma-4-31b-it:free"}
                # every other workspace in the shared test DB already has it → only "Legacy" is touched
                for other in (await db.execute(select(Organization).where(Organization.id != org.id))).scalars():
                    other.settings = {**(other.settings or {}), "env_provider": "nvidia"}
                await db.flush()

                monkeypatch.setattr(settings, "nvidia_api_key", "nvapi-test")
                assert await sync_env_provider(db) == 1
                provs = (await db.execute(select(Provider).where(Provider.org_id == org.id))).scalars().all()
                nv = next(p for p in provs if p.kind == "nvidia")
                assert nv.is_default and not old.is_default and nv.default_model == NEMOTRON
                assert org.settings["default_provider_id"] == nv.id and org.settings["env_provider"] == "nvidia"
                assert "orchestrator_model" not in org.settings
                assert pinned.provider_id == old.id  # its model id belongs to OpenRouter

                await db.delete(nv)  # an admin removes it → not forced back on the next restart
                await db.flush()
                assert await sync_env_provider(db) == 0

                fresh = Organization(name="Fresh", slug="fresh-nv", mode="personal", settings={})
                db.add(fresh)
                await db.flush()
                await seed_org(db, fresh)
                seeded = (await db.execute(select(Provider).where(Provider.org_id == fresh.id))).scalars().one()
                assert seeded.kind == "nvidia" and fresh.settings["env_provider"] == "nvidia"
            finally:
                await db.rollback()

    asyncio.run(run())


@pytest.fixture(scope="module")
def api(db_ready):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        r = c.post("/api/auth/register", json={"email": "nv-admin@ren.dev", "password": "supersecret1",
                                               "name": "Nv Admin", "org_name": "Nv Inc", "mode": "business"})
        d = r.json()
        yield c, {"Authorization": f"Bearer {d['access_token']}", "X-Org-Id": d["orgs"][0]["id"]}


def test_create_nvidia_provider_uses_default_endpoint(api):
    c, h = api
    p = c.post("/api/providers", headers=h, json={"name": "NVIDIA", "kind": "nvidia", "api_key": "nvapi-x",
                                                  "default_model": NEMOTRON, "extra": {"reasoning_effort": "none"}}).json()
    assert p["base_url"] == "https://integrate.api.nvidia.com/v1" and p["has_key"]
    # switching vendor drops vendor-specific reasoning settings
    moved = c.patch(f"/api/providers/{p['id']}", headers=h, json={"kind": "openrouter", "api_key": "sk-or-x"}).json()
    assert moved["base_url"] == "https://openrouter.ai/api/v1" and "reasoning_effort" not in moved["extra"]
