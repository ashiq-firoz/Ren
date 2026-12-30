"""Personal Agent API (/api/pa) — consumed by the Flutter app in /mobile. Contract: docs/PERSONAL_AGENT.md."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.api.auth import _FAILED, _check_throttle, _throttle_key
from app.core.config import settings
from app.core.db import as_utc, get_db, iso, new_id, utcnow
from app.core.deps import _bearer, user_from_token
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password
from app.core.validation import Email
from app.models import (
    Membership,
    Organization,
    PaConnection,
    PaConversation,
    PaLockEvent,
    PaMessage,
    PaPaymentEvent,
    PaProfile,
    PaSession,
    User,
)
from app.personal import catalog, services
from app.personal.agent import RunRequest, decode_images, maybe_chapterize, message_out, registry, save_message, start_run
from app.personal.guard import redact, sensitive_keys
from app.personal.memory import palace
from app.services.seed import create_org
from app.services.serialize import user_out

router = APIRouter(prefix="/api/pa", tags=["personal-agent"])

DEFAULT_SETTINGS: dict[str, Any] = {
    "background": {"enabled": False, "timers": True, "check_interval_minutes": 60, "listening": False,
                   "listening_consent_at": None, "screen_off": False},
    "notifications": {"chat": True, "memory": True, "background": True, "security": True},
    "voice": {"speak_replies": False},
}


def _merge(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in (patch or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ------------------------------------------------------------------------------------------------ context
@dataclass
class PaCtx:
    user: User
    profile: PaProfile
    session_id: str | None
    db: AsyncSession

    @property
    def user_id(self) -> str:
        return self.user.id

    @property
    def org_id(self) -> str:
        return self.profile.org_id

    @property
    def settings(self) -> dict:
        return _merge(DEFAULT_SETTINGS, self.profile.settings or {})


async def ensure_profile(db: AsyncSession, user: User, region: str | None = None) -> PaProfile:
    """Every app user has a profile bound to a workspace (for the model provider). Ren users reuse theirs."""
    prof = await db.get(PaProfile, user.id)
    if prof is not None:
        return prof
    rows = (await db.execute(
        sa.select(Membership, Organization).join(Organization, Organization.id == Membership.org_id)
        .where(Membership.user_id == user.id).order_by(Organization.created_at))).all()
    owned = [o for m, o in rows if m.role == "owner"]
    org = next((o for o in owned if o.mode == "personal"), None) or (owned[0] if owned else None) \
        or (rows[0][1] if rows else None)
    if org is None:
        org = await create_org(db, name=f"{user.name.split()[0]}'s Personal Agent", mode="personal", owner_id=user.id)
    prof = PaProfile(user_id=user.id, org_id=org.id, region=region if region in catalog.REGIONS else None,
                     settings={})
    db.add(prof)
    await db.flush()
    return prof


async def pa_ctx(
    authorization: str | None = Header(default=None),
    x_timezone: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> PaCtx:
    token = _bearer(authorization)
    user = await user_from_token(db, token)
    payload = decode_access_token(token) if token else None
    if user is None or not payload:
        raise HTTPException(401, "Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    sid = payload.get("sid")
    if sid:
        sess = await db.get(PaSession, sid)
        if sess is None or sess.status != "active" or sess.user_id != user.id:
            raise HTTPException(401, "Session ended — sign in again", headers={"WWW-Authenticate": "Bearer"})
    if x_timezone and x_timezone != user.timezone:
        from app.services.scheduler import valid_timezone

        tz = valid_timezone(x_timezone)
        if tz:
            user.timezone = tz
    now = utcnow()
    if user.last_active_at is None or (now - as_utc(user.last_active_at)).total_seconds() > 300:
        user.last_active_at = now
    profile = await ensure_profile(db, user)
    if db.new or db.dirty:
        await db.commit()  # don't hold SQLite's write lock while routes use their own transactions (memory palace)
    return PaCtx(user=user, profile=profile, session_id=sid, db=db)


async def _issue(db: AsyncSession, user: User, *, device_id: str | None, device_name: str | None) -> dict:
    refresh = secrets.token_urlsafe(48)
    sess = PaSession(user_id=user.id, device_id=(device_id or "")[:120] or None,
                     device_name=(device_name or "")[:200] or None, refresh_hash=_hash(refresh),
                     expires_at=utcnow() + timedelta(days=settings.pa_refresh_token_days))
    db.add(sess)
    await db.flush()
    return await _tokens(db, user, sess, refresh)


async def _tokens(db: AsyncSession, user: User, sess: PaSession, refresh: str) -> dict:
    prof = await ensure_profile(db, user)
    return {"access_token": create_access_token(user.id, {"sid": sess.id}, minutes=settings.pa_access_token_minutes),
            "refresh_token": refresh, "token_type": "bearer", "expires_in": settings.pa_access_token_minutes * 60,
            "session_id": sess.id, "user": user_out(user), "profile": profile_out(prof)}


def profile_out(p: PaProfile) -> dict:
    return {"region": p.region, "region_name": catalog.REGIONS.get(p.region or ""),
            "settings": _merge(DEFAULT_SETTINGS, p.settings or {}), "org_id": p.org_id}


# --------------------------------------------------------------------------------------------------- auth
class RegisterIn(BaseModel):
    email: Email
    password: str = Field(min_length=8, max_length=128)
    name: str = Field(min_length=1, max_length=200)
    region: str | None = None
    device_id: str | None = None
    device_name: str | None = None


class LoginIn(BaseModel):
    email: Email
    password: str
    device_id: str | None = None
    device_name: str | None = None


class RefreshIn(BaseModel):
    refresh_token: str


@router.post("/auth/register")
async def register(body: RegisterIn, db: AsyncSession = Depends(get_db)):
    email = body.email.lower().strip()
    if (await db.execute(sa.select(User.id).where(sa.func.lower(User.email) == email))).first():
        raise HTTPException(409, "An account with this email already exists — sign in instead")
    user = User(email=email, name=body.name.strip(), password_hash=hash_password(body.password),
                last_active_at=utcnow())
    db.add(user)
    await db.flush()
    await ensure_profile(db, user, (body.region or "").upper() or None)
    return await _issue(db, user, device_id=body.device_id, device_name=body.device_name)


@router.post("/auth/login")
async def login(body: LoginIn, request: Request, db: AsyncSession = Depends(get_db)):
    key = _throttle_key(request, body.email)
    _check_throttle(key)
    user = (await db.execute(sa.select(User).where(sa.func.lower(User.email) == body.email.lower().strip())
                             )).scalars().first()
    if user is None or not verify_password(body.password, user.password_hash):
        import time

        _FAILED[key].append(time.time())
        raise HTTPException(401, "Invalid email or password")
    _FAILED.pop(key, None)
    if not user.is_active:
        raise HTTPException(403, "Account disabled")
    user.last_active_at = utcnow()
    return await _issue(db, user, device_id=body.device_id, device_name=body.device_name)


@router.post("/auth/refresh")
async def refresh(body: RefreshIn, db: AsyncSession = Depends(get_db)):
    h = _hash(body.refresh_token)
    sess = (await db.execute(sa.select(PaSession).where(PaSession.refresh_hash == h))).scalars().first()
    if sess is None:
        reused = (await db.execute(sa.select(PaSession).where(PaSession.previous_hash == h))).scalars().first()
        if reused is not None and reused.status == "active":  # a rotated token came back: assume theft
            reused.status, reused.ended_at = "revoked", utcnow()
            await db.commit()
        raise HTTPException(401, "Session expired — sign in again")
    if sess.status != "active" or as_utc(sess.expires_at) < utcnow():
        raise HTTPException(401, "Session expired — sign in again")
    user = await db.get(User, sess.user_id)
    if user is None or not user.is_active:
        raise HTTPException(401, "Session expired — sign in again")
    new = secrets.token_urlsafe(48)
    sess.previous_hash, sess.refresh_hash = sess.refresh_hash, _hash(new)
    sess.refreshed_at = utcnow()
    sess.expires_at = utcnow() + timedelta(days=settings.pa_refresh_token_days)
    return await _tokens(db, user, sess, new)


async def _lock_all(ctx: PaCtx, event_type: str) -> list[str]:
    conns = (await ctx.db.execute(sa.select(PaConnection).where(PaConnection.user_id == ctx.user_id))).scalars().all()
    events = []
    for c in conns:
        c.status = "reauth_required"
        ev = PaLockEvent(user_id=ctx.user_id, app_id=c.app_id, event_type=event_type, details={"reason": event_type})
        ctx.db.add(ev)
        events.append(ev)
    await ctx.db.flush()
    for ev in events:
        await _graph(palace().record_lock_event(user_id=ctx.user_id, event_id=ev.id, app_id=ev.app_id,
                                                region=ctx.profile.region, event_type=event_type, resolved=False))
    return [c.app_id for c in conns]


@router.post("/auth/logout")
async def logout(ctx: PaCtx = Depends(pa_ctx)):
    """Ends this device session and runs the Credential Lock Protocol: every connected app needs the user to sign in
    again, and the phone clears its browser cookies."""
    if ctx.session_id:
        sess = await ctx.db.get(PaSession, ctx.session_id)
        if sess is not None:
            sess.status, sess.ended_at = "ended", utcnow()
    locked = await _lock_all(ctx, "logout")
    return {"ok": True, "locked_apps": locked, "clear_browser_data": True}


# --------------------------------------------------------------------------------------------- profile
class MePatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    region: str | None = None
    settings: dict | None = None


@router.get("/me")
async def me(ctx: PaCtx = Depends(pa_ctx)):
    sess = await ctx.db.get(PaSession, ctx.session_id) if ctx.session_id else None
    return {"user": user_out(ctx.user), "profile": profile_out(ctx.profile),
            "session": {"id": sess.id, "device_name": sess.device_name, "started_at": iso(sess.started_at)}
            if sess else None, "memory_store": palace().kind}


@router.patch("/me")
async def patch_me(body: MePatch, ctx: PaCtx = Depends(pa_ctx)):
    dropped: list[str] = []
    if body.name:
        ctx.user.name = body.name.strip()
    if body.region is not None:
        region = body.region.upper()
        if region not in catalog.REGIONS:
            raise HTTPException(400, f"region must be one of {', '.join(catalog.REGIONS)}")
        if region != ctx.profile.region:
            ctx.profile.region = region
            dropped = await _revalidate_connections(ctx, region)
    if body.settings is not None:
        bg = (body.settings or {}).get("background") or {}
        if bg.get("listening") and not (ctx.settings["background"].get("listening_consent_at") or bg.get("consent")):
            raise HTTPException(400, "Ambient listening needs explicit consent (send background.consent = true)")
        ctx.profile.settings = _clean_settings(_merge(ctx.profile.settings or {}, body.settings))
    await ctx.db.flush()
    return {**profile_out(ctx.profile), "dropped_connections": dropped}


def _clean_settings(s: dict) -> dict:
    bg = s.get("background") or {}
    if bg.pop("consent", None) and bg.get("listening") and not bg.get("listening_consent_at"):
        bg["listening_consent_at"] = iso(utcnow())
    if bg.get("enabled") is False:
        bg["listening"] = False
        bg["screen_off"] = False
    if "check_interval_minutes" in bg:
        bg["check_interval_minutes"] = max(15, min(int(bg["check_interval_minutes"] or 60), 24 * 60))
    s["background"] = bg
    return s


class BackgroundIn(BaseModel):
    enabled: bool
    timers: bool | None = None
    check_interval_minutes: int | None = None
    listening: bool | None = None
    screen_off: bool | None = None
    consent: bool | None = None


@router.put("/settings/background")
async def set_background(body: BackgroundIn, ctx: PaCtx = Depends(pa_ctx)):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    return await patch_me(MePatch(settings={"background": patch}), ctx)


async def _revalidate_connections(ctx: PaCtx, region: str) -> list[str]:
    ids = {a["id"] for a in catalog.region_catalog(region)["apps"]}
    dropped = []
    for c in (await ctx.db.execute(sa.select(PaConnection).where(PaConnection.user_id == ctx.user_id))).scalars():
        if c.app_id in ids:
            c.region = region
        else:
            dropped.append(c.app_id)
            await ctx.db.delete(c)
    return dropped


# --------------------------------------------------------------------------------------------- catalog
@router.get("/catalog/regions")
async def catalog_regions(ctx: PaCtx = Depends(pa_ctx)):  # noqa: ARG001
    return {"items": catalog.regions()}


@router.get("/catalog/apps")
async def catalog_apps(response: Response, region: str | None = None, if_none_match: str | None = Header(default=None),
                       ctx: PaCtx = Depends(pa_ctx)):
    code = (region or ctx.profile.region or "").upper()
    if not code:
        raise HTTPException(400, "Choose a region first")
    try:
        body = catalog.region_catalog(code)
    except catalog.CatalogError as e:
        raise HTTPException(400, str(e)) from e
    etag = f'"{body["etag"]}"'
    if if_none_match and if_none_match.strip() == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "private, max-age=300"
    return body


# ------------------------------------------------------------------------------------------ connections
class AppIn(BaseModel):
    app_id: str


def _conn_out(c: PaConnection) -> dict:
    return {"app_id": c.app_id, "region": c.region, "status": c.status, "connected_at": iso(c.connected_at),
            "last_used_at": iso(c.last_used_at)}


async def _graph(coro) -> None:
    """Mirror into the Neo4j graph when enabled; the relational rows stay the source of truth for the app."""
    try:
        await coro
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("ren.pa").exception("graph mirror failed")


@router.get("/apps/connections")
async def connections(ctx: PaCtx = Depends(pa_ctx)):
    rows = (await ctx.db.execute(sa.select(PaConnection).where(PaConnection.user_id == ctx.user_id)
                                 .order_by(PaConnection.connected_at))).scalars().all()
    return {"items": [_conn_out(c) for c in rows]}


@router.post("/apps/connect")
async def connect_app(body: AppIn, ctx: PaCtx = Depends(pa_ctx)):
    region = ctx.profile.region
    if not region:
        raise HTTPException(400, "Choose a region first")
    app = catalog.find_app(region, body.app_id)
    if app is None:
        raise HTTPException(404, f"{body.app_id} is not in the {region} catalog")
    c = (await ctx.db.execute(sa.select(PaConnection).where(PaConnection.user_id == ctx.user_id,
                                                            PaConnection.app_id == body.app_id))).scalars().first()
    if c is None:
        c = PaConnection(user_id=ctx.user_id, app_id=body.app_id, region=region)
        ctx.db.add(c)
    c.region, c.status = region, "connected"
    await ctx.db.flush()
    await _graph(palace().record_connection(user_id=ctx.user_id, session_id=ctx.session_id, app_id=app["id"],
                                            app_name=app["name"], category=app["category"], region=region,
                                            url=app["url"], connected=True))
    return {**_conn_out(c), "app": app}


@router.post("/apps/disconnect")
async def disconnect_app(body: AppIn, ctx: PaCtx = Depends(pa_ctx)):
    c = (await ctx.db.execute(sa.select(PaConnection).where(PaConnection.user_id == ctx.user_id,
                                                            PaConnection.app_id == body.app_id))).scalars().first()
    if c is None:
        raise HTTPException(404, "Not connected")
    await ctx.db.delete(c)
    app = catalog.find_app(c.region, c.app_id) or {"name": c.app_id, "category": "consumer", "url": ""}
    await _graph(palace().record_connection(user_id=ctx.user_id, session_id=ctx.session_id, app_id=c.app_id,
                                            app_name=app["name"], category=app["category"], region=c.region,
                                            url=app["url"], connected=False))
    return {"ok": True, "app_id": body.app_id, "clear_browser_data_for": app.get("domains", [])}


# ------------------------------------------------------------------------------------------ conversations
def conv_out(c: PaConversation) -> dict:
    return {"id": c.id, "title": c.title, "started_at": iso(c.started_at), "last_message_at": iso(c.last_message_at),
            "message_count": c.message_count, "active_run_id": (registry.active_for(c.id).id
                                                                if registry.active_for(c.id) else None)}


async def _own_conv(ctx: PaCtx, cid: str) -> PaConversation:
    conv = await ctx.db.get(PaConversation, cid)
    if conv is None or conv.user_id != ctx.user_id:
        raise HTTPException(404, "Conversation not found")
    return conv


class ConversationIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)


@router.get("/conversations")
async def list_conversations(limit: int = Query(50, ge=1, le=200), ctx: PaCtx = Depends(pa_ctx)):
    rows = (await ctx.db.execute(sa.select(PaConversation).where(PaConversation.user_id == ctx.user_id)
                                 .order_by(PaConversation.last_message_at.desc()).limit(limit))).scalars().all()
    return {"items": [conv_out(c) for c in rows]}


@router.post("/conversations")
async def create_conversation(body: ConversationIn, ctx: PaCtx = Depends(pa_ctx)):
    conv = PaConversation(user_id=ctx.user_id, session_id=ctx.session_id,
                          title=(body.title or "").strip() or "New conversation")
    ctx.db.add(conv)
    await ctx.db.flush()
    return conv_out(conv)


@router.patch("/conversations/{cid}")
async def rename_conversation(cid: str, body: ConversationIn, ctx: PaCtx = Depends(pa_ctx)):
    conv = await _own_conv(ctx, cid)
    if body.title and body.title.strip():
        conv.title = body.title.strip()
    return conv_out(conv)


@router.delete("/conversations/{cid}")
async def delete_conversation(cid: str, forget: bool = False, ctx: PaCtx = Depends(pa_ctx)):
    conv = await _own_conv(ctx, cid)
    run = registry.active_for(cid)
    if run is not None:
        run.stop.set()
    await ctx.db.execute(sa.delete(PaMessage).where(PaMessage.conversation_id == cid))
    await ctx.db.delete(conv)
    await ctx.db.commit()
    forgotten =await palace().delete_conversation(user_id=ctx.user_id, conversation_id=cid) if forget else 0
    return {"ok": True, "forgotten_chapters": forgotten}


@router.get("/conversations/{cid}/messages")
async def list_messages(cid: str, before_seq: int | None = None, limit: int = Query(60, ge=1, le=200),
                        include_tools: bool = False, ctx: PaCtx = Depends(pa_ctx)):
    await _own_conv(ctx, cid)
    q = sa.select(PaMessage).where(PaMessage.conversation_id == cid)
    if not include_tools:
        q = q.where(PaMessage.role.in_(("user", "assistant", "system")))
    if before_seq:
        q = q.where(PaMessage.seq < before_seq)
    rows = (await ctx.db.execute(q.order_by(PaMessage.seq.desc()).limit(limit))).scalars().all()
    return {"items": [message_out(m) for m in reversed(rows)], "has_more": len(rows) == limit}


@router.post("/conversations/{cid}/close")
async def close_conversation(cid: str, ctx: PaCtx = Depends(pa_ctx)):
    """Fold whatever hasn't been chaptered yet into the memory palace (called when the user leaves the chat)."""
    await _own_conv(ctx, cid)
    await ctx.db.commit()
    chapter = await maybe_chapterize(cid, ctx.org_id, force=True)
    return {"chapter": chapter}


