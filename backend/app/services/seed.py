"""Workspace creation and seeding (default swarm, policies, skills, collections, env provider)."""
from __future__ import annotations

import logging
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.defaults import BUSINESS_AGENTS, BUSINESS_POLICIES, ORCHESTRATOR, PERSONAL_AGENTS, PERSONAL_POLICIES
from app.core.security import encrypt_secret
from app.llm.providers import DEFAULT_BASE_URLS, env_fallback_models
from app.models import Agent, Membership, Organization, Policy, Provider, Skill
from app.skills.builtin import SKILLS

log = logging.getLogger("ren.seed")

PERSONAL_SLUG_MAP = {
    "research-analyst": "researcher", "communications-writer": "writer", "executive-assistant": "personal-assistant",
    "data-analyst": "analyst", "software-engineer": "coder", "finance-analyst": "analyst",
    "knowledge-librarian": "researcher", "legal-reviewer": "researcher", "operations-manager": "personal-assistant",
    "sales-specialist": "writer",
}


async def unique_slug(db: AsyncSession, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "workspace"
    slug, i = base, 1
    while (await db.execute(select(Organization.id).where(Organization.slug == slug))).first():
        i += 1
        slug = f"{base}-{i}"
    return slug


async def create_org(db: AsyncSession, *, name: str, mode: str, owner_id: str) -> Organization:
    org = Organization(name=name.strip()[:200] or "My Workspace", slug=await unique_slug(db, name),
                       mode=mode if mode in ("business", "personal") else "business", settings={})
    db.add(org)
    await db.flush()
    db.add(Membership(org_id=org.id, user_id=owner_id, role="owner"))
    await db.flush()
    await seed_org(db, org)
    return org


def _env_provider(org_id: str) -> Provider | None:
    from app.core.config import settings

    if settings.nvidia_api_key:
        return Provider(org_id=org_id, name="NVIDIA", kind="nvidia", base_url=DEFAULT_BASE_URLS["nvidia"],
                        api_key_enc=encrypt_secret(settings.nvidia_api_key), default_model=settings.nvidia_model,
                        is_default=True, supports_tools=True, extra={})
    if settings.vllm_base_url:
        return Provider(org_id=org_id, name="vLLM", kind="vllm", base_url=settings.vllm_base_url.rstrip("/"),
                        api_key_enc=encrypt_secret(settings.vllm_api_key), default_model=settings.vllm_model or "default",
                        is_default=True, supports_tools=True, extra={})
    if settings.google_ai_studio_key:
        return Provider(org_id=org_id, name="Google AI Studio", kind="google", base_url=DEFAULT_BASE_URLS["google"],
                        api_key_enc=encrypt_secret(settings.google_ai_studio_key),
                        default_model=settings.google_ai_studio_model, is_default=True, supports_tools=True, extra={})
    if settings.openrouter_api_key:
        return Provider(org_id=org_id, name="OpenRouter", kind="openrouter", base_url=DEFAULT_BASE_URLS["openrouter"],
                        api_key_enc=encrypt_secret(settings.openrouter_api_key), default_model=settings.openrouter_model,
                        is_default=True, supports_tools=True,
                        extra={"fallback_models": env_fallback_models()} if env_fallback_models() else {})
    if settings.openai_api_key:
        return Provider(org_id=org_id, name="OpenAI", kind="openai", base_url=DEFAULT_BASE_URLS["openai"],
                        api_key_enc=encrypt_secret(settings.openai_api_key), default_model=settings.openai_model,
                        is_default=True, supports_tools=True, extra={})
    return None


async def sync_env_provider(db: AsyncSession) -> int:
    """Give existing workspaces the environment's provider once it changes (e.g. NVIDIA_API_KEY added after they
    were created) and make it their default. Recorded in org.settings.env_provider, so a provider an admin later
    deletes or demotes is not forced back on every restart. Returns the number of workspaces switched."""
    probe = _env_provider("")
    if probe is None:
        return 0
    switched = 0
    for org in (await db.execute(select(Organization))).scalars().all():
        org_settings = dict(org.settings or {})
        if org_settings.get("env_provider") == probe.kind:
            continue
        org_settings["env_provider"] = probe.kind
        rows = (await db.execute(select(Provider).where(Provider.org_id == org.id))).scalars().all()
        if any(r.kind == probe.kind for r in rows):  # already configured by hand — leave their default alone
            org.settings = org_settings
            continue
        prov = _env_provider(org.id)
        db.add(prov)
        await db.flush()
        old_default = org_settings.get("default_provider_id")
        for r in rows:
            r.is_default = False
        # Model overrides name models of the previous default provider: keep agents on that provider, and let
        # Ren's own overrides fall back to the new provider's default model.
        if old_default and any(r.id == old_default for r in rows):
            for a in (await db.execute(select(Agent).where(Agent.org_id == org.id, Agent.provider_id.is_(None),
                                                           Agent.model.is_not(None), Agent.model != ""))).scalars():
                a.provider_id = old_default
        cleared = [k for k in ("orchestrator_model", "utility_model") if org_settings.pop(k, None)]
        org.settings = {**org_settings, "default_provider_id": prov.id}
        switched += 1
        log.info("workspace %s: added %s provider from the environment as default%s", org.id, prov.kind,
                 f" (cleared {', '.join(cleared)})" if cleared else "")
    await db.flush()
    return switched


LATE_AGENTS = ("fund-manager", "day-trader")  # default agents added after workspaces already existed


async def sync_default_agents(db: AsyncSession) -> int:
    """Give existing workspaces the default agents added after they were created. Each workspace records the
    default slugs it has been offered (org.settings.default_agents), so one an admin later deletes is not re-added on
    the next restart, and one they created by hand under the same slug is left alone. Returns agents added."""
    added = 0
    for org in (await db.execute(select(Organization))).scalars().all():
        org_settings = dict(org.settings or {})
        specs = PERSONAL_AGENTS if org.mode == "personal" else BUSINESS_AGENTS
        offered = set(org_settings.get("default_agents") or [])
        if not offered:  # created before the record existed: it was offered everything but the late additions
            offered = {s["slug"] for s in specs} - set(LATE_AGENTS)
        missing = [s for s in specs if s["slug"] not in offered]
        if not missing and org_settings.get("default_agents"):
            continue
        existing = set((await db.execute(select(Agent.slug).where(Agent.org_id == org.id))).scalars().all())
        for spec in missing:
            if spec["slug"] not in existing:
                db.add(Agent(org_id=org.id, autonomy="balanced", temperature=0.3, max_steps=24, **spec))
                added += 1
                log.info("workspace %s: added default agent %s", org.id, spec["slug"])
            offered.add(spec["slug"])
        org.settings = {**org_settings, "default_agents": sorted(offered)}
    await db.flush()
    return added


async def seed_org(db: AsyncSession, org: Organization) -> None:
    personal = org.mode == "personal"
    db.add(Agent(org_id=org.id, **ORCHESTRATOR, autonomy="balanced"))
    slug_to_id: dict[str, str] = {}
    for spec in (PERSONAL_AGENTS if personal else BUSINESS_AGENTS):
        a = Agent(org_id=org.id, autonomy="balanced", temperature=0.3, max_steps=24, **spec)
        db.add(a)
        await db.flush()
        slug_to_id[a.slug] = a.id
    org.settings = {**(org.settings or {}), "default_agents": sorted(slug_to_id)}
    for p in (PERSONAL_POLICIES if personal else BUSINESS_POLICIES):
        db.add(Policy(org_id=org.id, scope="org", enabled=True, **p))
    for s in SKILLS:
        agent_slug = s["agent"]
        if personal:
            agent_slug = PERSONAL_SLUG_MAP.get(agent_slug, agent_slug)
        db.add(Skill(org_id=org.id, name=s["name"], slug=s["slug"], description=s["description"],
                     category=s["category"], icon=s["icon"], instructions=s["instructions"],
                     agent_id=slug_to_id.get(agent_slug), tool_groups=s["tool_groups"], inputs=s["inputs"],
                     builtin=True))
    prov = _env_provider(org.id)
    if prov is not None:
        db.add(prov)
        await db.flush()
        org.settings = {**(org.settings or {}), "default_provider_id": prov.id, "env_provider": prov.kind}
    await db.flush()
    try:
        from app.rag.service import ensure_default_collections

        await ensure_default_collections(db, org.id)
    except Exception:  # noqa: BLE001
        log.warning("default collections not created (RAG module unavailable)", exc_info=True)
