"""Official agent APIs for the personal agent — today Swiggy's MCP servers (Food, Instamart, Dineout).

Auth follows the MCP / OAuth 2.1 pattern the providers document: authorization-server metadata (RFC 8414), dynamic
client registration (RFC 7591), authorization code + PKCE S256, rotating refresh tokens. The user signs in to the
provider in the phone's system browser — never in the agent browser — and the server keeps the PKCE verifier and the
tokens (encrypted). The agent only ever calls tools; it never sees a token, password or OTP.

Guards on every call:
  • irreversible tools (place an order, checkout, book, cancel, change addresses) need the user's tap on the phone;
  • payment methods are limited to ones where the user pays outside the agent (UPI in their own app, cash) — wallet
    debits (e.g. Swiggy Money) are refused (spec P-1, P-14);
  • results are scrubbed of card/OTP-like data and trimmed before they reach the model.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import time
from datetime import timedelta
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
import httpx2  # the MCP SDK's HTTP client
import sqlalchemy as sa

from app.core.config import VERSION, settings
from app.core.db import as_utc, iso, session_scope, utcnow
from app.core.security import decrypt_secret, encrypt_secret
from app.models import PaLockEvent, PaOAuthClient, PaOAuthState, PaServiceLink
from app.personal import catalog
from app.personal.guard import redact, scrub, sensitive_keys

log = logging.getLogger("ren.pa.services")

STATE_TTL = timedelta(minutes=10)
TOOLS_TTL = 600.0
RESULT_CHARS = 9000
_DEFAULT_IRREVERSIBLE = re.compile(r"^(place_|checkout|book_|cancel_|delete_|create_order|make_payment|pay_)")
_UI_KEYS = re.compile(r"^(widget|widgets|ui|html|render|card_ui|template)$", re.I)


class ServiceError(Exception):
    """Expected failure with a message the agent/user can act on."""


class ReauthRequired(ServiceError):
    pass


# ------------------------------------------------------------------------------------------------ config
def enabled_ids() -> set[str]:
    return {s.strip().lower() for s in (settings.pa_enabled_services or "").split(",") if s.strip()}


def _overrides() -> dict[str, str]:
    out = {}
    for part in (settings.pa_service_base_overrides or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip().lower()] = v.strip().rstrip("/")
    return out


def _rebase(provider: str, url: str) -> str:
    base = _overrides().get(provider)
    if not base:
        return url
    b, u = urlsplit(base), urlsplit(url)
    return urlunsplit((b.scheme, b.netloc, (b.path.rstrip("/") + u.path) if b.path.strip("/") else u.path,
                       u.query, u.fragment))


def service(provider: str) -> dict:
    svc = catalog.all_services().get(provider)
    if svc is None:
        raise ServiceError(f"Unknown service {provider!r}")
    return svc


def is_enabled(provider: str) -> bool:
    svc = catalog.all_services().get(provider)
    return bool(svc) and provider in enabled_ids()


def server_for(server_id: str) -> tuple[dict, dict]:
    for svc in catalog.all_services().values():
        for srv in svc.get("servers", []):
            if srv["id"] == server_id:
                return svc, {**srv, "url": _rebase(svc["id"], srv["url"])}
    raise ServiceError(f"Unknown service {server_id!r} — use one listed under Connected services.")


def redirect_uri() -> str:
    if settings.pa_oauth_redirect == "server":
        return f"{settings.public_api_url.rstrip('/')}/api/pa/oauth/callback"
    return f"http://localhost:{settings.pa_oauth_loopback_port}/callback"


# --------------------------------------------------------------------------------------------- http
def http() -> httpx.AsyncClient:
    """A fresh client per operation (runs and requests live on different event loops). Use with `async with`."""
    return httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False,
                             headers={"User-Agent": f"PersonalAgent/{VERSION} (f69 Labs)"})


_metadata: dict[str, tuple[float, dict]] = {}


async def auth_metadata(provider: str) -> dict:
    svc = service(provider)
    hit = _metadata.get(provider)
    if hit and hit[0] > time.time():
        return hit[1]
    auth = svc["auth"]
    issuer = _rebase(provider, auth["issuer"])
    url = issuer + auth.get("metadata_path", "/.well-known/oauth-authorization-server")
    try:
        async with http() as c:
            r = await c.get(url)
        r.raise_for_status()
        meta = r.json()
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"Couldn't reach {svc['name']}'s sign-in service ({e.__class__.__name__}).") from e
    for key in ("authorization_endpoint", "token_endpoint"):
        if not meta.get(key):
            raise ServiceError(f"{svc['name']} sign-in metadata has no {key}.")
        meta[key] = _rebase(provider, meta[key])
    if meta.get("registration_endpoint"):
        meta["registration_endpoint"] = _rebase(provider, meta["registration_endpoint"])
    if "S256" not in (meta.get("code_challenge_methods_supported") or ["S256"]):
        raise ServiceError(f"{svc['name']} doesn't support PKCE S256.")
    _metadata[provider] = (time.time() + 3600, meta)
    return meta


def _token_request_kwargs(provider: str, body: dict) -> dict:
    if service(provider)["auth"].get("token_body") == "json":
        return {"json": body}
    return {"data": body}


# --------------------------------------------------------------------------------------------- oauth
def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


async def _client_id(provider: str, meta: dict, redirect: str) -> str:
    async with session_scope() as db:
        row = (await db.execute(sa.select(PaOAuthClient).where(
            PaOAuthClient.provider == provider, PaOAuthClient.redirect_uri == redirect))).scalars().first()
        if row is not None:
            return row.client_id
    svc = service(provider)
    if not meta.get("registration_endpoint") or not svc["auth"].get("dynamic_registration", True):
        raise ServiceError(f"{svc['name']} needs a pre-registered client for this app — not configured.")
    body = {"client_name": "Personal Agent by f69 Labs", "redirect_uris": [redirect], "response_types": ["code"],
            "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": "none"}
    if svc["auth"].get("scope"):
        body["scope"] = svc["auth"]["scope"]
    try:
        async with http() as c:
            r = await c.post(meta["registration_endpoint"], json=body)
    except httpx.HTTPError as e:
        raise ServiceError(f"Couldn't register with {svc['name']} ({e.__class__.__name__}).") from e
    if r.status_code >= 400:
        raise ServiceError(f"{svc['name']} refused this app's registration ({r.status_code}): {r.text[:200]}")
    data = r.json()
    async with session_scope() as db:
        db.add(PaOAuthClient(provider=provider, redirect_uri=redirect, client_id=data["client_id"],
                             client_secret_enc=encrypt_secret(data["client_secret"]) if data.get("client_secret")
                             else None))
    return data["client_id"]


async def start_authorization(user_id: str, provider: str) -> dict:
    """Begin the sign-in: returns the provider URL the phone opens in its system browser."""
    svc = service(provider)
    if not is_enabled(provider):
        raise ServiceError(svc.get("notes") or f"{svc['name']} isn't available yet.")
    meta = await auth_metadata(provider)
    redirect = redirect_uri()
    client_id = await _client_id(provider, meta, redirect)
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(32)
    async with session_scope() as db:
        await db.execute(sa.delete(PaOAuthState).where(PaOAuthState.created_at < utcnow() - STATE_TTL))
        db.add(PaOAuthState(state=state, user_id=user_id, provider=provider, verifier_enc=encrypt_secret(verifier),
                            redirect_uri=redirect, client_id=client_id))
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": state,
              "code_challenge": challenge, "code_challenge_method": "S256"}
    if svc["auth"].get("scope"):
        params["scope"] = svc["auth"]["scope"]
    return {"authorize_url": f"{meta['authorization_endpoint']}?{urlencode(params)}", "state": state,
            "redirect_uri": redirect, "mode": settings.pa_oauth_redirect,
            "loopback_port": settings.pa_oauth_loopback_port if settings.pa_oauth_redirect != "server" else None,
            "expires_in": int(STATE_TTL.total_seconds())}


def _store_tokens(link: PaServiceLink, data: dict) -> None:
    if not data.get("access_token"):
        raise ServiceError("The provider returned no access token.")
    link.access_enc = encrypt_secret(data["access_token"])
    if data.get("refresh_token"):
        link.refresh_enc = encrypt_secret(data["refresh_token"])  # rotation: always keep only the newest
    expires_in = data.get("expires_in")
    link.expires_at = utcnow() + timedelta(seconds=int(expires_in)) if expires_in else None
    link.scope = data.get("scope") or link.scope
    link.status, link.last_error = "connected", None


async def complete_authorization(state: str, code: str, *, user_id: str | None = None) -> dict:
    """Exchange the code (with the stored PKCE verifier). `user_id` is checked when the phone relays the code."""
    async with session_scope() as db:
        st = await db.get(PaOAuthState, state)
        if st is None or st.used_at is not None or as_utc(st.created_at) < utcnow() - STATE_TTL:
            raise ServiceError("This sign-in link expired or was already used — start again from the app.")
        if user_id is not None and st.user_id != user_id:
            raise ServiceError("This sign-in belongs to a different account.")
        st.used_at = utcnow()
        provider, verifier, redirect, client_id, owner = (st.provider, decrypt_secret(st.verifier_enc),
                                                          st.redirect_uri, st.client_id, st.user_id)
    meta = await auth_metadata(provider)
    body = {"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": redirect,
            "client_id": client_id}
    try:
        async with http() as c:
            r = await c.post(meta["token_endpoint"], **_token_request_kwargs(provider, body))
    except httpx.HTTPError as e:
        raise ServiceError(f"Couldn't finish signing in ({e.__class__.__name__}).") from e
    if r.status_code >= 400:
        raise ServiceError(f"{service(provider)['name']} sign-in failed: {_oauth_error(r)}")
    data = r.json()
    async with session_scope() as db:
        link = (await db.execute(sa.select(PaServiceLink).where(
            PaServiceLink.user_id == owner, PaServiceLink.provider == provider))).scalars().first()
        if link is None:
            link = PaServiceLink(user_id=owner, provider=provider)
            db.add(link)
        _store_tokens(link, data)
        link.client_id, link.connected_at, link.refreshed_at = client_id, utcnow(), None
        await db.execute(sa.update(PaLockEvent).where(
            PaLockEvent.user_id == owner, PaLockEvent.app_id == provider, PaLockEvent.resolved_at.is_(None))
            .values(resolved_at=utcnow(), resolution="completed"))
    _tools_cache.pop(owner, None)
    return {"provider": provider, "user_id": owner, "status": "connected"}


def _oauth_error(r: httpx.Response) -> str:
    try:
        d = r.json()
        return f"{d.get('error', r.status_code)}: {d.get('error_description', '')}".strip(": ")
    except Exception:  # noqa: BLE001
        return f"HTTP {r.status_code}"


async def _mark_reauth(user_id: str, provider: str, reason: str) -> None:
    async with session_scope() as db:
        link = (await db.execute(sa.select(PaServiceLink).where(
            PaServiceLink.user_id == user_id, PaServiceLink.provider == provider))).scalars().first()
        if link is not None and link.status != "reauth_required":
            link.status, link.last_error = "reauth_required", reason[:300]
            link.access_enc = None
            db.add(PaLockEvent(user_id=user_id, app_id=provider, event_type="reauth",
                               host=urlsplit(_rebase(provider, service(provider)["auth"]["issuer"])).hostname,
                               details={"reason": reason[:200], "via": "official_api"}))
    _tools_cache.pop(user_id, None)


async def access_token(user_id: str, provider: str, *, force_refresh: bool = False) -> str:
    async with session_scope() as db:
        link = (await db.execute(sa.select(PaServiceLink).where(
            PaServiceLink.user_id == user_id, PaServiceLink.provider == provider))).scalars().first()
        if link is None:
            raise ServiceError(f"{service(provider)['name']} isn't connected — connect it in Apps → "
                               f"{service(provider)['name']} → Connect official API.")
        if link.status == "reauth_required":
            raise ReauthRequired(f"{service(provider)['name']} needs you to sign in again (Apps → "
                                 f"{service(provider)['name']}).")
        exp = as_utc(link.expires_at)
        fresh = link.access_enc and not force_refresh and (exp is None or exp - utcnow() > timedelta(seconds=60))
        if fresh:
            return decrypt_secret(link.access_enc)
        refresh, client_id = decrypt_secret(link.refresh_enc), link.client_id
    if not refresh:
        await _mark_reauth(user_id, provider, "no refresh token")
        raise ReauthRequired(f"{service(provider)['name']} needs you to sign in again.")
    meta = await auth_metadata(provider)
    body = {"grant_type": "refresh_token", "refresh_token": refresh}
    if service(provider)["auth"].get("token_body") != "json" and client_id:
        body["client_id"] = client_id
    try:
        async with http() as c:
            r = await c.post(meta["token_endpoint"], **_token_request_kwargs(provider, body))
    except httpx.HTTPError as e:
        raise ServiceError(f"{service(provider)['name']} is unreachable right now ({e.__class__.__name__}).") from e
    if r.status_code >= 500:
        raise ServiceError(f"{service(provider)['name']} sign-in service had an error — try again shortly.")
    if r.status_code >= 400:
        await _mark_reauth(user_id, provider, _oauth_error(r))
        raise ReauthRequired(f"{service(provider)['name']} needs you to sign in again.")
    data = r.json()
    async with session_scope() as db:
        link = (await db.execute(sa.select(PaServiceLink).where(
            PaServiceLink.user_id == user_id, PaServiceLink.provider == provider))).scalars().first()
        _store_tokens(link, data)
        link.refreshed_at = utcnow()
    return data["access_token"]


async def disconnect(user_id: str, provider: str) -> bool:
    async with session_scope() as db:
        link = (await db.execute(sa.select(PaServiceLink).where(
            PaServiceLink.user_id == user_id, PaServiceLink.provider == provider))).scalars().first()
        if link is None:
            return False
        await db.delete(link)
    _tools_cache.pop(user_id, None)
    return True


async def links(user_id: str) -> dict[str, dict]:
    async with session_scope() as db:
        rows = (await db.execute(sa.select(PaServiceLink).where(PaServiceLink.user_id == user_id))).scalars().all()
        return {r.provider: {"status": r.status, "connected_at": iso(r.connected_at), "expires_at": iso(r.expires_at),
                             "last_error": r.last_error} for r in rows}


async def overview(user_id: str, region: str | None) -> list[dict]:
    status = await links(user_id)
    out = []
    for svc in catalog.all_services().values():
        if region and region not in svc.get("regions", []):
            continue
        link = status.get(svc["id"])
        out.append({"id": svc["id"], "name": svc["name"], "app_ids": svc.get("app_ids", []),
                    "availability": svc.get("availability"), "enabled": is_enabled(svc["id"]),
                    "notes": svc.get("notes", ""), "docs": svc.get("docs"),
                    "servers": [{"id": s["id"], "name": s["name"], "app_id": s.get("app_id")}
                                for s in svc.get("servers", [])],
                    "status": link["status"] if link else "not_connected",
                    "connected_at": link["connected_at"] if link else None})
    return out


# ---------------------------------------------------------------------------------------------- mcp
_tools_cache: dict[str, dict[str, tuple[float, list[dict]]]] = {}


def _flatten(e: BaseException) -> str:
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(_flatten(x) for x in e.exceptions)
    return f"{e.__class__.__name__}: {e}"


class _Bearer(httpx2.Auth):
    """Auth hook for the MCP transport: sends the token and records auth failures (the SDK reports any HTTP error
    as a generic JSON-RPC error, so 401 = expired vs 419 = revoked is read here)."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.status: int | None = None

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code in (401, 403, 419):
            self.status = response.status_code