class ImageIn(BaseModel):
    mime: str = "image/jpeg"
    data: str  # base64


class MessageIn(BaseModel):
    text: str = Field(default="", max_length=20000)
    modality: Literal["text", "image", "audio"] = "text"
    images: list[ImageIn] = Field(default_factory=list, max_length=4)
    device_tools: list[str] = Field(default_factory=list)
    device_state: dict = Field(default_factory=dict)


def _uploads(user_id: str) -> Path:
    d = settings.data_dir / "pa_uploads" / user_id
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.post("/conversations/{cid}/messages")
async def post_message(cid: str, body: MessageIn, request: Request, ctx: PaCtx = Depends(pa_ctx)):
    """Send a message and stream the agent's run back as Server-Sent Events.

    Events: run.started, notice, token, message, tool_call, tool_result, lock.required, payment.handoff,
    run.completed, error. Device tool calls are answered with POST /runs/{run_id}/tool-results."""
    conv = await _own_conv(ctx, cid)
    if not body.text.strip() and not body.images:
        raise HTTPException(400, "Message is empty")
    try:
        images = decode_images([i.model_dump() for i in body.images])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    text, removed = redact(body.text.strip())
    attachments = []
    for img in images:
        name = f"{new_id()}.{img['mime'].split('/')[-1].replace('jpeg', 'jpg')}"
        await asyncio.to_thread((_uploads(ctx.user_id) / name).write_bytes, img["bytes"])
        attachments.append({"type": "image", "mime": img["mime"], "name": name, "size": len(img["bytes"])})
    if conv.title == "New conversation" and text:
        conv.title = re.sub(r"\s+", " ", text)[:60]
    conns = dict((await ctx.db.execute(
        sa.select(PaConnection.app_id, PaConnection.status).where(PaConnection.user_id == ctx.user_id))).all())
    req_base = {"org_id": ctx.org_id, "user_id": ctx.user_id, "user_name": ctx.user.name,
                "timezone": ctx.user.timezone, "region": ctx.profile.region, "session_id": ctx.session_id}
    await ctx.db.commit()  # the run works in its own transactions
    user_msg = await save_message(cid, role="user", content=text, modality=body.modality if not images else "image",
                                  attachments=attachments)
    prelude = [("user_message", user_msg)]
    if removed:
        prelude.append(("notice", {"kind": "sensitive_removed", "removed": removed, "message": (
            "I removed sensitive details from your message — card numbers, codes and passwords are never stored or "
            "sent to the agent. When a payment needs a card, I'll open the secure card entry.")}))
    run = start_run(RunRequest(
        **req_base, conversation_id=cid, user_message_id=user_msg["id"], text=text,
        images=[{"mime": i["mime"], "data": i["data"]} for i in images],
        device_tools=[t for t in body.device_tools if isinstance(t, str)][:40],
        device_state=body.device_state if len(json.dumps(body.device_state, default=str)) < 4000 else {},
        connections=conns), prelude)

    async def events():
        try:
            while True:
                item = await run.queue.get()
                if item is None:
                    break
                yield {"event": item["event"], "data": json.dumps(item["data"], default=str, ensure_ascii=False)}
        except asyncio.CancelledError:
            run.stop.set()  # the phone went away mid-run
            raise

    return EventSourceResponse(events(), ping=15, headers={"Cache-Control": "no-cache, no-transform",
                                                           "X-Accel-Buffering": "no", "X-Run-Id": run.id})


