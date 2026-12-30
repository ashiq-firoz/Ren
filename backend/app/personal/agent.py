"""Personal agent runtime.

One *run* per user message. The run streams tokens to the phone (SSE) and loops model → tools → model. Tools run in
two places:
  server  memory palace (recall / read chapter / remember) and the app list
  device  everything that touches the user's apps — the agent browser, native-app handoff, confirmations, the secure
          card sheet, payment handoff, reminders. The run emits `tool_call`, the phone executes it and POSTs the
          result to /api/pa/runs/{run}/tool-results, and the run resumes.

The Credential Lock Protocol and the payment rules are enforced on the phone (it never lets the agent read or type into
login, OTP or card fields and hands those screens to the user); results are scrubbed again here before they are
stored or shown to a model.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from app.core.config import settings
from app.core.db import iso, new_id, session_scope, utcnow
from app.llm.client import LLMError
from app.llm.providers import get_llm
from app.models import PaConversation, PaMessage
from app.personal import catalog, services
from app.personal.guard import redact, scrub
from app.personal.memory import palace, window

log = logging.getLogger("ren.pa.agent")

MAX_STEPS = 14
HISTORY_MESSAGES = 30
RESULT_CHARS = 12000
CHAPTER_EVERY = 8  # un-chaptered user/assistant messages before a chapter is written

CARD_PROMPT = (
    "When the user needs to make a card payment, do not ask them to type card numbers into the chat. Trigger the "
    "secure card-entry flow via the available tool. The tool will provide the card value at the moment of entry. You "
    "never receive, store, or log card details. You only know whether the payment flow was initiated or completed."
)

SYSTEM_PROMPT = """You are {user_name}'s personal agent on their phone. You chat with them and operate the apps they \
connected, using the agent browser on their device (their own logged-in sessions) or by handing off to the app.

Now: {now} ({tz}). Region: {region_name} ({region}). Currency: {currency}.

## Connected apps
{apps}