async def _session_op(url: str, token: str, op: str, name: str | None = None, arguments: dict | None = None) -> Any:
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    from mcp_types import Implementation

    bearer = _Bearer(token)
    transport = streamable_http_client(url, http_client=create_mcp_http_client(auth=bearer))
    try:
        async with Client(transport, read_timeout_seconds=60,
                          client_info=Implementation(name="personal-agent", version=VERSION)) as c:
            if op == "list":
                listed = await c.list_tools()
                tools = list(listed.tools)
                cursor = getattr(listed, "next_cursor", None)
                while cursor:
                    more = await c.list_tools(cursor=cursor)
                    tools.extend(more.tools)
                    cursor = getattr(more, "next_cursor", None)
                return tools
            return await c.call_tool(name, arguments or {})
    except BaseException as e:  # noqa: BLE001
        if bearer.status:
            raise _AuthFailed(bearer.status) from e
        raise


class _AuthFailed(Exception):
    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


async def _with_token(user_id: str, provider: str, op: str, url: str, name: str | None = None,
                      arguments: dict | None = None) -> Any:
    token = await access_token(user_id, provider)
    for attempt in (1, 2):
        try:
            return await _session_op(url, token, op, name, arguments)
        except _AuthFailed as e:
            if e.status == 419 or attempt == 2:
                await _mark_reauth(user_id, provider, "session revoked" if e.status == 419 else "token rejected")
                raise ReauthRequired(f"{service(provider)['name']} signed you out — reconnect it in Apps.") from e
            token = await access_token(user_id, provider, force_refresh=True)
        except ServiceError:
            raise
        except Exception as e:  # noqa: BLE001  (anyio exception groups from the transport)
            text = _flatten(e)
            log.warning("MCP %s %s failed: %s", op, url, text[:300])
            raise ServiceError(f"{service(provider)['name']} didn't answer ({text[:160]}).") from e
    raise ServiceError("unreachable")