@router.get("/attachments/{name}")
async def attachment(name: str, ctx: PaCtx = Depends(pa_ctx)):
    if not re.fullmatch(r"[0-9a-f-]{36}\.(jpg|png|webp|heic|gif)", name):
        raise HTTPException(404, "Not found")
    path = _uploads(ctx.user_id) / name
    if not path.is_file():
        raise HTTPException(404, "Not found")
    return FileResponse(path)


# ------------------------------------------------------------------------------------------------- runs
class ToolResultIn(BaseModel):
    call_id: str
    result: dict


@router.post("/runs/{run_id}/tool-results")
async def tool_result(run_id: str, body: ToolResultIn, ctx: PaCtx = Depends(pa_ctx)):
    if not registry.deliver(run_id, ctx.user_id, body.call_id, body.result):
        raise HTTPException(404, "No pending tool call with that id (the run may have ended)")
    return {"ok": True}


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, ctx: PaCtx = Depends(pa_ctx)):
    if not registry.cancel(run_id, ctx.user_id):
        raise HTTPException(404, "Run not found")
    return {"ok": True}


# ------------------------------------------------------------------------------------- credential lock
def _host_only(value: str | None) -> str | None:
    if not value:
        return None
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value.strip().lower()).split("/")[0].split("?")[0].split("@")[-1]
    return host.split(":")[0][:255] or None


