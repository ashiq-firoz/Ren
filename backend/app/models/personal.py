"""Personal Agent (Flutter app) — profiles, device sessions, app connections, chat, audit events, memory palace.

The memory palace tables are the relational form of the graph described in docs/PERSONAL_AGENT.md; when NEO4J_URI is
set the palace lives in Neo4j instead and the pa_mem_* tables stay empty.
"""
from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSONType, new_id, utcnow


class PaProfile(Base):
    """Per-user settings of the mobile app (region, background features, notifications)."""

    __tablename__ = "pa_profiles"

    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    org_id: Mapped[str] = mapped_column(sa.ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    region: Mapped[str | None] = mapped_column(sa.String(2), nullable=True)  # IN | US | AU | AE
    settings: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PaSession(Base):
    """A signed-in device. Refresh tokens rotate; reusing a rotated token revokes the whole session."""

    __tablename__ = "pa_sessions"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)
    device_name: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    refresh_hash: Mapped[str] = mapped_column(sa.String(64), index=True)
    previous_hash: Mapped[str | None] = mapped_column(sa.String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(sa.String(20), default="active")  # active | ended | revoked
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    refreshed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class PaConnection(Base):
    """An app from the regional catalog the user connected. Holds state only — never credentials."""

    __tablename__ = "pa_connections"
    __table_args__ = (sa.UniqueConstraint("user_id", "app_id", name="uq_pa_connection_user_app"),)

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    app_id: Mapped[str] = mapped_column(sa.String(80))
    region: Mapped[str] = mapped_column(sa.String(2))
    status: Mapped[str] = mapped_column(sa.String(20), default="connected")  # connected | reauth_required
    connected_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class PaConversation(Base):
    __tablename__ = "pa_conversations"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    title: Mapped[str] = mapped_column(sa.String(200), default="New conversation")
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    last_message_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow, index=True)
    message_count: Mapped[int] = mapped_column(sa.Integer, default=0)
    chaptered_until: Mapped[int] = mapped_column(sa.Integer, default=0)  # messages already folded into chapters


class PaMessage(Base):
    __tablename__ = "pa_messages"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(sa.ForeignKey("pa_conversations.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(sa.Integer, default=0)
    role: Mapped[str] = mapped_column(sa.String(20))  # user | assistant | tool | system
    modality: Mapped[str] = mapped_column(sa.String(20), default="text")  # text | image | audio
    content: Mapped[str] = mapped_column(sa.Text, default="")
    attachments: Mapped[list] = mapped_column(JSONType, default=list)
    tool_calls: Mapped[list] = mapped_column(JSONType, default=list)
    tool_call_id: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    name: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    run_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)


class PaLockEvent(Base):
    """CredentialLockEvent — audit of every time the agent was locked out of a login/re-auth surface."""

    __tablename__ = "pa_lock_events"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    app_id: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    event_type: Mapped[str] = mapped_column(sa.String(20))  # logout | reauth | blocked
    host: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)  # domain only, never the full URL
    details: Mapped[dict] = mapped_column(JSONType, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    resolution: Mapped[str | None] = mapped_column(sa.String(20), nullable=True)  # completed | dismissed


class PaPaymentEvent(Base):
    """Payment outcome audit (P-15/P-18): method and outcome only — no credential data ever reaches this table."""

    __tablename__ = "pa_payment_events"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    app_id: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    method: Mapped[str] = mapped_column(sa.String(20))  # upi | wallet | card | other
    status: Mapped[str] = mapped_column(sa.String(20))  # initiated | completed | cancelled | failed
    flow_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    target: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)  # payment app or gateway host
    occurred_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------- official agent APIs (Swiggy MCP, …)
class PaOAuthClient(Base):
    """Our OAuth client at a provider, from dynamic client registration (RFC 7591) — one per redirect URI."""

    __tablename__ = "pa_oauth_clients"
    __table_args__ = (sa.UniqueConstraint("provider", "redirect_uri", name="uq_pa_oauth_client"),)

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(sa.String(40))
    redirect_uri: Mapped[str] = mapped_column(sa.String(500))
    client_id: Mapped[str] = mapped_column(sa.String(300))
    client_secret_enc: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)


class PaOAuthState(Base):
    """A sign-in in progress: binds the OAuth `state` to the user and keeps the PKCE verifier server-side."""

    __tablename__ = "pa_oauth_states"

    state: Mapped[str] = mapped_column(sa.String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(sa.String(40))
    verifier_enc: Mapped[str] = mapped_column(sa.Text)
    redirect_uri: Mapped[str] = mapped_column(sa.String(500))
    client_id: Mapped[str] = mapped_column(sa.String(300))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    used_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class PaServiceLink(Base):
    """A user's authorisation of a provider's agent API. Tokens are encrypted; the agent never sees them."""

    __tablename__ = "pa_service_links"
    __table_args__ = (sa.UniqueConstraint("user_id", "provider", name="uq_pa_service_link"),)

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(sa.String(40))
    status: Mapped[str] = mapped_column(sa.String(20), default="connected")  # connected | reauth_required
    access_enc: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    refresh_enc: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    scope: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    client_id: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    connected_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow)
    refreshed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)


# ---------------------------------------------------------------- memory palace (relational form of the graph)
class PaMemChapter(Base):
    __tablename__ = "pa_mem_chapters"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True, index=True)
    conversation_title: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    session_id: Mapped[str | None] = mapped_column(sa.String(36), nullable=True)
    sequence_no: Mapped[int] = mapped_column(sa.Integer, default=0)
    heading: Mapped[str] = mapped_column(sa.String(200))
    summary: Mapped[str] = mapped_column(sa.Text, default="")
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow, index=True)


class PaMemNode(Base):
    __tablename__ = "pa_mem_nodes"

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(sa.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    chapter_id: Mapped[str] = mapped_column(sa.ForeignKey("pa_mem_chapters.id", ondelete="CASCADE"), index=True)
    entity_type: Mapped[str] = mapped_column(sa.String(40), default="fact")
    content: Mapped[str] = mapped_column(sa.Text)
    subjects: Mapped[list] = mapped_column(JSONType, default=list)  # people / places / things the fact is about
    source: Mapped[str] = mapped_column(sa.String(40), default="conversation")  # conversation | user | app
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=utcnow, index=True)


class PaMemLink(Base):
    """RECALLED_FROM: a fact that relates to an earlier fact (shared subject)."""

    __tablename__ = "pa_mem_links"
    __table_args__ = (sa.UniqueConstraint("from_id", "to_id", name="uq_pa_mem_link"),)

    id: Mapped[str] = mapped_column(sa.String(36), primary_key=True, default=new_id)
    from_id: Mapped[str] = mapped_column(sa.ForeignKey("pa_mem_nodes.id", ondelete="CASCADE"), index=True)
    to_id: Mapped[str] = mapped_column(sa.ForeignKey("pa_mem_nodes.id", ondelete="CASCADE"), index=True)
    rel: Mapped[str] = mapped_column(sa.String(30), default="RECALLED_FROM")