def _tool_out(t: Any) -> dict:
    ann = getattr(t, "annotations", None)
    schema = getattr(t, "input_schema", None) or {"type": "object", "properties": {}}
    return {"name": t.name, "description": (t.description or "")[:600],
            "input_schema": schema if isinstance(schema, dict) else dict(schema),
            "destructive": bool(getattr(ann, "destructive_hint", False)) if ann else False,
            "read_only": bool(getattr(ann, "read_only_hint", False)) if ann else False}


async def list_tools(user_id: str, server_id: str, *, refresh: bool = False) -> list[dict]:
    svc, srv = server_for(server_id)
    if not is_enabled(svc["id"]):
        raise ServiceError(svc.get("notes") or f"{svc['name']} isn't available.")
    hit = _tools_cache.get(user_id, {}).get(server_id)
    if hit and hit[0] > time.time() and not refresh:
        return hit[1]
    tools = [_tool_out(t) for t in await _with_token(user_id, svc["id"], "list", srv["url"])]
    _tools_cache.setdefault(user_id, {})[server_id] = (time.time() + TOOLS_TTL, tools)
    return tools


def _compact_schema(schema: dict) -> dict:
    props = {}
    for k, v in (schema.get("properties") or {}).items():
        entry = {"type": v.get("type", "any")}
        if v.get("description"):
            entry["description"] = str(v["description"])[:160]
        if v.get("enum"):
            entry["enum"] = v["enum"][:12]
        props[k] = entry
    return {"properties": props, "required": schema.get("required", [])}