def lock_out(e: PaLockEvent) -> dict:
    return {"id": e.id, "app_id": e.app_id, "event_type": e.event_type, "host": e.host, "details": e.details or {},
            "occurred_at": iso(e.occurred_at), "resolved_at": iso(e.resolved_at), "resolution": e.resolution}


class LockEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: str | None = None
    event_type: Literal["reauth", "blocked", "logout"] = "reauth"
    host: str | None = None
    reason: str | None = Field(default=None, max_length=200)


class ResolveIn(BaseModel):
    resolution: Literal["completed", "dismissed"] = "completed"


async def _set_conn_status(ctx: PaCtx, app_id: str | None, status: str) -> None:
    if not app_id:
        return
    c = (await ctx.db.execute(sa.select(PaConnection).where(PaConnection.user_id == ctx.user_id,
                                                            PaConnection.app_id == app_id))).scalars().first()
    if c is not None:
        c.status = status
        if status == "connected":
            c.last_used_at = utcnow()


@router.post("/lock/events")
async def create_lock_event(body: LockEventIn, ctx: PaCtx = Depends(pa_ctx)):
    """The phone reports that the agent hit a sign-in surface (and was locked out of it)."""
    ev = PaLockEvent(user_id=ctx.user_id, app_id=body.app_id, event_type=body.event_type, host=_host_only(body.host),
                     details={"reason": body.reason} if body.reason else {})
    ctx.db.add(ev)
    if body.event_type in ("reauth", "logout"):
        await _set_conn_status(ctx, body.app_id, "reauth_required")
    await ctx.db.flush()
    await _graph(palace().record_lock_event(user_id=ctx.user_id, event_id=ev.id, app_id=ev.app_id,
                                            region=ctx.profile.region, event_type=ev.event_type, resolved=False))
    return lock_out(ev)


