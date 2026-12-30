"""Personal Agent backend (/api/pa): auth sessions, catalog, connections, Credential Lock, payment audit, memory palace
and the agent run loop with device-side tools."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.llm.client import ChatResult, ToolCall


# ------------------------------------------------------------------------------------------------ guards
def test_redaction_removes_card_numbers_codes_and_passwords():
    from app.personal.guard import find_card_numbers, luhn_ok, redact, scrub, sensitive_keys

    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")
    text, kinds = redact("pay with 4111 1111 1111 1111 exp 12/28 cvv 123, my OTP is 482913 and password: hunter2")
    assert "4111" not in text and "123," not in text and "482913" not in text and "hunter2" not in text
    assert set(kinds) == {"card_number", "card_expiry", "cvv", "otp", "password"}
    # order ids, phone numbers and prices are not cards
    assert redact("Order #4069 3346 1123 4567, call 9876543210, total ₹1,249")[1] == []
    assert find_card_numbers("5500-0000-0000-0004") == ["5500-0000-0000-0004"]
    cleaned = scrub({"note": "card 4111111111111111", "cvv": "123", "nested": [{"upi_pin": "1234"}]})
    assert cleaned == {"note": "card [card number removed]", "cvv": "[removed]", "nested": [{"upi_pin": "[removed]"}]}
    assert sensitive_keys({"a": {"card_number": 1}}) == ["card_number"]


# ----------------------------------------------------------------------------------------------- catalog
def test_catalog_regions_validate_and_cover_india_commerce():
    from app.personal import catalog

    for code in catalog.REGIONS:
        body = catalog.region_catalog(code)
        assert body["apps"] and body["policy"]["paymentHosts"] and body["etag"]
        assert {a["category"] for a in body["apps"]} == {"consumer", "productive"}
        assert any(a["id"] == "gmail" for a in body["apps"])
    india = {a["id"]: a for a in catalog.region_catalog("IN")["apps"]}
    for app_id in ("zomato", "swiggy", "makemytrip", "uber", "amazon_in", "flipkart", "blinkit"):
        assert app_id in india, app_id
    assert india["zomato"]["confidence"] != "F" and india["swiggy"]["confidence"] != "F"  # never sold as guaranteed
    assert india["swiggy_instamart"]["integration"]["mode"] == "handoff"
    assert india["google_search"]["url"] == "https://www.google.co.in"
    assert india["gmail"]["integration"]["mode"] == "external"  # Google blocks sign-in in embedded WebViews
    assert catalog.region_catalog("US")["apps"][0]["region"] == "US"
    assert {a["id"]: a for a in catalog.region_catalog("US")["apps"]}["apple_music"]["confidence"] == "F"
    with pytest.raises(catalog.CatalogError):
        catalog.region_catalog("FR")


# ------------------------------------------------------------------------------------------- API fixtures
@pytest.fixture(scope="module")
def client(db_ready):
    from app.main import app

    with TestClient(app) as c:
        yield c


def _register(client, email, region="IN"):
    r = client.post("/api/pa/auth/register", json={"email": email, "password": "supersecret1", "name": "Asha Rao",
                                                   "region": region, "device_name": "Pixel 9"})
    assert r.status_code == 200, r.text
    return r.json()


def _h(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}", "X-Timezone": "Asia/Kolkata"}


@pytest.fixture(scope="module")
def account(client):
    t = _register(client, "asha@pa.dev")
    # the workspace needs a model provider; runs in these tests patch get_llm, utilities use the mock
    from app.core.db import session_scope
    from app.models import Organization, Provider

    async def add_mock():
        async with session_scope() as db:
            org = await db.get(Organization, t["profile"]["org_id"])
            p = Provider(org_id=org.id, name="Mock", kind="mock", base_url="mock://local", default_model="mock-1",
                         is_default=True)
            db.add(p)
            await db.flush()
            org.settings = {**(org.settings or {}), "default_provider_id": p.id}

    asyncio.run(add_mock())
    return t


# ------------------------------------------------------------------------------------------------- auth
def test_register_login_refresh_rotation_and_reuse_detection(client, account):
    assert account["profile"]["region"] == "IN" and account["refresh_token"] and account["session_id"]
    assert client.post("/api/pa/auth/register", json={"email": "asha@pa.dev", "password": "supersecret1",
                                                      "name": "Dup"}).status_code == 409
    login = client.post("/api/pa/auth/login", json={"email": "ASHA@pa.dev", "password": "supersecret1"}).json()
    me = client.get("/api/pa/me", headers=_h(login)).json()
    assert me["user"]["email"] == "asha@pa.dev" and me["profile"]["settings"]["background"]["enabled"] is False
    rotated = client.post("/api/pa/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert rotated.status_code == 200 and rotated.json()["refresh_token"] != login["refresh_token"]
    # replaying the old refresh token revokes the session (stolen-token detection) …
    assert client.post("/api/pa/auth/refresh", json={"refresh_token": login["refresh_token"]}).status_code == 401
    # … so the rotated one and the access tokens of that session stop working too
    assert client.post("/api/pa/auth/refresh", json={"refresh_token": rotated.json()["refresh_token"]}).status_code == 401
    assert client.get("/api/pa/me", headers=_h(rotated.json())).status_code == 401
    assert client.get("/api/pa/me", headers=_h(account)).status_code == 200  # other device unaffected


def test_logout_runs_credential_lock(client):
    t = _register(client, "logout@pa.dev")
    h = _h(t)
    assert client.post("/api/pa/apps/connect", headers=h, json={"app_id": "swiggy"}).status_code == 200
    out = client.post("/api/pa/auth/logout", headers=h).json()
    assert out["locked_apps"] == ["swiggy"] and out["clear_browser_data"] is True
    assert client.get("/api/pa/me", headers=h).status_code == 401
    t2 = client.post("/api/pa/auth/login", json={"email": "logout@pa.dev", "password": "supersecret1"}).json()
    conns = client.get("/api/pa/apps/connections", headers=_h(t2)).json()["items"]
    assert conns[0]["status"] == "reauth_required"
    events = client.get("/api/pa/lock/events", headers=_h(t2)).json()["items"]
    assert events[0]["event_type"] == "logout" and events[0]["app_id"] == "swiggy"


# ------------------------------------------------------------------------------------- catalog + connections
def test_catalog_etag_and_region_change_revalidates_connections(client):
    t = _register(client, "region@pa.dev")
    h = _h(t)
    r = client.get("/api/pa/catalog/apps", headers=h)
    assert r.status_code == 200 and r.json()["region"] == "IN"
    assert client.get("/api/pa/catalog/apps", headers={**h, "If-None-Match": r.headers["etag"]}).status_code == 304
    assert len(client.get("/api/pa/catalog/regions", headers=h).json()["items"]) == 4
    for app_id in ("zomato", "uber", "gmail"):
        assert client.post("/api/pa/apps/connect", headers=h, json={"app_id": app_id}).status_code == 200
    assert client.post("/api/pa/apps/connect", headers=h, json={"app_id": "doordash"}).status_code == 404
    out = client.patch("/api/pa/me", headers=h, json={"region": "US"}).json()
    assert out["region"] == "US" and out["dropped_connections"] == ["zomato"]
    left = {c["app_id"]: c["region"] for c in client.get("/api/pa/apps/connections", headers=h).json()["items"]}
    assert left == {"uber": "US", "gmail": "US"}


def test_background_settings_need_listening_consent(client, account):
    h = _h(account)
    assert client.put("/api/pa/settings/background", headers=h,
                      json={"enabled": True, "listening": True}).status_code == 400
    s = client.put("/api/pa/settings/background", headers=h,
                   json={"enabled": True, "listening": True, "consent": True, "check_interval_minutes": 5}).json()
    bg = s["settings"]["background"]
    assert bg["listening"] is True and bg["listening_consent_at"] and bg["check_interval_minutes"] == 15
    s = client.put("/api/pa/settings/background", headers=h, json={"enabled": False}).json()
    assert s["settings"]["background"]["listening"] is False and s["settings"]["background"]["screen_off"] is False


# -------------------------------------------------------------------------------- lock + payment audit
def test_lock_events_store_domain_only_and_resolve(client, account):
    h = _h(account)
    client.post("/api/pa/apps/connect", headers=h, json={"app_id": "amazon_in"})
    ev = client.post("/api/pa/lock/events", headers=h, json={
        "app_id": "amazon_in", "event_type": "reauth",
        "host": "https://www.amazon.in/ap/signin?openid.return_to=secret-token"}).json()
    assert ev["host"] == "www.amazon.in"
    status = {c["app_id"]: c["status"] for c in client.get("/api/pa/apps/connections", headers=h).json()["items"]}
    assert status["amazon_in"] == "reauth_required"
    assert client.post("/api/pa/lock/events", headers=h, json={"app_id": "x", "password": "p"}).status_code == 422
    done = client.post(f"/api/pa/lock/events/{ev['id']}/resolve", headers=h, json={"resolution": "completed"}).json()
    assert done["resolved_at"] and done["resolution"] == "completed"
    status = {c["app_id"]: c["status"] for c in client.get("/api/pa/apps/connections", headers=h).json()["items"]}
    assert status["amazon_in"] == "connected"
    re = client.post("/api/pa/lock/reauth", headers=h, json={"app_id": "flipkart"}).json()
    assert re["reauth_url"] == "https://www.flipkart.com" and re["event"]["event_type"] == "reauth"


def test_payment_events_hold_outcomes_only(client, account):
    h = _h(account)
    ok = client.post("/api/pa/payments/events", headers=h, json={"app_id": "swiggy", "method": "upi",
                                                                "status": "initiated", "target": "phonepe"})
    assert ok.status_code == 200 and ok.json()["flow_id"]
    for bad in ({"method": "card", "status": "completed", "card_number": "4111111111111111"},
                {"method": "upi", "status": "completed", "target": "asha@okicici"},
                {"method": "card", "status": "completed", "target": "4111111111111111"}):
        assert client.post("/api/pa/payments/events", headers=h, json=bad).status_code == 422, bad
    items = client.get("/api/pa/payments/events", headers=h).json()["items"]
    assert [i["status"] for i in items] == ["initiated"]


# --------------------------------------------------------------------------------------------- memory palace
def test_memory_palace_recall_links_and_rights(client):
    t = _register(client, "memory@pa.dev")
    h = _h(t)
    from app.personal.memory import palace

    uid = t["user"]["id"]

    async def seed():
        await palace().add_chapter(user_id=uid, conversation_id="c-old", conversation_title="Weekend", session_id=None,
                                   heading="Dinner plans with Rahul", summary="Planned dinner on Saturday.",
                                   facts=[{"entity_type": "plan", "content": "Dinner with Rahul on Saturday at 8",
                                           "subjects": ["Rahul"]}])
        return await palace().add_chapter(
            user_id=uid, conversation_id="c-car", conversation_title="Catch-up", session_id=None,
            heading="Rahul's new car", summary="Rahul talked about buying a car.",
            facts=[{"entity_type": "event", "content": "Rahul told the user he bought a new Tata Nexon EV car",
                    "subjects": ["Rahul", "Tata Nexon EV"]},
                   {"entity_type": "preference", "content": "User prefers window seats", "subjects": []}])

    ch = asyncio.run(seed())
    hits = client.post("/api/pa/memory/recall", headers=h,
                       json={"query": "who told me about the new car a few days back?", "days_back": 7}).json()["items"]
    assert hits[0]["node"]["content"].startswith("Rahul told the user")
    assert hits[0]["chapter"]["heading"] == "Rahul's new car"
    assert hits[0]["related"] and "Dinner with Rahul" in hits[0]["related"][0]["content"]  # RECALLED_FROM link
    toc = client.get("/api/pa/memory/chapters", headers=h).json()["items"]
    assert [c["heading"] for c in toc] == ["Rahul's new car", "Dinner plans with Rahul"]
    full = client.get(f"/api/pa/memory/chapters/{ch['id']}", headers=h).json()
    assert len(full["nodes"]) == 2
    node_id = full["nodes"][1]["id"]
    assert client.patch(f"/api/pa/memory/nodes/{node_id}", headers=h,
                        json={"content": "User prefers aisle seats"}).json()["content"] == "User prefers aisle seats"
    assert client.patch(f"/api/pa/memory/nodes/{node_id}", headers=h,
                        json={"content": "my OTP is 123456"}).status_code == 422
    assert client.delete(f"/api/pa/memory/nodes/{node_id}", headers=h).json()["ok"]
    pinned = client.post("/api/pa/memory/remember", headers=h,
                         json={"content": "Home is HSR Layout, Bengaluru", "subjects": ["home"],
                               "entity_type": "place"}).json()
    assert pinned["source"] == "user"
    exported = client.get("/api/pa/memory/export", headers=h).json()
    assert exported["store"] == "sql" and len(exported["chapters"]) == 3
    other = _register(client, "other@pa.dev")  # isolation between users
    assert client.get(f"/api/pa/memory/chapters/{ch['id']}", headers=_h(other)).status_code == 404
    assert client.delete("/api/pa/memory", headers=h).status_code == 400
    assert client.delete("/api/pa/memory?confirm=true", headers=h).json()["deleted_chapters"] == 3
    assert client.get("/api/pa/memory/chapters", headers=h).json()["items"] == []


# ------------------------------------------------------------------------------------------------ the agent run
class ScriptedLLM:
    """Plays back a fixed list of turns; records the messages it was shown."""

    def __init__(self, turns, chapter=None):
        self.turns = list(turns)
        self.seen: list[list[dict]] = []
        self.chapter = chapter or {"heading": "Chat", "summary": "", "facts": []}

    async def stream(self, messages, *, on_delta, tools=None, stop_event=None, **_):
        self.seen.append(json.loads(json.dumps(messages, default=str)))
        turn = self.turns.pop(0)
        if isinstance(turn, str):
            for i in range(0, len(turn), 7):
                await on_delta(turn[i:i + 7])
            return ChatResult(content=turn)
        name, args = turn
        return ChatResult(content="", tool_calls=[ToolCall(id=f"call_{name}_{len(self.turns)}", name=name,
                                                           arguments=args, raw_arguments=json.dumps(args))])

    async def json(self, messages, schema, **_):
        return self.chapter


def _patch_llm(monkeypatch, llm):
    import app.personal.agent as agent

    async def fake_get_llm(db, org_id, **kw):
        return llm

    monkeypatch.setattr(agent, "get_llm", fake_get_llm)


def _sse(client, url, h, body):
    events = []
    with client.stream("POST", url, headers=h, json=body) as r:
        assert r.status_code == 200, r.read()
        event = None
        for line in r.iter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:") and event:
                events.append((event, json.loads(line[5:].strip())))
    return events


def test_run_streams_server_tools_and_redacts_cards(client, account, monkeypatch):
    h = _h(account)
    from app.personal.memory import palace

    asyncio.run(palace().remember(user_id=account["user"]["id"], content="User's favourite biryani is from Meghana",
                                  subjects=["Meghana Foods"]))
    llm = ScriptedLLM([("recall_memory", {"query": "favourite biryani"}), "You like Meghana's biryani."])
    _patch_llm(monkeypatch, llm)
    conv = client.post("/api/pa/conversations", headers=h, json={}).json()
    events = _sse(client, f"/api/pa/conversations/{conv['id']}/messages", h,
                  {"text": "Where do I like biryani from? card 4111 1111 1111 1111"})
    kinds = [e for e, _ in events]
    assert kinds[:3] == ["user_message", "notice", "run.started"] and kinds[-1] == "run.completed"
    tool_call = next(d for e, d in events if e == "tool_call")
    assert tool_call["where"] == "server" and tool_call["name"] == "recall_memory"
    assert "".join(d["text"] for e, d in events if e == "token") == "You like Meghana's biryani."
    user_msg = next(d for e, d in events if e == "user_message")
    assert "4111" not in user_msg["content"] and "[card number removed]" in user_msg["content"]
    assert "4111" not in json.dumps(llm.seen)  # never reached the model
    tool_msgs = [m for m in llm.seen[1] if m["role"] == "tool"]
    assert "Meghana" in tool_msgs[0]["content"]
    # system prompt carries the payment rule (spec §14.6) and the region
    assert "Trigger the secure card-entry flow" in llm.seen[0][0]["content"] and "India" in llm.seen[0][0]["content"]
    msgs = client.get(f"/api/pa/conversations/{conv['id']}/messages", headers=h).json()["items"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "assistant"]
    assert msgs[-1]["content"] == "You like Meghana's biryani."
    assert client.get("/api/pa/conversations", headers=h).json()["items"][0]["title"].startswith("Where do I like")


def test_device_tools_round_trip_and_credential_lock(account, monkeypatch, db_ready):
    from app.core.db import session_scope
    from app.models import PaConversation, PaMessage
    from app.personal import agent

    llm = ScriptedLLM([("browser_open", {"app_id": "swiggy"}),
                       ("browser_type", {"element_id": "e3", "text": "biryani", "submit": True}),
                       "Swiggy wants you to sign in first — tap the sign-in screen, then tell me."])
    _patch_llm(monkeypatch, llm)
    uid, org = account["user"]["id"], account["profile"]["org_id"]

    async def scenario():
        async with session_scope() as db:
            conv = PaConversation(user_id=uid, title="Order food")
            db.add(conv)
            await db.flush()
            cid = conv.id
        user_msg = await agent.save_message(cid, role="user", content="order biryani on swiggy")
        run = agent.start_run(agent.RunRequest(
            org_id=org, user_id=uid, user_name="Asha", timezone="Asia/Kolkata", region="IN", session_id=None,
            conversation_id=cid, user_message_id=user_msg["id"], text="order biryani on swiggy",
            device_tools=["browser_open", "browser_type", "browser_read"], connections={"swiggy": "connected"}))
        events = []
        while True:
            item = await asyncio.wait_for(run.queue.get(), 10)
            if item is None:
                break
            events.append((item["event"], item["data"]))
            if item["event"] == "tool_call":
                call = item["data"]
                assert call["where"] == "device"
                if call["name"] == "browser_open":
                    page = {"app_id": "swiggy", "title": "Swiggy", "host": "www.swiggy.com",
                            "text": "Search for restaurants. Saved card 4111 1111 1111 1111",
                            "elements": [{"id": "e3", "role": "searchbox", "label": "Search"}]}
                    assert agent.registry.deliver(run.id, uid, call["id"], page)
                else:
                    assert not agent.registry.deliver(run.id, "someone-else", call["id"], {})  # owner only
                    assert agent.registry.deliver(run.id, uid, call["id"], {
                        "locked": True, "app_id": "swiggy", "host": "www.swiggy.com", "lock_event_id": "ev-1",
                        "page_text": "Enter OTP"})
        async with session_scope() as db:
            import sqlalchemy as sa

            tools = (await db.execute(sa.select(PaMessage).where(PaMessage.conversation_id == cid,
                                                                 PaMessage.role == "tool"))).scalars().all()
        return events, [t.content for t in tools]

    events, tool_rows = asyncio.run(scenario())
    kinds = [e for e, _ in events]
    assert kinds.count("tool_call") == 2 and "lock.required" in kinds and kinds[-1] == "run.completed"
    lock = next(d for e, d in events if e == "lock.required")
    assert lock == {"app_id": "swiggy", "event_id": "ev-1", "host": "www.swiggy.com"}
    # page content is scrubbed before it is stored or shown to the model; the lock hides the login page entirely
    assert "4111" not in tool_rows[0] and "[card number removed]" in tool_rows[0]
    assert "Credential Lock" in tool_rows[1] and "OTP" not in tool_rows[1]
    assert "Credential Lock" in llm.seen[2][-1]["content"]


def test_device_tool_unavailable_and_interrupt(account, monkeypatch, db_ready):
    from app.core.db import session_scope
    from app.models import PaConversation
    from app.personal import agent

    llm = ScriptedLLM([("browser_open", {"app_id": "swiggy"}), "I can't open apps from this device."])
    _patch_llm(monkeypatch, llm)
    uid, org = account["user"]["id"], account["profile"]["org_id"]

    async def scenario():
        async with session_scope() as db:
            conv = PaConversation(user_id=uid)
            db.add(conv)
            await db.flush()
            cid = conv.id
        msg = await agent.save_message(cid, role="user", content="open swiggy")
        base = dict(org_id=org, user_id=uid, user_name="Asha", timezone=None, region="IN", session_id=None,
                    conversation_id=cid, text="open swiggy", user_message_id=msg["id"])
        run = agent.start_run(agent.RunRequest(**base))  # no device tools advertised
        events = []
        while (item := await asyncio.wait_for(run.queue.get(), 10)) is not None:
            events.append(item)
        result = next(i["data"] for i in events if i["event"] == "tool_result")
        assert result["ok"] is False
        # a second message interrupts a run that waits on the phone
        slow = ScriptedLLM([("confirm_action", {"summary": "Order biryani ₹349"})])
        _patch_llm(monkeypatch, slow)
        first = agent.start_run(agent.RunRequest(**base, device_tools=["confirm_action"]))
        while (item := await asyncio.wait_for(first.queue.get(), 10))["event"] != "tool_call":
            pass
        _patch_llm(monkeypatch, ScriptedLLM(["New turn."]))
        second = agent.start_run(agent.RunRequest(**base, device_tools=["confirm_action"]))
        rest = []
        while (item := await asyncio.wait_for(first.queue.get(), 10)) is not None:
            rest.append(item)
        while await asyncio.wait_for(second.queue.get(), 10) is not None:
            pass
        return rest

    rest = asyncio.run(scenario())
    assert any(i["event"] == "run.completed" and i["data"]["stopped"] for i in rest)


def test_chapterize_and_background_tick(client, account, monkeypatch):
    h = _h(account)
    from app.personal import agent

    llm = ScriptedLLM(["Booked!"], chapter={
        "heading": "Booked a cab to the airport", "summary": "User booked an Uber to BLR airport.",
        "facts": [{"entity_type": "event", "content": "User booked an Uber to Bengaluru airport for 6 am",
                   "subjects": ["Uber", "Bengaluru airport"]},
                  {"entity_type": "fact", "content": "Card 4111 1111 1111 1111 was used", "subjects": []}]})
    _patch_llm(monkeypatch, llm)
    conv = client.post("/api/pa/conversations", headers=h, json={}).json()
    _sse(client, f"/api/pa/conversations/{conv['id']}/messages", h, {"text": "book a cab to the airport at 6"})
    out = client.post(f"/api/pa/conversations/{conv['id']}/close", headers=h).json()
    ch = out["chapter"]
    assert ch["heading"] == "Booked a cab to the airport"
    assert [n["content"] for n in ch["nodes"]] == ["User booked an Uber to Bengaluru airport for 6 am"]
    assert client.post(f"/api/pa/conversations/{conv['id']}/close", headers=h).json()["chapter"] is None
    hits = client.post("/api/pa/memory/recall", headers=h, json={"query": "airport cab"}).json()["items"]
    assert hits and hits[0]["chapter"]["conversation_id"] == conv["id"]
    client.put("/api/pa/settings/background", headers=h, json={"enabled": True, "timers": True})
    tick = client.post("/api/pa/background/tick", headers=h, json={}).json()
    assert tick["enabled"] is True and tick["next_check_minutes"] >= 15
    deleted = client.delete(f"/api/pa/conversations/{conv['id']}?forget=true", headers=h).json()
    assert deleted["forgotten_chapters"] == 1
    assert agent.registry.active_for(conv["id"]) is None