## How to work
- Use the apps above. Open a web app with browser_open, read the page with browser_read, act with browser_click / \
browser_type, and read again after each action. Element ids like [e12] come from the latest page read.
- Apps in "handoff" mode (or when the website can't complete a step) finish in the native app: call open_native_app \
with one of the app's link actions and tell the user what to tap there.
- Apps in "external" mode can't be driven by you; open them for the user with open_native_app and say so.
- Before anything irreversible — placing an order, booking or requesting a ride, sending a message or email, \
cancelling — call confirm_action with a one-line summary that includes the price/total, and continue only if confirmed.
- Ask a short question when a choice is genuinely the user's (address, size, which restaurant). Otherwise act.
- Keep replies short; this is a phone. Use the user's currency and local time.

## Credential Lock (never break)
- You never see, type, or ask for passwords, OTPs, PINs or verification codes, and you never operate sign-in, \
sign-up, consent or 2-factor screens. If a tool result says `locked`, a sign-in screen you cannot see is open for the \
user: tell them briefly, stop, and continue after they say they've signed in.
- Never ask the user to share a password or code with you.

## Payments (never break)
- You never handle payment credentials and you never press a final Pay button. At the payment step call \
handoff_payment: the user pays themselves (UPI/wallets open their payment app; cards go into the page directly).
- {card_prompt}
- You only learn whether a payment was initiated, completed, cancelled or failed.

## Memory palace
Past conversations are stored as chapters (heading + summary) holding detail nodes. Use recall_memory for anything \
the user told you before ("who told me about the new car?"), read_chapter for detail, and remember for durable facts \
the user wants kept (preferences, addresses they mention, people). Don't recall for small talk.
Recent chapters:
{toc}
{services}{device}"""

CHAPTER_PROMPT = """You maintain a personal memory palace. Fold this conversation excerpt into ONE chapter:
- heading: 3-8 words, like a table-of-contents entry ("Ordered biryani from Swiggy", "Rahul's new car").
- summary: 1-3 sentences — what happened and what it was about.
- facts: durable details worth recalling later, each self-contained and dated in words if relevant: who said what, \
people and relationships, places, plans, preferences, purchases/orders (item, app, price), decisions. Put the people / \
places / things a fact is about in `subjects` (proper names when known). Never include passwords, codes, card or \
account numbers. Return an empty list when nothing is worth keeping."""

CHAPTER_SCHEMA = {
    "type": "object",
    "properties": {
        "heading": {"type": "string"},
        "summary": {"type": "string"},
        "facts": {"type": "array", "items": {"type": "object", "properties": {
            "entity_type": {"type": "string", "enum": ["person", "place", "event", "preference", "plan", "purchase",
                                                       "fact"]},
            "content": {"type": "string"},
            "subjects": {"type": "array", "items": {"type": "string"}},
        }, "required": ["entity_type", "content", "subjects"]}},
    },
    "required": ["heading", "summary", "facts"],
}


# ------------------------------------------------------------------------------------------------ tool definitions
@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    parameters: dict
    where: str = "device"  # device | server
    waits_for_user: bool = False

    def spec(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}


def _obj(props: dict | None = None, required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": props or {}, "required": list(required)}


_S = {"type": "string"}
TOOLS: dict[str, ToolDef] = {t.name: t for t in (
    ToolDef("recall_memory", "Search the memory palace for facts from past conversations (people, plans, purchases, "
            "what someone said). Returns matching facts with their chapter.",
            _obj({"query": {"type": "string", "description": "what to look for, e.g. 'new car'"},
                  "days_back": {"type": "number", "description": "only facts from the last N days (optional)"}},
                 ("query",)), where="server"),
    ToolDef("read_chapter", "Read one memory chapter with all its detail nodes.",
            _obj({"chapter_id": _S}, ("chapter_id",)), where="server"),
    ToolDef("remember", "Save a durable fact to the memory palace (a preference, an address, a person, a plan).",
            _obj({"fact": {"type": "string", "description": "self-contained sentence"},
                  "subjects": {"type": "array", "items": _S, "description": "people/places/things it is about"},
                  "entity_type": {"type": "string", "enum": ["person", "place", "event", "preference", "plan",
                                                             "purchase", "fact"]}}, ("fact",)), where="server"),
    ToolDef("list_apps", "List the apps in the user's region catalog with connection status, web-support confidence "
            "and the link actions available for open_native_app.", _obj(), where="server"),
    ToolDef("list_service_tools", "List the tools of a connected official service (e.g. swiggy_food, "
            "swiggy_instamart, swiggy_dineout) with their arguments and which ones need the user's confirmation.",
            _obj({"service": {"type": "string", "description": "service id from Connected services"}},
                 ("service",)), where="server"),
    ToolDef("call_service", "Call one tool of a connected official service. Order placement, checkout, bookings, "
            "cancellations and address changes ask the user to confirm on their phone first.",
            _obj({"service": _S, "tool": _S,
                  "arguments": {"type": "object", "description": "the tool's arguments as listed by list_service_tools"}},
                 ("service", "tool")), where="server"),
    ToolDef("open_payment_link", "Hand a payment to the user: opens the service's HTTPS payment link outside the app "
            "so they pay in their own UPI app. Returns completed/cancelled/failed as the user reports it — verify with "
            "the service's payment-status tool afterwards.",
            _obj({"url": {"type": "string", "description": "the payment_link from the service result"},
                  "app_id": _S, "amount": {"type": "string", "description": "e.g. '₹349'"}}, ("url",)),
            waits_for_user=True),
    ToolDef("browser_open", "Open a connected app (its home page, or a URL on that app's site) in the agent browser "
            "on the phone and return a page read.",
            _obj({"app_id": _S, "url": {"type": "string", "description": "optional https URL on the app's own site"}},
                 ("app_id",))),
    ToolDef("browser_read", "Read the current page: title, URL, visible text and interactive elements as [e<n>] ids.",
            _obj({"app_id": {"type": "string", "description": "optional; defaults to the last app used"},
                  "focus": {"type": "string", "description": "optional text to prioritise in the read"}})),
    ToolDef("browser_click", "Click an element from the latest page read. Returns the page read after the click.",
            _obj({"element_id": {"type": "string", "description": "e.g. e12"}, "app_id": _S}, ("element_id",))),
    ToolDef("browser_type", "Type text into an input from the latest page read (search boxes, addresses, notes). "
            "Refused for password, OTP, PIN and card fields.",
            _obj({"element_id": _S, "text": _S, "submit": {"type": "boolean", "description": "press Enter after"},
                  "app_id": _S}, ("element_id", "text"))),
    ToolDef("browser_scroll", "Scroll the page and return a fresh read.",
            _obj({"direction": {"type": "string", "enum": ["down", "up"]}, "app_id": _S})),
    ToolDef("browser_back", "Go back one page in the agent browser.", _obj({"app_id": _S})),
    ToolDef("browser_show", "Show the agent browser to the user (they watch or take over), with a short note.",
            _obj({"app_id": _S, "note": _S}), waits_for_user=False),
    ToolDef("browser_close", "Close an app's browser session when you're done with it.", _obj({"app_id": _S})),
    ToolDef("open_native_app", "Hand off to the app installed on the phone (or its website) using one of the app's "
            "link actions from list_apps, e.g. search, ride, open.",
            _obj({"app_id": _S, "action": {"type": "string", "description": "link action, e.g. 'search' or 'open'"},
                  "params": {"type": "object", "description": "values for the link template, e.g. {\"query\": ...}"}},
                 ("app_id",))),
    ToolDef("confirm_action", "Ask the user to confirm an irreversible step (order, booking, ride, send, cancel). "
            "Returns confirmed true/false.",
            _obj({"summary": {"type": "string", "description": "one line incl. total price"},
                  "app_id": _S}, ("summary",)), waits_for_user=True),
    ToolDef("request_secure_card_entry", "Open the secure card-entry sheet on the phone. The card goes straight into "
            "the payment page; you only get whether it was filled.",
            _obj({"app_id": _S, "reason": _S}), waits_for_user=True),
    ToolDef("handoff_payment", "Hand the payment step to the user: the payment page is shown to them, UPI/wallet "
            "choices open their payment app. Returns the outcome (completed/cancelled/failed/unknown).",
            _obj({"app_id": _S, "amount": {"type": "string", "description": "e.g. '₹349'"}, "note": _S}),
            waits_for_user=True),
    ToolDef("schedule_reminder", "Schedule a local notification on the phone (works with the screen off).",
            _obj({"title": _S, "body": _S,
                  "at": {"type": "string", "description": "ISO-8601 local time, e.g. 2026-11-02T18:30:00"},
                  "in_minutes": {"type": "number", "description": "alternative to `at`"}}, ("title",))),
)}
SERVER_TOOLS = {n for n, t in TOOLS.items() if t.where == "server"}


def tool_specs(device_tools: list[str] | None) -> list[dict]:
    allowed = set(device_tools or [])
    return [t.spec() for t in TOOLS.values() if t.where == "server" or t.name in allowed]


# ------------------------------------------------------------------------------------------------------ runs
@dataclass
class RunRequest:
    org_id: str
    user_id: str
    user_name: str
    timezone: str | None
    region: str | None
    session_id: str | None
    conversation_id: str
    user_message_id: str
    text: str
    images: list[dict] = field(default_factory=list)  # [{"mime", "data"}] (base64) — current turn only
    device_tools: list[str] = field(default_factory=list)
    device_state: dict = field(default_factory=dict)  # e.g. {"browser": {"app_id", "url"}, "platform": "android"}
    connections: dict[str, str] = field(default_factory=dict)  # app_id -> status


@dataclass
class Run:
    id: str
    user_id: str
    conversation_id: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=5000))
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    pending: dict[str, asyncio.Future] = field(default_factory=dict)
    task: asyncio.Task | None = None
    started: float = field(default_factory=time.time)
    confirmed_at: float | None = None  # last "yes" on the phone; one confirmation covers one irreversible step

    async def emit(self, event: str, data: dict) -> None:
        try:
            self.queue.put_nowait({"event": event, "data": data})
        except asyncio.QueueFull:
            log.warning("run %s event queue full; dropping %s", self.id, event)


class RunRegistry:
    def __init__(self) -> None:
        self.runs: dict[str, Run] = {}
        self.by_conversation: dict[str, str] = {}

    def create(self, user_id: str, conversation_id: str) -> Run:
        previous = self.by_conversation.get(conversation_id)
        if previous and previous in self.runs:  # a new message interrupts the running turn (FR-8.3)
            self.runs[previous].stop.set()
        run = Run(id=new_id(), user_id=user_id, conversation_id=conversation_id)
        self.runs[run.id] = run
        self.by_conversation[conversation_id] = run.id
        return run

    def get(self, run_id: str, user_id: str) -> Run | None:
        run = self.runs.get(run_id)
        return run if run is not None and run.user_id == user_id else None

    def active_for(self, conversation_id: str) -> Run | None:
        rid = self.by_conversation.get(conversation_id)
        return self.runs.get(rid) if rid else None

    def deliver(self, run_id: str, user_id: str, call_id: str, result: Any) -> bool:
        run = self.get(run_id, user_id)
        fut = run.pending.get(call_id) if run else None
        if fut is None or fut.done():
            return False
        fut.set_result(result)
        return True

    def cancel(self, run_id: str, user_id: str) -> bool:
        run = self.get(run_id, user_id)
        if run is None:
            return False
        run.stop.set()
        return True

    def finish(self, run: Run) -> None:
        self.runs.pop(run.id, None)
        if self.by_conversation.get(run.conversation_id) == run.id:
            self.by_conversation.pop(run.conversation_id, None)

    def reset(self) -> None:
        for run in self.runs.values():
            run.stop.set()
        self.runs.clear()
        self.by_conversation.clear()


registry = RunRegistry()


# --------------------------------------------------------------------------------------------- persistence
def message_out(m: PaMessage) -> dict:
    return {"id": m.id, "conversation_id": m.conversation_id, "seq": m.seq, "role": m.role, "modality": m.modality,
            "content": m.content, "attachments": m.attachments or [], "tool_calls": m.tool_calls or [],
            "tool_call_id": m.tool_call_id, "name": m.name, "run_id": m.run_id, "created_at": iso(m.created_at)}


async def save_message(conversation_id: str, *, role: str, content: str = "", modality: str = "text",
                       attachments: list | None = None, tool_calls: list | None = None, tool_call_id: str | None = None,
                       name: str | None = None, run_id: str | None = None) -> dict:
    async with session_scope() as db:
        conv = await db.get(PaConversation, conversation_id, with_for_update=True)
        if conv is None:
            raise LookupError("conversation not found")
        seq = (await db.execute(sa.select(sa.func.coalesce(sa.func.max(PaMessage.seq), 0))
                                .where(PaMessage.conversation_id == conversation_id))).scalar_one() + 1
        m = PaMessage(conversation_id=conversation_id, seq=seq, role=role, modality=modality, content=content or "",
                      attachments=attachments or [], tool_calls=tool_calls or [], tool_call_id=tool_call_id, name=name,
                      run_id=run_id)
        db.add(m)
        if role in ("user", "assistant") and (content or "").strip():
            conv.message_count = (conv.message_count or 0) + 1
        conv.last_message_at = utcnow()
        await db.flush()
        return message_out(m)


# ------------------------------------------------------------------------------------------------- prompt
def _local_now(tz: str | None) -> tuple[str, str]:
    try:
        zone = ZoneInfo(tz) if tz else None
    except Exception:  # noqa: BLE001
        zone = None
    now = datetime.now(zone) if zone else utcnow()
    return now.strftime("%A %d %B %Y, %H:%M"), tz or "UTC"


def _apps_block(region: str | None, connections: dict[str, str]) -> str:
    if not region:
        return "(region not chosen yet — ask the user to pick one in Settings)"
    lines = []
    for app in catalog.region_catalog(region)["apps"]:
        status = connections.get(app["id"])
        if not status:
            continue
        links = ", ".join(sorted((app.get("handoff") or {}).get("links", {}))) or "-"
        lines.append(f"- {app['id']}: {app['name']} ({app['kind']}) · mode {app['integration']['mode']} · "
                     f"web support {app['confidence']} · links: {links}"
                     + (" · NEEDS SIGN-IN" if status == "reauth_required" else ""))
    if not lines:
        return "(none connected — suggest connecting apps from the Apps tab; list_apps shows what's available)"
    return "\n".join(lines)


async def _toc_block(user_id: str) -> str:
    try:
        chapters = await palace().toc(user_id=user_id, limit=12)
    except Exception:  # noqa: BLE001
        log.exception("memory toc unavailable")
        return "(memory unavailable right now)"
    if not chapters:
        return "(nothing yet)"
    return "\n".join(f"- [{c['id']}] {(c['created_at'] or '')[:10]} · {c['heading']}" for c in chapters)


def _device_block(req: RunRequest) -> str:
    if not req.device_tools:
        return ("\n## Device\nThis client can't run device tools (no agent browser); answer from memory and "
                "explain what you would do.")
    browser = (req.device_state or {}).get("browser") or {}
    if browser.get("app_id"):
        return f"\n## Device\nAgent browser currently on {browser.get('app_id')} ({browser.get('host') or ''})."
    return ""


async def build_messages(req: RunRequest) -> list[dict]:
    region_info = catalog.region_catalog(req.region) if req.region else {}
    now, tz = _local_now(req.timezone)
    system = SYSTEM_PROMPT.format(
        user_name=req.user_name or "the user", now=now, tz=tz, region=req.region or "-",
        region_name=region_info.get("name", "not set"), currency=region_info.get("currency") or "-",
        apps=_apps_block(req.region, req.connections), toc=await _toc_block(req.user_id), card_prompt=CARD_PROMPT,
        services=await services.prompt_block(req.user_id, req.region), device=_device_block(req))
    async with session_scope() as db:
        rows = (await db.execute(
            sa.select(PaMessage).where(PaMessage.conversation_id == req.conversation_id,
                                       PaMessage.role.in_(("user", "assistant")), PaMessage.id != req.user_message_id)
            .order_by(PaMessage.seq.desc()).limit(HISTORY_MESSAGES))).scalars().all()
    history = []
    for m in reversed(rows):
        text = m.content or ""
        if m.role == "user" and m.attachments:
            text = (text + "\n" if text else "") + f"[{len(m.attachments)} image(s) attached earlier]"
        if text.strip():
            if history and history[-1]["role"] == m.role:
                history[-1]["content"] += "\n\n" + text
            else:
                history.append({"role": m.role, "content": text})
    if history and history[0]["role"] == "assistant":
        history.insert(0, {"role": "user", "content": "(earlier conversation)"})
    user_content: Any = req.text or "(no text)"
    if req.images:
        user_content = [{"type": "text", "text": req.text or "What's in this image?"}] + [
            {"type": "image_url", "image_url": {"url": f"data:{img['mime']};base64,{img['data']}"}}
            for img in req.images]
    if history and history[-1]["role"] == "user":  # an unanswered message (interrupted turn): keep roles alternating
        history.append({"role": "assistant", "content": "(interrupted)"})
    return [{"role": "system", "content": system}, *history, {"role": "user", "content": user_content}]


# --------------------------------------------------------------------------------------------- tools
def _clip(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= RESULT_CHARS else text[:RESULT_CHARS] + f"\n…[truncated {len(text) - RESULT_CHARS} chars]"


async def run_server_tool(req: RunRequest, name: str, args: dict) -> dict:
    p = palace()
    if name == "recall_memory":
        query = str(args.get("query") or "").strip()
        if not query:
            return {"error": "query is required"}
        hits = await p.recall(user_id=req.user_id, query=query, since=window(args.get("days_back")), limit=8)
        return {"query": query, "matches": hits} if hits else {"query": query, "matches": [],
                                                               "note": "Nothing in memory matches."}
    if name == "read_chapter":
        ch = await p.chapter(user_id=req.user_id, chapter_id=str(args.get("chapter_id") or ""))
        return ch or {"error": "No such chapter."}
    if name == "remember":
        fact, kinds = redact(str(args.get("fact") or "").strip())
        if not fact:
            return {"error": "fact is required"}
        if kinds:
            return {"error": "That contains sensitive data (codes, passwords or card details) — not stored."}
        node = await p.remember(user_id=req.user_id, content=fact, entity_type=str(args.get("entity_type") or "fact"),
                                subjects=[str(s) for s in (args.get("subjects") or [])][:8])
        return {"saved": True, "node": node}
    if name == "list_service_tools":
        return await services.describe_tools(req.user_id, str(args.get("service") or ""))
    if name == "list_apps":
        if not req.region:
            return {"error": "The user hasn't chosen a region yet."}
        apps = catalog.region_catalog(req.region)["apps"]
        return {"region": req.region, "apps": [
            {"id": a["id"], "name": a["name"], "kind": a["kind"], "category": a["category"],
             "connected": a["id"] in req.connections, "status": req.connections.get(a["id"]),
             "mode": a["integration"]["mode"], "confidence": a["confidence"], "notes": a.get("notes", "")[:200],
             "links": {k: {"params": v.get("params", {}), "verified": v.get("verified", False)}
                       for k, v in ((a.get("handoff") or {}).get("links") or {}).items()}}
            for a in apps]}
    return {"error": f"unknown server tool {name}"}


async def run_device_tool(run: Run, call_id: str, name: str, args: dict) -> dict:
    tool = TOOLS[name]
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    run.pending[call_id] = fut
    await run.emit("tool_call", {"id": call_id, "name": name, "args": scrub(args), "where": "device",
                                 "waits_for_user": tool.waits_for_user})
    timeout = settings.pa_user_tool_timeout_seconds if tool.waits_for_user else settings.pa_client_tool_timeout_seconds
    stopper = asyncio.create_task(run.stop.wait())
    try:
        done, _ = await asyncio.wait({fut, stopper}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopper.cancel()
        run.pending.pop(call_id, None)
    if fut in done:
        result = fut.result()
    elif run.stop.is_set():
        result = {"error": "Cancelled — the user interrupted this turn."}
    else:
        result = {"error": f"The phone did not finish {name} within {int(timeout)} s."}
    if not isinstance(result, dict):
        result = {"result": result}
    return scrub(result)


def _summarise_result(name: str, result: dict) -> str:
    if result.get("error"):
        return f"error: {str(result['error'])[:160]}"
    if result.get("locked"):
        return "locked — waiting for the user to sign in"
    if result.get("payment_handoff") or name == "handoff_payment":
        return f"payment {result.get('outcome') or 'handed to the user'}"
    if name == "confirm_action":
        return "confirmed" if result.get("confirmed") else "declined"
    if name == "call_service":
        return "declined by you" if result.get("declined") else f"{result.get('tool')} done"
    if name == "list_service_tools":
        return f"{len(result.get('tools') or [])} tools"
    if name == "open_payment_link":
        return f"payment {result.get('outcome') or 'opened'}"
    if "title" in result or "url" in result:
        return f"{result.get('title') or ''} {result.get('host') or ''}".strip()[:160] or "ok"
    if name == "recall_memory":
        return f"{len(result.get('matches') or [])} memories"
    return "ok"


async def _call_service(run: Run, req: RunRequest, call_id: str, args: dict) -> dict:
    """Official-service tool call. Irreversible steps need a "yes" on the phone: the agent's own confirm_action from
    the last 3 minutes counts, otherwise the server asks the user itself — the model can't skip it."""
    arguments = args.get("arguments") or {}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {"error": "arguments must be a JSON object"}
    if not isinstance(arguments, dict):
        return {"error": "arguments must be a JSON object"}

    async def confirm(summary: str, app_id: str) -> bool:
        res = await run_device_tool(run, f"{call_id}-confirm", "confirm_action", {"summary": summary, "app_id": app_id})
        return res.get("confirmed") is True

    recent = run.confirmed_at is not None and time.time() - run.confirmed_at < 180
    result = await services.call_tool(
        req.user_id, str(args.get("service") or ""), str(args.get("tool") or ""), arguments,
        confirm=confirm if "confirm_action" in req.device_tools else None, recently_confirmed=recent)
    if result.get("irreversible") and not result.get("declined"):
        run.confirmed_at = None  # used up by this step
    return result


async def run_tool(run: Run, req: RunRequest, call_id: str, name: str, args: dict) -> dict:
    tool = TOOLS.get(name)
    if tool is None or (tool.where == "device" and name not in req.device_tools):
        result = {"error": f"Tool {name} is not available on this device."}
    elif tool.where == "server":
        await run.emit("tool_call", {"id": call_id, "name": name, "args": scrub(args), "where": "server",
                                     "waits_for_user": False})
        try:
            if name == "call_service":
                result = await _call_service(run, req, call_id, args)
            else:
                result = await run_server_tool(req, name, args)
        except services.ServiceError as e:
            result = {"error": str(e)}
            if isinstance(e, services.ReauthRequired):
                result["reauth_required"] = True
        except Exception as e:  # noqa: BLE001
            log.exception("server tool %s failed", name)
            result = {"error": f"{name} failed: {e.__class__.__name__}"}
    else:
        result = await run_device_tool(run, call_id, name, args)
        if name == "confirm_action" and result.get("confirmed") is True:
            run.confirmed_at = time.time()
    if result.get("locked"):
        app_id = result.get("app_id") or args.get("app_id")
        await run.emit("lock.required", {"app_id": app_id, "event_id": result.get("lock_event_id"),
                                         "host": result.get("host")})
        result = {"locked": True, "app_id": app_id, "message": (
            "Credential Lock: this app needs the user to sign in. A sign-in screen you cannot see is open for them. "
            "Do not retry or try to sign in; tell the user and continue after they say they're signed in.")}
    if result.get("payment_handoff"):
        await run.emit("payment.handoff", {"app_id": result.get("app_id") or args.get("app_id"),
                                           "flow_id": result.get("flow_id")})
    await run.emit("tool_result", {"id": call_id, "name": name, "ok": not result.get("error"),
                                   "summary": _summarise_result(name, result)})
    return result


# --------------------------------------------------------------------------------------------- the loop
def _without_images(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        if isinstance(m.get("content"), list):
            text = " ".join(p.get("text", "") for p in m["content"] if p.get("type") == "text")
            m = {**m, "content": text + "\n[The user attached an image, but this model can't see images.]"}
        out.append(m)
    return out


async def execute_run(run: Run, req: RunRequest) -> None:
    try:
        await run.emit("run.started", {"run_id": run.id, "conversation_id": req.conversation_id,
                                       "user_message_id": req.user_message_id})
        async with session_scope() as db:
            llm = await get_llm(db, req.org_id, purpose="agent")
        messages = await build_messages(req)
        tools = tool_specs(req.device_tools)
        for step in range(MAX_STEPS):
            if run.stop.is_set():
                break

            async def on_delta(piece: str) -> None:
                await run.emit("token", {"text": piece})

            try:
                result = await llm.stream(messages, on_delta=on_delta, tools=tools, stop_event=run.stop)
            except LLMError as e:
                if step == 0 and req.images and e.status in (400, 422):
                    messages = _without_images(messages)
                    result = await llm.stream(messages, on_delta=on_delta, tools=tools, stop_event=run.stop)
                else:
                    raise
            text = (result.content or "").strip()
            if not result.tool_calls or run.stop.is_set():
                if text:
                    saved = await save_message(req.conversation_id, role="assistant", content=text, run_id=run.id)
                    await run.emit("message", saved)
                break
            calls = [{"id": c.id, "name": c.name, "arguments": scrub(c.arguments)} for c in result.tool_calls]
            saved = await save_message(req.conversation_id, role="assistant", content=text, tool_calls=calls,
                                       run_id=run.id)
            if text:
                await run.emit("message", saved)
            messages.append(result.assistant_message())
            for c in result.tool_calls:
                out = await run_tool(run, req, c.id, c.name, c.arguments or {})
                clipped = _clip(out)
                await save_message(req.conversation_id, role="tool", content=clipped, tool_call_id=c.id, name=c.name,
                                   run_id=run.id)
                messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name, "content": clipped})
                if run.stop.is_set():
                    break
        else:
            note = "I've taken quite a few steps on this — tell me if you want me to keep going."
            saved = await save_message(req.conversation_id, role="assistant", content=note, run_id=run.id)
            await run.emit("message", saved)
        await run.emit("run.completed", {"run_id": run.id, "stopped": run.stop.is_set()})
        asyncio.create_task(maybe_chapterize(req.conversation_id, req.org_id), name=f"pa-chapter-{run.id}")
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("personal agent run %s failed", run.id)
        msg = str(e) if isinstance(e, LLMError) else f"{e.__class__.__name__}: the agent hit an error."
        await run.emit("error", {"run_id": run.id, "message": msg[:500]})
    finally:
        registry.finish(run)
        await run.queue.put(None)