@router.post("/lock/reauth")
async def request_reauth(body: AppIn, ctx: PaCtx = Depends(pa_ctx)):
    """System-owned re-auth: records the lock and tells the phone which page to show the user (never the agent)."""
    app = catalog.find_app(ctx.profile.region or "", body.app_id) if ctx.profile.region else None
    if app is None:
        raise HTTPException(404, "Unknown app for your region")
    ev = await create_lock_event(LockEventIn(app_id=body.app_id, event_type="reauth", host=app["url"],
                                             reason="reauth requested"), ctx)
    return {"event": ev, "reauth_url": app["url"], "mode": app["integration"]["mode"]}


@router.post("/lock/events/{event_id}/resolve")
async def resolve_lock_event(event_id: str, body: ResolveIn, ctx: PaCtx = Depends(pa_ctx)):
    ev = await ctx.db.get(PaLockEvent, event_id)
    if ev is None or ev.user_id != ctx.user_id:
        raise HTTPException(404, "Lock event not found")
    if ev.resolved_at is None:
        ev.resolved_at, ev.resolution = utcnow(), body.resolution
        if body.resolution == "completed":
            await _set_conn_status(ctx, ev.app_id, "connected")
        await _graph(palace().record_lock_event(user_id=ctx.user_id, event_id=ev.id, app_id=ev.app_id,
                                                region=ctx.profile.region, event_type=ev.event_type, resolved=True))
    return lock_out(ev)


