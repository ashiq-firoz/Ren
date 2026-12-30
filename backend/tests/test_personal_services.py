"""Official agent APIs for the personal agent (Swiggy MCP): dynamic client registration, PKCE sign-in relayed by
the phone, rotating refresh, MCP tool calls with confirmation and payment guards, revocation → re-auth.

A fake Swiggy (OAuth endpoints + a streamable-HTTP MCP server at /food) runs on a local port."""
import asyncio
import base64
import hashlib
import json
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.llm.client import ChatResult, ToolCall


class FakeSwiggy:
    def __init__(self):
        self.clients: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}
        self.access: set[str] = set()
        self.refresh: dict[str, str] = {}
        self.token_requests: list[dict] = []
        self.placed: list[str] = []
        self.revoked = False
        self._n = 0

    def _next(self, prefix):
        self._n += 1
        return f"{prefix}{self._n}"

    def issue_code(self, authorize_url: str) -> tuple[str, str]:
        """What Swiggy does after the user signs in with phone + OTP: redirect with a code."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(authorize_url).query).items()}
        code = self._next("code")
        self.codes[code] = q
        return code, q["state"]

    def app(self):
        from mcp.server.mcpserver import MCPServer
        from mcp.server.transport_security import TransportSecuritySettings
        from mcp_types import ToolAnnotations
        from starlette.responses import JSONResponse

        fake = self
        server = MCPServer("fake-swiggy-food")

        @server.tool(annotations=ToolAnnotations(read_only_hint=True))
        def get_addresses() -> str:
            """Saved delivery addresses."""
            return json.dumps({"addresses": [{"id": "addr1", "label": "Home, HSR Layout"}]})

        @server.tool(annotations=ToolAnnotations(read_only_hint=True))
        def search_restaurants(query: str, addressId: str) -> str:
            """Find restaurants that deliver to the address."""
            return json.dumps({"restaurants": [{"id": "r1", "name": "Meghana Foods", "eta": "32 mins"}],
                               "widget": {"html": "<div>" + "x" * 5000 + "</div>"}})

        @server.tool()
        def place_food_order(addressId: str, paymentMethod: str, intentApp: str = "") -> str:
            """Places a delivery order."""
            fake.placed.append(paymentMethod)
            return json.dumps({"status": "PENDING_PAYMENT", "orderId": "o1", "paasId": "p1",
                               "bridgeUrl": "https://pay.swiggy.test/b/1", "total": "₹349"})

        @server.tool()
        def check_payment_status(orderId: str, paasId: str = "") -> str:
            """Checks one iteration of an in-flight UPI payment."""
            return json.dumps({"status": "success", "confirmed": True})

        @server.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])
        async def metadata(request):
            base = str(request.base_url).rstrip("/")
            return JSONResponse({"issuer": base, "authorization_endpoint": f"{base}/auth/authorize",
                                 "token_endpoint": f"{base}/auth/token", "registration_endpoint": f"{base}/auth/register",
                                 "code_challenge_methods_supported": ["S256"]})

        @server.custom_route("/auth/register", methods=["POST"])
        async def register(request):
            body = await request.json()
            cid = fake._next("client")
            fake.clients[cid] = body
            return JSONResponse({"client_id": cid, "redirect_uris": body["redirect_uris"]}, status_code=201)

        @server.custom_route("/auth/token", methods=["POST"])
        async def token(request):
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return JSONResponse({"error": "invalid_request"}, status_code=400)
            body = await request.json()
            fake.token_requests.append(body)
            if body.get("grant_type") == "authorization_code":
                q = fake.codes.pop(body.get("code"), None)
                challenge = base64.urlsafe_b64encode(
                    hashlib.sha256(body.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
                if q is None or q["code_challenge"] != challenge or q["redirect_uri"] != body.get("redirect_uri"):
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
            elif body.get("grant_type") == "refresh_token":
                if body.get("refresh_token") not in fake.refresh:
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                fake.refresh.pop(body["refresh_token"])
            else:
                return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
            at, rt = fake._next("at"), fake._next("rt")
            fake.access.add(at)
            fake.refresh[rt] = at
            return JSONResponse({"access_token": at, "refresh_token": rt, "token_type": "Bearer",
                                 "expires_in": 432000, "scope": "mcp:tools"})

        inner = server.streamable_http_app(
            streamable_http_path="/food", stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))

        async def guarded(scope, receive, send):
            if scope["type"] == "http" and scope["path"].startswith("/food"):
                auth = dict(scope["headers"]).get(b"authorization", b"").decode()
                status = 419 if fake.revoked else 401 if auth.removeprefix("Bearer ") not in fake.access else None
                if status:
                    await JSONResponse({"error": "Cannot resolve session"}, status_code=status)(scope, receive, send)
                    return
            await inner(scope, receive, send)

        return guarded


@pytest.fixture(scope="module")
def fake_swiggy():
    import uvicorn

    fake = FakeSwiggy()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(fake.app(), host="127.0.0.1", port=port, loop="asyncio",
                                           log_level="warning", lifespan="on"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    fake.base = f"http://127.0.0.1:{port}"
    yield fake
    server.should_exit = True
    th.join(timeout=10)


@pytest.fixture(scope="module")
def client(db_ready):
    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def swiggy_settings(fake_swiggy, monkeypatch):
    from app.core.config import settings
    from app.personal import services

    monkeypatch.setattr(settings, "pa_service_base_overrides", f"swiggy={fake_swiggy.base}")
    monkeypatch.setattr(settings, "pa_enabled_services", "swiggy")
    monkeypatch.setattr(settings, "pa_oauth_redirect", "loopback")
    services._metadata.clear()
    services._tools_cache.clear()
    return fake_swiggy


def _account(client, email):
    r = client.post("/api/pa/auth/register", json={"email": email, "password": "supersecret1", "name": "Asha Rao",
                                                   "region": "IN"})
    assert r.status_code == 200, r.text
    t = r.json()
    return t, {"Authorization": f"Bearer {t['access_token']}"}


def _connect(client, h, fake):
    start = client.post("/api/pa/services/swiggy/authorize", headers=h)
    assert start.status_code == 200, start.text
    s = start.json()
    code, state = fake.issue_code(s["authorize_url"])  # the user signs in on Swiggy's page in the system browser
    r = client.post("/api/pa/services/swiggy/callback", headers=h, json={"code": code, "state": state})
    assert r.status_code == 200, r.text
    return s, code, state


def test_catalog_lists_services_and_zomato_stays_off(client, swiggy_settings):
    t, h = _account(client, "svc-list@pa.dev")
    items = {s["id"]: s for s in client.get("/api/pa/services", headers=h).json()["items"]}
    assert items["swiggy"]["enabled"] and items["swiggy"]["status"] == "not_connected"
    assert {s["id"] for s in items["swiggy"]["servers"]} == {"swiggy_food", "swiggy_instamart", "swiggy_dineout"}
    assert items["zomato"]["enabled"] is False and items["zomato"]["availability"] == "partner_approval_required"
    r = client.post("/api/pa/services/zomato/authorize", headers=h)
    assert r.status_code == 400 and "third-party" in r.json()["detail"]
    cat = client.get("/api/pa/catalog/apps", headers=h).json()
    assert {s["id"] for s in cat["services"]} == {"swiggy", "zomato"} and "auth" not in cat["services"][0]


def test_sign_in_with_dcr_pkce_and_single_use_state(client, swiggy_settings):
    fake = swiggy_settings
    t, h = _account(client, "svc-auth@pa.dev")
    s, code, state = _connect(client, h, fake)
    q = parse_qs(urlsplit(s["authorize_url"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["scope"] == ["mcp:tools"]
    assert s["redirect_uri"] == "http://localhost:47821/callback" and s["loopback_port"] == 47821
    reg = fake.clients[q["client_id"][0]]
    assert reg["redirect_uris"] == [s["redirect_uri"]] and reg["token_endpoint_auth_method"] == "none"
    exchange = fake.token_requests[-1]
    assert exchange["grant_type"] == "authorization_code" and "code_verifier" in exchange
    assert client.post("/api/pa/services/swiggy/callback", headers=h,
                       json={"code": code, "state": state}).status_code == 400  # state is single-use
    other_t, other_h = _account(client, "svc-other@pa.dev")
    s2 = client.post("/api/pa/services/swiggy/authorize", headers=h).json()
    code2, state2 = fake.issue_code(s2["authorize_url"])
    assert client.post("/api/pa/services/swiggy/callback", headers=other_h,
                       json={"code": code2, "state": state2}).status_code == 400  # bound to the starting user
    items = {x["id"]: x for x in client.get("/api/pa/services", headers=h).json()["items"]}
    assert items["swiggy"]["status"] == "connected"
    # the same registration is reused for the same redirect URI
    assert len({c for c in fake.clients}) == 1
    tools = client.get("/api/pa/services/swiggy_food/tools", headers=h).json()["tools"]
    flags = {x["name"]: x["needs_user_confirmation"] for x in tools}
    assert flags == {"get_addresses": False, "search_restaurants": False, "place_food_order": True,
                     "check_payment_status": False}


def test_server_redirect_mode_browser_callback(client, swiggy_settings, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "pa_oauth_redirect", "server")
    t, h = _account(client, "svc-server@pa.dev")
    s = client.post("/api/pa/services/swiggy/authorize", headers=h).json()
    assert s["redirect_uri"].endswith("/api/pa/oauth/callback") and s["loopback_port"] is None
    code, state = swiggy_settings.issue_code(s["authorize_url"])
    page = client.get("/api/pa/oauth/callback", params={"code": code, "state": state})
    assert page.status_code == 200 and "Swiggy connected" in page.text
    bad = client.get("/api/pa/oauth/callback", params={"error": "access_denied", "error_description": "<b>no</b>"})
    assert bad.status_code == 400 and "<b>" not in bad.text


class ScriptedLLM:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    async def stream(self, messages, *, on_delta, tools=None, stop_event=None, **_):
        self.seen.append(json.loads(json.dumps(messages, default=str)))
        turn = self.turns.pop(0)
        if isinstance(turn, str):
            await on_delta(turn)
            return ChatResult(content=turn)
        name, args = turn
        return ChatResult(tool_calls=[ToolCall(id=f"c{len(self.turns)}", name=name, arguments=args,
                                               raw_arguments=json.dumps(args))])

    async def json(self, messages, schema, **_):
        return {"heading": "x", "summary": "", "facts": []}


def _run(monkeypatch, account, turns, on_device, device_tools=("confirm_action", "open_payment_link")):
    from app.core.db import session_scope
    from app.models import PaConversation
    from app.personal import agent

    llm = ScriptedLLM(turns)

    async def fake_get_llm(db, org_id, **kw):
        return llm

    monkeypatch.setattr(agent, "get_llm", fake_get_llm)
    uid, org = account["user"]["id"], account["profile"]["org_id"]

    async def go():
        async with session_scope() as db:
            conv = PaConversation(user_id=uid)
            db.add(conv)
            await db.flush()
            cid = conv.id
        msg = await agent.save_message(cid, role="user", content="order biryani")
        run = agent.start_run(agent.RunRequest(
            org_id=org, user_id=uid, user_name="Asha", timezone=None, region="IN", session_id=None,
            conversation_id=cid, user_message_id=msg["id"], text="order biryani", device_tools=list(device_tools)))
        events = []
        while (item := await asyncio.wait_for(run.queue.get(), 20)) is not None:
            events.append(item)
            if item["event"] == "tool_call" and item["data"]["where"] == "device":
                agent.registry.deliver(run.id, uid, item["data"]["id"], on_device(item["data"]))
        return events

    return asyncio.run(go()), llm


def _results(llm):
    return [json.loads(m["content"]) for m in llm.seen[-1] if m["role"] == "tool"]


def test_agent_orders_with_confirmation_and_upi_link(client, swiggy_settings, monkeypatch):
    fake = swiggy_settings
    t, h = _account(client, "svc-order@pa.dev")
    _connect(client, h, fake)
    asked = []

    def device(call):
        asked.append(call)
        return {"confirmed": True} if call["name"] == "confirm_action" else {"outcome": "completed"}

    events, llm = _run(monkeypatch, t, [
        ("list_service_tools", {"service": "swiggy_food"}),
        ("call_service", {"service": "swiggy_food", "tool": "search_restaurants",
                          "arguments": {"query": "biryani", "addressId": "addr1"}}),
        ("call_service", {"service": "swiggy_food", "tool": "place_food_order",
                          "arguments": {"addressId": "addr1", "paymentMethod": "SwiggyMoney"}}),
        ("call_service", {"service": "swiggy_food", "tool": "place_food_order",
                          "arguments": {"addressId": "addr1", "paymentMethod": "UPI", "intentApp": "phonepe"}}),
        "Ordered — pay in PhonePe.",
    ], device)
    listed, searched, wallet, placed = _results(llm)
    assert "Connected services" in llm.seen[0][0]["content"] and "swiggy_food" in llm.seen[0][0]["content"]
    assert any(x["name"] == "place_food_order" and x["needs_user_confirmation"] for x in listed["tools"])
    assert "widget" not in json.dumps(searched) and searched["result"]["restaurants"][0]["name"] == "Meghana Foods"
    assert "isn't allowed" in wallet["error"]  # wallet debit refused: the user pays outside the agent
    # the server asked the phone itself before placing (the model never called confirm_action)
    assert [c["name"] for c in asked] == ["confirm_action"] and "place food order" in asked[0]["args"]["summary"]
    assert placed["payment_link"] == "https://pay.swiggy.test/b/1" and "open_payment_link" in placed["next_step"]
    assert fake.placed == ["UPI"]
    assert any(e["event"] == "run.completed" for e in events)


def test_declined_confirmation_places_nothing_and_needs_device(client, swiggy_settings, monkeypatch):
    fake = swiggy_settings
    before = len(fake.placed)
    t, h = _account(client, "svc-decline@pa.dev")
    _connect(client, h, fake)
    place = ("call_service", {"service": "swiggy_food", "tool": "place_food_order",
                              "arguments": {"addressId": "addr1", "paymentMethod": "Cash"}})
    _, llm = _run(monkeypatch, t, [place, "OK, not ordering."], lambda call: {"confirmed": False})
    assert _results(llm)[0]["declined"] is True
    _, llm = _run(monkeypatch, t, [place, "I can't confirm here."], lambda call: {}, device_tools=())
    assert "confirmation" in _results(llm)[0]["error"]
    assert len(fake.placed) == before


def test_expired_token_refreshes_with_rotation_and_revocation_needs_sign_in(client, swiggy_settings, monkeypatch):
    fake = swiggy_settings
    t, h = _account(client, "svc-refresh@pa.dev")
    _connect(client, h, fake)
    fake.access.clear()  # Swiggy expired the access token
    r = client.get("/api/pa/services/swiggy_food/tools", headers=h)
    assert r.status_code == 200, r.text
    refresh = [x for x in fake.token_requests if x["grant_type"] == "refresh_token"]
    assert len(refresh) == 1 and set(refresh[0]) == {"grant_type", "refresh_token"}  # JSON body, no client auth
    assert refresh[0]["refresh_token"] not in fake.refresh  # the old refresh token is gone (rotated)

    fake.revoked = True
    try:
        from app.personal import services

        services._tools_cache.clear()
        r = client.get("/api/pa/services/swiggy_food/tools", headers=h)
        assert r.status_code == 400 and "reconnect" in r.json()["detail"]
        items = {x["id"]: x for x in client.get("/api/pa/services", headers=h).json()["items"]}
        assert items["swiggy"]["status"] == "reauth_required"
        locks = client.get("/api/pa/lock/events", headers=h).json()["items"]
        assert locks[0]["app_id"] == "swiggy" and locks[0]["details"]["via"] == "official_api"
    finally:
        fake.revoked = False
    _connect(client, h, fake)  # signing in again restores it and closes the lock
    items = {x["id"]: x for x in client.get("/api/pa/services", headers=h).json()["items"]}
    assert items["swiggy"]["status"] == "connected"
    assert client.get("/api/pa/lock/events?open_only=true", headers=h).json()["items"] == []
    assert client.delete("/api/pa/services/swiggy", headers=h).json()["ok"]
    assert client.delete("/api/pa/services/swiggy", headers=h).status_code == 404