def is_irreversible(srv: dict, tool: dict | None, name: str) -> bool:
    if name in (srv.get("irreversible") or []):
        return True
    if tool and tool.get("destructive"):
        return True
    return bool(_DEFAULT_IRREVERSIBLE.match(name)) and not (tool and tool.get("read_only"))


def _strip_ui(value: Any, depth: int = 0) -> Any:
    if depth > 10:
        return None
    if isinstance(value, dict):
        return {k: _strip_ui(v, depth + 1) for k, v in value.items() if not _UI_KEYS.match(str(k))}
    if isinstance(value, list):
        return [_strip_ui(v, depth + 1) for v in value[:60]]
    return value


def _find_key(value: Any, key: str, depth: int = 0) -> Any:
    if depth > 8:
        return None
    if isinstance(value, dict):
        if value.get(key):
            return value[key]
        for v in value.values():
            found = _find_key(v, key, depth + 1)
            if found:
                return found
    elif isinstance(value, list):
        for v in value[:50]:
            found = _find_key(v, key, depth + 1)
            if found:
                return found
    return None


def _shape_result(res: Any) -> tuple[Any, bool]:
    parts: list[Any] = []
    for c in getattr(res, "content", None) or []:
        if getattr(c, "type", None) == "text":
            text = getattr(c, "text", "")
            try:
                parts.append(json.loads(text))
            except (TypeError, ValueError):
                parts.append(text)
    sc = getattr(res, "structured_content", None)
    if sc and not parts:
        parts.append(sc)
    body: Any = parts[0] if len(parts) == 1 else parts
    return scrub(_strip_ui(body)), bool(getattr(res, "is_error", False))