@router.get("/lock/events")
async def list_lock_events(open_only: bool = False, limit: int = Query(50, ge=1, le=200),
                           ctx: PaCtx = Depends(pa_ctx)):
    q = sa.select(PaLockEvent).where(PaLockEvent.user_id == ctx.user_id)
    if open_only:
        q = q.where(PaLockEvent.resolved_at.is_(None))
    rows = (await ctx.db.execute(q.order_by(PaLockEvent.occurred_at.desc()).limit(limit))).scalars().all()
    return {"items": [lock_out(e) for e in rows]}


# ---------------------------------------------------------------------------------------------- payments
class PaymentEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")  # P-16: no room for credential fields
    app_id: str | None = None
    method: Literal["upi", "wallet", "card", "other"]
    status: Literal["initiated", "completed", "cancelled", "failed"]
    flow_id: str | None = Field(default=None, max_length=36)
    target: str | None = Field(default=None, max_length=80)


@router.post("/payments/events")
async def payment_event(body: PaymentEventIn, ctx: PaCtx = Depends(pa_ctx)):
    target = body.target or ""
    if sensitive_keys(body.model_dump()) or redact(target)[1] or re.search(r"@|\d{6,}", target):
        raise HTTPException(422, "Payment events carry the outcome only — no account, card or UPI identifiers")
    ev = PaPaymentEvent(user_id=ctx.user_id, app_id=body.app_id, method=body.method, status=body.status,
                        flow_id=body.flow_id or new_id(), target=_host_only(target) if "." in target else target or None)
    ctx.db.add(ev)
    await ctx.db.flush()
    return {"id": ev.id, "flow_id": ev.flow_id, "app_id": ev.app_id, "method": ev.method, "status": ev.status,
            "target": ev.target, "occurred_at": iso(ev.occurred_at)}


