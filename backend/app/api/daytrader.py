"""Day Trader desk API (simulation): the desk view, wallet, settings, holdings, Start / Stop, scan, report, and the
desk's own chat with the Day Trader agent. Contract: docs/DAY_TRADER_API.md."""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import Ctx, get_ctx, require_member
from app.models import Agent, Task
from app.services import daytrader as E
from app.tools.base import ToolError
from app.tools.builtin import _dt_data as X
from app.tools.builtin import _dt_desk as K

router = APIRouter(prefix="/api/daytrader", tags=["daytrader"])
DESK = "main"
CHAT_HISTORY = 12


def _bad(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


def _ist(ts: str | None) -> str | None:
    """An ISO timestamp as 'YYYY-MM-DD HH:MM:SS IST' for the agent, which otherwise reads UTC as local time."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts).astimezone(X.IST).strftime("%Y-%m-%d %H:%M:%S IST")
    except ValueError:
        return ts


class FundIn(BaseModel):
    amount: float


class HoldingIn(BaseModel):
    symbol: str
    quantity: float
    average_price: float | None = None


class HoldingsIn(BaseModel):
    holdings: list[HoldingIn] = Field(default_factory=list)


class StopIn(BaseModel):
    square_off: bool = True


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@router.get("/desk")
async def get_desk(ctx: Ctx = Depends(get_ctx)):
    return await E.view(ctx.org_id, DESK)


@router.post("/desk/fund")
async def fund_desk(body: FundIn, ctx: Ctx = Depends(require_member)):
    try:
        async with K.lock(ctx.org_id, DESK):
            st = K.fund(K.load(ctx.org_id, DESK), body.amount)
            K.save(ctx.org_id, DESK, st)
            K.log(ctx.org_id, DESK, X.now_ist().date().isoformat(), "info",
                  f"Wallet set to ₹{body.amount:,.2f} (simulation)")
    except ToolError as e:
        raise _bad(e) from e
    return await E.view(ctx.org_id, DESK)


@router.patch("/desk/settings")
async def patch_settings(body: dict[str, Any], ctx: Ctx = Depends(require_member)):
    try:
        async with K.lock(ctx.org_id, DESK):
            st = K.update_settings(K.load(ctx.org_id, DESK), body)
            K.save(ctx.org_id, DESK, st)
    except ToolError as e:
        raise _bad(e) from e
    return await E.view(ctx.org_id, DESK)


@router.post("/desk/holdings")
async def set_holdings(body: HoldingsIn, ctx: Ctx = Depends(require_member)):
    try:
        async with K.lock(ctx.org_id, DESK):
            st = K.set_holdings(K.load(ctx.org_id, DESK), [h.model_dump() for h in body.holdings])
            K.save(ctx.org_id, DESK, st)
    except ToolError as e:
        raise _bad(e) from e
    return await E.view(ctx.org_id, DESK)


@router.post("/desk/start")
async def start_desk(ctx: Ctx = Depends(require_member)):
    try:
        await E.start(ctx.org_id, DESK)
    except ToolError as e:
        raise _bad(e) from e
    return await E.view(ctx.org_id, DESK)


@router.post("/desk/stop")
async def stop_desk(body: StopIn | None = None, ctx: Ctx = Depends(require_member)):
    await E.stop(ctx.org_id, DESK, (body or StopIn()).square_off)
    return await E.view(ctx.org_id, DESK)


@router.post("/desk/scan")
async def scan_desk(ctx: Ctx = Depends(require_member)):
    try:
        async with K.lock(ctx.org_id, DESK):
            st = K.load(ctx.org_id, DESK)
            await E.scan(ctx.org_id, DESK, st, X.now_ist())
    except ToolError as e:
        raise _bad(e) from e
    return await E.view(ctx.org_id, DESK)


@router.post("/desk/report")
async def report_desk(ctx: Ctx = Depends(require_member)):
    async with K.lock(ctx.org_id, DESK):
        st = K.load(ctx.org_id, DESK)
        rep = await E.write_report(ctx.org_id, DESK, st, X.now_ist())
    view = await E.view(ctx.org_id, DESK)
    return {"report": next((r for r in view["reports"] if r["date"] == rep["date"]), None), "desk": view}


# ============================================================================ the desk chat
async def _settle(ctx: Ctx, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Fill in replies whose task has finished; report the live step of the rest."""
    changed = False
    for m in rows:
        if m.get("status") != "pending" or not m.get("task_id"):
            continue
        t = await ctx.db.get(Task, m["task_id"])
        if t is None:
            m.update(status="failed", content="The reply was lost (its task no longer exists).")
            changed = True
        elif t.status == "completed":
            m.update(status="done", content=t.result or "(no reply)", step=None)
            changed = True
        elif t.status in ("failed", "cancelled"):
            m.update(status="failed", content=f"I could not finish that: {t.error or t.status}.", step=None)
            changed = True
        else:
            m["step"] = t.current_step
    return rows, changed


@router.get("/chat")
async def get_chat(ctx: Ctx = Depends(get_ctx)):
    rows, changed = await _settle(ctx, K.chat(ctx.org_id, DESK))
    if changed:
        K.save_chat(ctx.org_id, DESK, rows)
    return {"messages": rows}


@router.post("/chat")
async def post_chat(body: ChatIn, ctx: Ctx = Depends(require_member)):
    agent = (await ctx.db.execute(select(Agent).where(Agent.org_id == ctx.org_id, Agent.slug == "day-trader",
                                                      Agent.enabled.is_(True)))).scalars().first()
    if agent is None:
        raise HTTPException(400, "This workspace has no enabled Day Trader agent (Agents page).")
    rows, _ = await _settle(ctx, K.chat(ctx.org_id, DESK))
    if any(m.get("status") == "pending" for m in rows):
        raise HTTPException(400, "The Day Trader is still answering your last message.")
    user_msg = {"id": uuid.uuid4().hex[:12], "role": "user", "content": body.message.strip(), "created_at": K.now_iso(),
                "status": "done", "task_id": None, "step": None}
    view = await E.view(ctx.org_id, DESK)
    snapshot = {k: view[k] for k in ("running", "wallet", "today", "positions", "holdings", "settings")}
    snapshot.update(now_ist=_ist(view["market"]["now_ist"]), started_at_ist=_ist(view["started_at"]),
                    stopped_at_ist=_ist(view["stopped_at"]))
    snapshot["focus"] = [{k: f.get(k) for k in ("rank", "symbol", "score", "status", "skip_reason", "tm")}
                         for f in view["focus"][:8]]
    snapshot["trades"] = [{**t, "entry_time": _ist(t.get("entry_time")), "exit_time": _ist(t.get("exit_time"))}
                          for t in view["trades"][:10]]
    snapshot["activity"] = [{**e, "time": _ist(e.get("time"))} for e in view["activity"][:12]]
    convo = "\n".join(f"{m['role'].upper()}: {m['content'][:1500]}" for m in rows[-CHAT_HISTORY:]
                      if m.get("status") == "done")
    instructions = (
        "You are answering in the Day Trader desk's own chat (not Ren's). Reply directly to the user in Markdown, "
        "briefly, as the Day Trader.\n\n"
        f"## Desk snapshot right now (desk \"{DESK}\")\n```json\n{json.dumps(snapshot, default=str)[:12000]}\n```\n\n"
        + (f"## Conversation so far\n{convo}\n\n" if convo else "")
        + f"## The user's new message\n{body.message.strip()}\n\n"
        "Quote figures from the snapshot or from dt_* / finance_* tool results only; times in the snapshot are IST. "
        "For Time Machine odds quote tm.p_target and tm.p_stop as the chance the target or the stop comes first "
        "(the percentages inside a verdict line are shares of the replays that hit one side). Change settings, fund, "
        "start or stop the desk, or place a paper trade only when the user asks for exactly that.")
    from app.agents.task_manager import task_manager

    snap = await task_manager.create_task(org_id=ctx.org_id, agent_id=agent.id, title=f"Desk chat: {body.message[:60]}",
                                          instructions=instructions, created_by=ctx.user_id, priority="high")
    reply = {"id": uuid.uuid4().hex[:12], "role": "assistant", "content": "", "created_at": K.now_iso(),
             "status": "pending", "task_id": snap["id"], "step": "Thinking"}
    rows += [user_msg, reply]
    K.save_chat(ctx.org_id, DESK, rows)
    return {"messages": rows}