ConfirmFn = Callable[[str, str], Awaitable[bool]]


def summarise_call(srv: dict, tool: str, args: dict) -> str:
    shown = {k: v for k, v in args.items() if isinstance(v, (str, int, float, bool)) and len(str(v)) < 60}
    detail = ", ".join(f"{k}={v}" for k, v in list(shown.items())[:6])
    return f"{srv['name']}: {tool.replace('_', ' ')}" + (f" ({detail})" if detail else "")


async def call_tool(user_id: str, server_id: str, tool: str, arguments: dict, *, confirm: ConfirmFn | None,
                    recently_confirmed: bool) -> dict:
    """Run one provider tool with the guards. `confirm(summary, app_id)` asks the user on the phone."""
    svc, srv = server_for(server_id)
    if not is_enabled(svc["id"]):
        raise ServiceError(svc.get("notes") or f"{svc['name']} isn't available.")
    if sensitive_keys(arguments) or any(redact(str(v))[1] for v in arguments.values() if isinstance(v, str)):
        raise ServiceError("Tool arguments can't carry passwords, codes, card or UPI details.")
    tools = {t["name"]: t for t in await list_tools(user_id, server_id)}
    if tool not in tools:
        raise ServiceError(f"{srv['name']} has no tool {tool!r}. Call list_service_tools first.")
    pay = svc.get("payment") or {}
    method = arguments.get(pay.get("arg") or "paymentMethod")
    if method is not None and str(method) not in (pay.get("allowed") or []):
        raise ServiceError(f"Payment method {method!r} isn't allowed: the user pays outside the agent — use "
                           f"{' or '.join(pay.get('allowed') or ['a method the user completes themselves'])}.")
    irreversible = is_irreversible(srv, tools[tool], tool)
    if irreversible and not recently_confirmed:
        if confirm is None:
            raise ServiceError("This step needs the user's confirmation on their phone, which this device can't "
                               "show. Ask them to use the app.")
        if not await confirm(summarise_call(srv, tool, arguments), srv.get("app_id") or svc["id"]):
            return {"declined": True, "message": "The user declined this step. Nothing was placed or changed."}
    res = await _with_token(user_id, svc["id"], "call", srv["url"], tool, arguments)
    body, is_error = _shape_result(res)
    out: dict[str, Any] = {"service": server_id, "tool": tool, "ok": not is_error, "result": body,
                           "irreversible": irreversible}
    link = _find_key(body, pay.get("link_field") or "") if pay.get("link_field") else None
    if link and isinstance(link, str) and link.startswith("https://"):
        out["payment_link"] = link
        out["next_step"] = ("The order is waiting for payment. Call open_payment_link with this payment_link so the "
                            "user pays in their own UPI app, then poll check_payment_status until it is terminal "
                            "and call confirm_order if it isn't confirmed yet.")
    text = json.dumps(out, ensure_ascii=False, default=str)
    if len(text) > RESULT_CHARS:
        out["result"] = text[:RESULT_CHARS] + f"…[truncated {len(text) - RESULT_CHARS} chars]"
    return out