@router.get("/payments/events")
async def list_payment_events(limit: int = Query(50, ge=1, le=200), ctx: PaCtx = Depends(pa_ctx)):
    rows = (await ctx.db.execute(sa.select(PaPaymentEvent).where(PaPaymentEvent.user_id == ctx.user_id)
                                 .order_by(PaPaymentEvent.occurred_at.desc()).limit(limit))).scalars().all()
    return {"items": [{"id": e.id, "flow_id": e.flow_id, "app_id": e.app_id, "method": e.method, "status": e.status,
                       "target": e.target, "occurred_at": iso(e.occurred_at)} for e in rows]}


# ------------------------------------------------------------------------------------------------ memory
class RecallIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    from_: datetime | None = Field(default=None, alias="from")
    to: datetime | None = None
    days_back: float | None = None
    limit: int = Field(default=10, ge=1, le=50)


class NodePatch(BaseModel):
    content: str | None = Field(default=None, max_length=1000)
    subjects: list[str] | None = None


class RememberIn(BaseModel):
    content: str = Field(min_length=1, max_length=1000)
    subjects: list[str] = Field(default_factory=list)
    entity_type: str = "fact"


@router.get("/memory/chapters")
async def memory_chapters(conversation_id: str | None = None, limit: int = Query(100, ge=1, le=500),
                          ctx: PaCtx = Depends(pa_ctx)):
    return {"items": await palace().toc(user_id=ctx.user_id, conversation_id=conversation_id, limit=limit),
            "store": palace().kind}


@router.get("/memory/chapters/{chapter_id}")
async def memory_chapter(chapter_id: str, ctx: PaCtx = Depends(pa_ctx)):
    ch = await palace().chapter(user_id=ctx.user_id, chapter_id=chapter_id)
    if ch is None:
        raise HTTPException(404, "Chapter not found")
    return ch


@router.delete("/memory/chapters/{chapter_id}")
async def delete_memory_chapter(chapter_id: str, ctx: PaCtx = Depends(pa_ctx)):
    if not await palace().delete_chapter(user_id=ctx.user_id, chapter_id=chapter_id):
        raise HTTPException(404, "Chapter not found")
    return {"ok": True}


@router.patch("/memory/nodes/{node_id}")
async def patch_memory_node(node_id: str, body: NodePatch, ctx: PaCtx = Depends(pa_ctx)):
    if body.content is not None and redact(body.content)[1]:
        raise HTTPException(422, "Memory can't hold codes, passwords or card details")
    node = await palace().update_node(user_id=ctx.user_id, node_id=node_id, content=body.content,
                                      subjects=body.subjects)
    if node is None:
        raise HTTPException(404, "Memory not found")
    return node


@router.delete("/memory/nodes/{node_id}")
async def delete_memory_node(node_id: str, ctx: PaCtx = Depends(pa_ctx)):
    if not await palace().delete_node(user_id=ctx.user_id, node_id=node_id):
        raise HTTPException(404, "Memory not found")
    return {"ok": True}


@router.post("/memory/recall")
async def memory_recall(body: RecallIn, ctx: PaCtx = Depends(pa_ctx)):
    since = body.from_ or (utcnow() - timedelta(days=body.days_back) if body.days_back else None)
    hits = await palace().recall(user_id=ctx.user_id, query=body.query, since=as_utc(since), until=as_utc(body.to),
                                 limit=body.limit)
    return {"items": hits}


@router.post("/memory/remember")
async def memory_remember(body: RememberIn, ctx: PaCtx = Depends(pa_ctx)):
    if redact(body.content)[1]:
        raise HTTPException(422, "Memory can't hold codes, passwords or card details")
    return await palace().remember(user_id=ctx.user_id, content=body.content.strip(), entity_type=body.entity_type,
                                   subjects=body.subjects)


@router.get("/memory/export")
async def memory_export(ctx: PaCtx = Depends(pa_ctx)):
    return await palace().export(user_id=ctx.user_id)


@router.delete("/memory")
async def memory_wipe(confirm: bool = False, ctx: PaCtx = Depends(pa_ctx)):
    if not confirm:
        raise HTTPException(400, "Pass confirm=true to forget everything")
    return {"ok": True, "deleted_chapters": await palace().wipe(user_id=ctx.user_id)}