def start_run(req: RunRequest, prelude: list[tuple[str, dict]] | None = None) -> Run:
    """Start a run; `prelude` events (the saved user message, notices) are queued before anything the run emits."""
    run = registry.create(req.user_id, req.conversation_id)
    for event, data in prelude or []:
        run.queue.put_nowait({"event": event, "data": data})
    run.task = asyncio.create_task(execute_run(run, req), name=f"pa-run-{run.id}")
    return run


# ------------------------------------------------------------------------------------- memory chapters
_chapter_locks: dict[str, asyncio.Lock] = {}


async def maybe_chapterize(conversation_id: str, org_id: str, *, force: bool = False) -> dict | None:
    if len(_chapter_locks) > 1000:
        for cid in [c for c, lk in _chapter_locks.items() if not lk.locked()]:
            _chapter_locks.pop(cid, None)
    async with _chapter_locks.setdefault(conversation_id, asyncio.Lock()):
        try:
            return await _chapterize(conversation_id, org_id, force=force)
        except Exception:  # noqa: BLE001
            log.exception("chaptering conversation %s failed", conversation_id)
            return None


async def _chapterize(conversation_id: str, org_id: str, *, force: bool) -> dict | None:
    async with session_scope() as db:
        conv = await db.get(PaConversation, conversation_id)
        if conv is None:
            return None
        rows = (await db.execute(
            sa.select(PaMessage).where(PaMessage.conversation_id == conversation_id,
                                       PaMessage.seq > conv.chaptered_until,
                                       PaMessage.role.in_(("user", "assistant")))
            .order_by(PaMessage.seq))).scalars().all()
        rows = [m for m in rows if (m.content or "").strip()]
        if len(rows) < (2 if force else CHAPTER_EVERY):
            return None
        last_seq = rows[-1].seq
        user_id, title, session_id, started = conv.user_id, conv.title, conv.session_id, rows[0].created_at
        transcript = "\n".join(f"{m.role.upper()} ({iso(m.created_at)[:16]}): {redact(m.content)[0][:1500]}"
                               for m in rows)[-14000:]
        llm = await get_llm(db, org_id, purpose="utility")
    data = await llm.json([{"role": "system", "content": CHAPTER_PROMPT},
                           {"role": "user", "content": f"Conversation: {title}\n\n{transcript}"}], CHAPTER_SCHEMA)
    data = data if isinstance(data, dict) else {}
    first_user = next((m.content for m in rows if m.role == "user"), "Conversation")
    heading = (str(data.get("heading") or "").strip() or first_user.strip().split("\n")[0])[:120]
    summary = str(data.get("summary") or "").strip()[:1000]
    facts = []
    for f in data.get("facts") or []:
        if isinstance(f, dict) and str(f.get("content") or "").strip():
            content, kinds = redact(str(f["content"]))
            if not kinds:
                facts.append({**f, "content": content})
    chapter = await palace().add_chapter(user_id=user_id, conversation_id=conversation_id, conversation_title=title,
                                         session_id=session_id, heading=heading, summary=summary, facts=facts,
                                         started_at=started)
    async with session_scope() as db:
        conv = await db.get(PaConversation, conversation_id)
        if conv is not None:
            conv.chaptered_until = max(conv.chaptered_until or 0, last_seq)
            if conv.title in ("", "New conversation"):
                conv.title = heading[:200]
    return chapter


def decode_images(raw: list[dict]) -> list[dict]:
    """Validate base64 images from the phone (max 4, 6 MB each). Returns [{"mime", "data", "bytes"}]."""
    out = []
    for img in (raw or [])[:4]:
        mime = str(img.get("mime") or "image/jpeg").lower()
        if mime not in ("image/jpeg", "image/png", "image/webp", "image/heic", "image/gif"):
            raise ValueError(f"unsupported image type {mime}")
        data = str(img.get("data") or "")
        try:
            blob = base64.b64decode(data, validate=True)
        except Exception as e:  # noqa: BLE001
            raise ValueError("image is not valid base64") from e
        if len(blob) > 6 * 1024 * 1024:
            raise ValueError("image larger than 6 MB")
        out.append({"mime": mime, "data": data, "bytes": blob})
    return out