async def describe_tools(user_id: str, server_id: str) -> dict:
    svc, srv = server_for(server_id)
    tools = await list_tools(user_id, server_id)
    return {"service": server_id, "name": srv["name"], "journey": srv.get("journey"),
            "payment": {"methods_allowed": (svc.get("payment") or {}).get("allowed")},
            "tools": [{"name": t["name"], "description": t["description"][:300],
                       "args": _compact_schema(t["input_schema"]),
                       "needs_user_confirmation": is_irreversible(srv, t, t["name"])} for t in tools]}


async def prompt_block(user_id: str, region: str | None) -> str:
    """'Connected services' section of the agent's system prompt."""
    try:
        status = await links(user_id)
    except Exception:  # noqa: BLE001
        return ""
    lines = []
    for svc in catalog.all_services().values():
        if region and region not in svc.get("regions", []):
            continue
        st = status.get(svc["id"], {}).get("status")
        if not st or not is_enabled(svc["id"]):
            continue
        if st == "reauth_required":
            lines.append(f"- {svc['name']}: NEEDS SIGN-IN (Apps → {svc['name']}); use the website meanwhile.")
            continue
        for srv in svc.get("servers", []):
            lines.append(f"- {srv['id']} ({srv['name']}): {srv.get('journey', '')}")
    if not lines:
        return ""
    return ("\n## Connected services (official agent APIs — prefer these over the agent browser for these apps)\n"
            "Call list_service_tools(service) once to get tool names and arguments, then call_service. Placing "
            "orders, checkout, bookings, cancellations and address changes need the user's tap (call confirm_action "
            "with the total first). The user pays by UPI in their own app (open_payment_link) or cash on delivery — "
            "never wallets or anything you'd pay for them.\n" + "\n".join(lines))