# ------------------------------------------------------------------------------- official agent APIs (MCP)
class OAuthCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=2000)
    state: str = Field(min_length=1, max_length=200)


@router.get("/services")
async def list_services(ctx: PaCtx = Depends(pa_ctx)):
    """Official agent APIs for the user's region (Swiggy MCP, …) and whether the user connected them."""
    return {"items": await services.overview(ctx.user_id, ctx.profile.region),
            "redirect": {"mode": settings.pa_oauth_redirect, "uri": services.redirect_uri()}}


@router.post("/services/{provider}/authorize")
async def authorize_service(provider: str, ctx: PaCtx = Depends(pa_ctx)):
    """Start sign-in. The phone opens `authorize_url` in its system browser (never the agent browser); in loopback
    mode it also listens on http://localhost:<loopback_port>/callback and relays the code to /callback below."""
    try:
        return await services.start_authorization(ctx.user_id, provider)
    except services.ServiceError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/services/{provider}/callback")
async def service_callback(provider: str, body: OAuthCodeIn, ctx: PaCtx = Depends(pa_ctx)):
    try:
        out = await services.complete_authorization(body.state, body.code, user_id=ctx.user_id)
    except services.ServiceError as e:
        raise HTTPException(400, str(e)) from e
    if out["provider"] != provider:
        raise HTTPException(400, "Sign-in was for a different service")
    return {"provider": provider, "status": "connected"}


@router.get("/oauth/callback", include_in_schema=False)
async def oauth_browser_callback(state: str = "", code: str = "", error: str = "", error_description: str = ""):
    """Server redirect mode: the provider sends the browser here. The `state` binds the code to the user."""
    import html

    from fastapi.responses import HTMLResponse

    def page(title: str, text: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(status_code=status, content=(
            "<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><body style='font-family:system-ui;padding:32px;background:#efe7da;"
            f"color:#0f2d24'><h2>{html.escape(title)}</h2><p>{html.escape(text)}</p></body>"))

    if error:
        return page("Not connected", f"The service said: {error_description or error}. Go back to the app.", 400)
    try:
        out = await services.complete_authorization(state, code)
    except services.ServiceError as e:
        return page("Not connected", str(e), 400)
    name = services.service(out["provider"])["name"]
    return page(f"{name} connected", "You can close this page and go back to Personal Agent.")


@router.delete("/services/{provider}")
async def disconnect_service(provider: str, ctx: PaCtx = Depends(pa_ctx)):
    if not await services.disconnect(ctx.user_id, provider):
        raise HTTPException(404, "Not connected")
    return {"ok": True}


@router.get("/services/{server_id}/tools")
async def service_tools(server_id: str, ctx: PaCtx = Depends(pa_ctx)):
    try:
        return await services.describe_tools(ctx.user_id, server_id)
    except services.ServiceError as e:
        raise HTTPException(400, str(e)) from e


# -------------------------------------------------------------------------------------------- background
class TickIn(BaseModel):
    timer_id: str | None = None


@router.post("/background/tick")
async def background_tick(body: TickIn, ctx: PaCtx = Depends(pa_ctx)):  # noqa: ARG001
    """Called by the phone's periodic background task: folds idle conversations into memory and returns anything
    worth a notification."""
    s = ctx.settings
    if not s["background"]["enabled"]:
        return {"notifications": [], "next_check_minutes": None, "enabled": False}
    idle_before = utcnow() - timedelta(minutes=30)
    idle = (await ctx.db.execute(sa.select(PaConversation.id).where(
        PaConversation.user_id == ctx.user_id, PaConversation.last_message_at < idle_before,
        PaConversation.message_count > 0).order_by(PaConversation.last_message_at.desc()).limit(5))).scalars().all()
    open_locks = (await ctx.db.execute(sa.select(PaLockEvent).where(
        PaLockEvent.user_id == ctx.user_id, PaLockEvent.resolved_at.is_(None),
        PaLockEvent.event_type == "reauth"))).scalars().all()
    await ctx.db.commit()
    folded = 0
    for cid in idle:
        if await maybe_chapterize(cid, ctx.org_id, force=True):
            folded += 1
    notes = []
    if open_locks and s["notifications"]["security"]:
        apps = sorted({e.app_id for e in open_locks if e.app_id})
        notes.append({"type": "security", "title": "Sign-in needed",
                      "body": f"{', '.join(apps) or 'An app'} needs you to sign in again before I can use it."})
    if folded and s["notifications"]["memory"]:
        notes.append({"type": "memory", "title": "Memory updated",
                      "body": f"I filed {folded} conversation{'s' if folded > 1 else ''} into your memory palace."})
    return {"notifications": notes, "next_check_minutes": s["background"]["check_interval_minutes"], "enabled": True}
