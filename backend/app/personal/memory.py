"""Memory palace — conversations folded into chapters (heading + summary) that CONTAIN detail nodes.

Two stores with the same graph shape and the same return shapes:
  SqlPalace    pa_mem_chapters / pa_mem_nodes / pa_mem_links in the main database (default; zero-ops)
  Neo4jPalace  (:User)-[:HAS_SESSION]->(:Session)-[:HAS_CONVERSATION]->(:Conversation)-[:HAS_CHAPTER]->
               (:MemoryChapter)-[:CONTAINS]->(:MemoryNode)-[:RECALLED_FROM]->(:MemoryNode), plus
               (:Session)-[:CONNECTED_TO]->(:App)-[:BELONGS_TO]->(:Region) and (:User)-[:LOCKED_BY]->(:CredentialLockEvent)
Selected by NEO4J_URI. The agent keeps only chapter headings in context and pulls details on demand (FR-5.3).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa

from app.core.config import settings
from app.core.db import as_utc, iso, new_id, session_scope, utcnow
from app.models import PaMemChapter, PaMemLink, PaMemNode

log = logging.getLogger("ren.pa.memory")

PINNED_HEADING = "Things you asked me to remember"
ENTITY_TYPES = ("person", "place", "event", "preference", "plan", "purchase", "fact")
_STOP = {
    "the", "and", "for", "with", "about", "that", "this", "who", "what", "when", "where", "which", "told", "tell",
    "said", "say", "few", "days", "day", "back", "ago", "last", "week", "weeks", "month", "me", "my", "you", "your",
    "did", "does", "was", "were", "has", "have", "had", "from", "into", "some", "any", "remember", "recall", "know",
}


def keywords(query: str) -> list[str]:
    words = []
    for w in re.findall(r"[a-z0-9]+", (query or "").lower()):
        if len(w) < 3 or w in _STOP:
            continue
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if w not in words:
            words.append(w)
    return words[:8]


def _clean_subjects(subjects: Any) -> list[str]:
    out: list[str] = []
    for s in subjects or []:
        s = str(s).strip()[:80]
        if s and s.lower() not in (o.lower() for o in out):
            out.append(s)
    return out[:8]


def _chapter_out(ch: PaMemChapter, node_count: int | None = None) -> dict:
    return {"id": ch.id, "conversation_id": ch.conversation_id, "conversation_title": ch.conversation_title,
            "heading": ch.heading, "summary": ch.summary, "sequence_no": ch.sequence_no,
            "created_at": iso(ch.created_at), "node_count": node_count}


def _node_out(n: PaMemNode) -> dict:
    return {"id": n.id, "chapter_id": n.chapter_id, "entity_type": n.entity_type, "content": n.content,
            "subjects": list(n.subjects or []), "source": n.source, "created_at": iso(n.created_at)}


class SqlPalace:
    kind = "sql"

    async def add_chapter(self, *, user_id: str, conversation_id: str | None, conversation_title: str | None,
                          session_id: str | None, heading: str, summary: str, facts: list[dict],
                          started_at: datetime | None = None) -> dict:
        async with session_scope() as db:
            seq = (await db.execute(
                sa.select(sa.func.coalesce(sa.func.max(PaMemChapter.sequence_no), 0))
                .where(PaMemChapter.user_id == user_id, PaMemChapter.conversation_id == conversation_id)
            )).scalar_one() + 1
            ch = PaMemChapter(user_id=user_id, conversation_id=conversation_id, conversation_title=conversation_title,
                              session_id=session_id, sequence_no=seq, heading=heading[:200], summary=summary[:2000])
            db.add(ch)
            await db.flush()
            nodes = await self._add_nodes(db, user_id, ch.id, facts)
            return {**_chapter_out(ch, len(nodes)), "nodes": [_node_out(n) for n in nodes]}

    async def _add_nodes(self, db, user_id: str, chapter_id: str, facts: list[dict]) -> list[PaMemNode]:
        nodes = []
        for f in facts[:30]:
            content = str(f.get("content") or "").strip()
            if not content:
                continue
            et = str(f.get("entity_type") or "fact").lower()
            n = PaMemNode(user_id=user_id, chapter_id=chapter_id, entity_type=et if et in ENTITY_TYPES else "fact",
                          content=content[:1000], subjects=_clean_subjects(f.get("subjects")),
                          source=str(f.get("source") or "conversation")[:40])
            db.add(n)
            nodes.append(n)
        await db.flush()
        for n in nodes:  # RECALLED_FROM: link to the latest earlier facts about the same subject
            for subject in n.subjects[:3]:
                prior = (await db.execute(
                    sa.select(PaMemNode.id).where(
                        PaMemNode.user_id == user_id, PaMemNode.chapter_id != chapter_id,
                        sa.cast(PaMemNode.subjects, sa.String).ilike(f'%"{subject}"%'))
                    .order_by(PaMemNode.created_at.desc()).limit(2)
                )).scalars().all()
                for pid in prior:
                    exists = (await db.execute(sa.select(PaMemLink.id).where(
                        PaMemLink.from_id == n.id, PaMemLink.to_id == pid))).first()
                    if not exists:
                        db.add(PaMemLink(from_id=n.id, to_id=pid))
        await db.flush()
        return nodes

    async def remember(self, *, user_id: str, content: str, entity_type: str = "fact",
                       subjects: list[str] | None = None) -> dict:
        async with session_scope() as db:
            ch = (await db.execute(sa.select(PaMemChapter).where(
                PaMemChapter.user_id == user_id, PaMemChapter.conversation_id.is_(None),
                PaMemChapter.heading == PINNED_HEADING))).scalars().first()
            if ch is None:
                ch = PaMemChapter(user_id=user_id, conversation_id=None, heading=PINNED_HEADING,
                                  summary="Facts saved on request.", sequence_no=0)
                db.add(ch)
                await db.flush()
            nodes = await self._add_nodes(db, user_id, ch.id, [{"content": content, "entity_type": entity_type,
                                                                "subjects": subjects or [], "source": "user"}])
            return _node_out(nodes[0])

    async def toc(self, *, user_id: str, conversation_id: str | None = None, limit: int = 30) -> list[dict]:
        async with session_scope() as db:
            q = sa.select(PaMemChapter).where(PaMemChapter.user_id == user_id)
            if conversation_id:
                q = q.where(PaMemChapter.conversation_id == conversation_id).order_by(PaMemChapter.sequence_no)
            else:
                q = q.order_by(PaMemChapter.created_at.desc())
            chapters = (await db.execute(q.limit(limit))).scalars().all()
            counts = dict((await db.execute(
                sa.select(PaMemNode.chapter_id, sa.func.count()).where(PaMemNode.chapter_id.in_([c.id for c in chapters]))
                .group_by(PaMemNode.chapter_id))).all()) if chapters else {}
            return [_chapter_out(c, counts.get(c.id, 0)) for c in chapters]

    async def chapter(self, *, user_id: str, chapter_id: str) -> dict | None:
        async with session_scope() as db:
            ch = await db.get(PaMemChapter, chapter_id)
            if ch is None or ch.user_id != user_id:
                return None
            nodes = (await db.execute(sa.select(PaMemNode).where(PaMemNode.chapter_id == ch.id)
                                      .order_by(PaMemNode.created_at, PaMemNode.id))).scalars().all()
            return {**_chapter_out(ch, len(nodes)), "nodes": [_node_out(n) for n in nodes]}

    async def recall(self, *, user_id: str, query: str, since: datetime | None = None, until: datetime | None = None,
                     limit: int = 10) -> list[dict]:
        words = keywords(query)
        if not words:
            return []
        async with session_scope() as db:
            text = sa.func.lower(PaMemNode.content + " " + sa.cast(PaMemNode.subjects, sa.String) + " "
                                 + PaMemChapter.heading + " " + PaMemChapter.summary)
            q = (sa.select(PaMemNode, PaMemChapter).join(PaMemChapter, PaMemChapter.id == PaMemNode.chapter_id)
                 .where(PaMemNode.user_id == user_id, sa.or_(*[text.like(f"%{w}%") for w in words])))
            if since:
                q = q.where(PaMemNode.created_at >= since)
            if until:
                q = q.where(PaMemNode.created_at <= until)
            rows = (await db.execute(q.order_by(PaMemNode.created_at.desc()).limit(300))).all()
            now = utcnow()
            scored = []
            for node, ch in rows:
                hay = " ".join([node.content, " ".join(node.subjects or []), ch.heading, ch.summary]).lower()
                hits = sum(1 for w in words if w in hay)
                age_days = max(0.0, (now - as_utc(node.created_at)).total_seconds() / 86400)
                scored.append((hits + 0.5 / (1 + age_days / 7), node, ch))
            scored.sort(key=lambda t: -t[0])
            top = scored[:limit]
            related: dict[str, list[dict]] = {}
            ids = [n.id for _, n, _ in top]
            if ids:
                link_rows = (await db.execute(
                    sa.select(PaMemLink.from_id, PaMemNode.id, PaMemNode.content)
                    .join(PaMemNode, PaMemNode.id == PaMemLink.to_id).where(PaMemLink.from_id.in_(ids)))).all()
                for fid, rid, rc in link_rows:
                    related.setdefault(fid, []).append({"id": rid, "content": rc})
            return [{"score": round(s, 3), "node": _node_out(n), "related": related.get(n.id, [])[:3],
                     "chapter": {"id": c.id, "heading": c.heading, "summary": c.summary,
                                 "conversation_id": c.conversation_id, "conversation_title": c.conversation_title,
                                 "created_at": iso(c.created_at)}} for s, n, c in top]

    async def update_node(self, *, user_id: str, node_id: str, content: str | None = None,
                          subjects: list[str] | None = None) -> dict | None:
        async with session_scope() as db:
            n = await db.get(PaMemNode, node_id)
            if n is None or n.user_id != user_id:
                return None
            if content is not None:
                n.content = content.strip()[:1000]
            if subjects is not None:
                n.subjects = _clean_subjects(subjects)
            await db.flush()
            return _node_out(n)

    async def delete_node(self, *, user_id: str, node_id: str) -> bool:
        async with session_scope() as db:
            n = await db.get(PaMemNode, node_id)
            if n is None or n.user_id != user_id:
                return False
            await db.execute(sa.delete(PaMemLink).where(sa.or_(PaMemLink.from_id == n.id, PaMemLink.to_id == n.id)))
            await db.delete(n)
            return True

    async def delete_chapter(self, *, user_id: str, chapter_id: str) -> bool:
        async with session_scope() as db:
            ch = await db.get(PaMemChapter, chapter_id)
            if ch is None or ch.user_id != user_id:
                return False
            await self._delete_chapters(db, [ch.id])
            return True

    async def _delete_chapters(self, db, chapter_ids: list[str]) -> int:
        if not chapter_ids:
            return 0
        node_ids = sa.select(PaMemNode.id).where(PaMemNode.chapter_id.in_(chapter_ids))
        await db.execute(sa.delete(PaMemLink).where(sa.or_(PaMemLink.from_id.in_(node_ids),
                                                            PaMemLink.to_id.in_(node_ids))))
        await db.execute(sa.delete(PaMemNode).where(PaMemNode.chapter_id.in_(chapter_ids)))
        await db.execute(sa.delete(PaMemChapter).where(PaMemChapter.id.in_(chapter_ids)))
        return len(chapter_ids)

    async def delete_conversation(self, *, user_id: str, conversation_id: str) -> int:
        async with session_scope() as db:
            ids = (await db.execute(sa.select(PaMemChapter.id).where(
                PaMemChapter.user_id == user_id, PaMemChapter.conversation_id == conversation_id))).scalars().all()
            return await self._delete_chapters(db, list(ids))

    async def wipe(self, *, user_id: str) -> int:
        async with session_scope() as db:
            ids = (await db.execute(sa.select(PaMemChapter.id).where(PaMemChapter.user_id == user_id))).scalars().all()
            return await self._delete_chapters(db, list(ids))

    async def export(self, *, user_id: str) -> dict:
        chapters = []
        for c in reversed(await self.toc(user_id=user_id, limit=100000)):
            full = await self.chapter(user_id=user_id, chapter_id=c["id"])
            if full:
                chapters.append(full)
        return {"store": self.kind, "exported_at": iso(utcnow()), "chapters": chapters}

    # graph mirrors (the relational tables already hold these)
    async def record_connection(self, **_: Any) -> None:
        return None

    async def record_lock_event(self, **_: Any) -> None:
        return None


def _neo_dt(v: Any) -> str | None:
    if v is None:
        return None
    native = v.to_native() if hasattr(v, "to_native") else v
    return iso(native) if isinstance(native, datetime) else str(native)


def _lucene(words: list[str]) -> str:
    return " OR ".join(re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", w) + "*" for w in words)


class Neo4jPalace:
    """The graph store from the spec (§6.4/§7). Needs `pip install neo4j` and NEO4J_URI/NEO4J_PASSWORD."""

    kind = "neo4j"

    def __init__(self, uri: str, user: str, password: str | None, database: str):
        from neo4j import AsyncGraphDatabase

        self._driver = AsyncGraphDatabase.driver(uri, auth=(user, password or ""))
        self._db = database
        self._ready = False

    async def _run(self, query: str, **params: Any) -> list[dict]:
        if not self._ready:
            await self._setup()
        async with self._driver.session(database=self._db) as s:
            result = await s.run(query, **params)
            return [r.data() async for r in result]

    async def _setup(self) -> None:
        self._ready = True
        stmts = [f"CREATE CONSTRAINT pa_{lbl.lower()}_id IF NOT EXISTS FOR (n:{lbl}) REQUIRE n.id IS UNIQUE"
                 for lbl in ("User", "Session", "Conversation", "MemoryChapter", "MemoryNode", "CredentialLockEvent")]
        stmts += [
            "CREATE CONSTRAINT pa_app_key IF NOT EXISTS FOR (a:App) REQUIRE a.key IS UNIQUE",
            "CREATE CONSTRAINT pa_region_code IF NOT EXISTS FOR (r:Region) REQUIRE r.code IS UNIQUE",
            "CREATE INDEX pa_node_user IF NOT EXISTS FOR (n:MemoryNode) ON (n.userId, n.createdAt)",
            "CREATE FULLTEXT INDEX pa_memory_text IF NOT EXISTS FOR (n:MemoryNode) ON EACH [n.content, n.subjectsText]",
        ]
        async with self._driver.session(database=self._db) as s:
            for q in stmts:
                try:
                    await (await s.run(q)).consume()
                except Exception:  # noqa: BLE001
                    log.exception("neo4j schema statement failed: %s", q)

    @staticmethod
    def _chapter(ch: dict, conversation_id: str | None = None, node_count: int | None = None) -> dict:
        return {"id": ch["id"], "conversation_id": ch.get("conversationId", conversation_id),
                "conversation_title": ch.get("conversationTitle"), "heading": ch.get("heading"),
                "summary": ch.get("summary", ""), "sequence_no": ch.get("sequenceNo", 0),
                "created_at": _neo_dt(ch.get("createdAt")), "node_count": node_count}

    @staticmethod
    def _node(n: dict) -> dict:
        return {"id": n["id"], "chapter_id": n.get("chapterId"), "entity_type": n.get("entityType", "fact"),
                "content": n.get("content", ""), "subjects": list(n.get("subjects") or []),
                "source": n.get("source", "conversation"), "created_at": _neo_dt(n.get("createdAt"))}

    @staticmethod
    def _facts(facts: list[dict], source: str = "conversation") -> list[dict]:
        out = []
        for f in facts[:30]:
            content = str(f.get("content") or "").strip()[:1000]
            if not content:
                continue
            subjects = _clean_subjects(f.get("subjects"))
            et = str(f.get("entity_type") or "fact").lower()
            out.append({"id": new_id(), "entityType": et if et in ENTITY_TYPES else "fact", "content": content,
                        "subjects": subjects, "subjectsLower": [s.lower() for s in subjects],
                        "subjectsText": " ".join(subjects), "source": str(f.get("source") or source)[:40]})
        return out

    async def _link(self, user_id: str, ids: list[str]) -> None:
        if ids:
            await self._run(
                "UNWIND $ids AS nid MATCH (n:MemoryNode {id: nid}) "
                "MATCH (m:MemoryNode {userId: $userId}) WHERE m.chapterId <> n.chapterId "
                "AND any(s IN n.subjectsLower WHERE s IN m.subjectsLower) "
                "WITH n, m ORDER BY m.createdAt DESC WITH n, collect(m)[..3] AS ms "
                "UNWIND ms AS m MERGE (n)-[:RECALLED_FROM]->(m)", ids=ids, userId=user_id)

    async def add_chapter(self, *, user_id: str, conversation_id: str | None, conversation_title: str | None,
                          session_id: str | None, heading: str, summary: str, facts: list[dict],
                          started_at: datetime | None = None) -> dict:
        now = utcnow()
        params = {"userId": user_id, "sessionId": session_id or f"{user_id}:unknown", "conversationId": conversation_id,
                  "title": conversation_title, "chapterId": new_id(), "heading": heading[:200],
                  "summary": summary[:2000], "now": iso(now), "startedAt": iso(started_at or now),
                  "facts": self._facts(facts)}
        rows = await self._run(
            "MERGE (u:User {id: $userId}) "
            "MERGE (s:Session {id: $sessionId}) ON CREATE SET s.userId = $userId, s.startedAt = datetime($now) "
            "MERGE (u)-[:HAS_SESSION]->(s) "
            "MERGE (c:Conversation {id: $conversationId}) ON CREATE SET c.startedAt = datetime($startedAt) "
            "SET c.title = $title, c.lastMessageAt = datetime($now), c.sessionId = $sessionId, c.userId = $userId "
            "MERGE (s)-[:HAS_CONVERSATION]->(c) "
            "WITH c OPTIONAL MATCH (c)-[:HAS_CHAPTER]->(prev:MemoryChapter) "
            "WITH c, coalesce(max(prev.sequenceNo), 0) + 1 AS seq "
            "CREATE (ch:MemoryChapter {id: $chapterId, userId: $userId, conversationId: $conversationId, "
            "  conversationTitle: $title, heading: $heading, summary: $summary, sequenceNo: seq, "
            "  createdAt: datetime($now)}) "
            "CREATE (c)-[:HAS_CHAPTER]->(ch) "
            "WITH ch UNWIND (CASE WHEN size($facts) = 0 THEN [null] ELSE $facts END) AS f "
            "FOREACH (_ IN CASE WHEN f IS NULL THEN [] ELSE [1] END | "
            "  CREATE (ch)-[:CONTAINS]->(:MemoryNode {id: f.id, userId: $userId, chapterId: ch.id, "
            "    entityType: f.entityType, content: f.content, subjects: f.subjects, subjectsLower: f.subjectsLower, "
            "    subjectsText: f.subjectsText, source: f.source, createdAt: datetime($now)})) "
            "RETURN DISTINCT ch {.*} AS ch", **params)
        await self._link(user_id, [f["id"] for f in params["facts"]])
        ch = rows[0]["ch"] if rows else {"id": params["chapterId"], "heading": heading}
        nodes = [{**f, "chapterId": params["chapterId"], "createdAt": now} for f in params["facts"]]
        return {**self._chapter(ch, conversation_id, len(nodes)), "nodes": [self._node(n) for n in nodes]}

    async def remember(self, *, user_id: str, content: str, entity_type: str = "fact",
                       subjects: list[str] | None = None) -> dict:
        fact = self._facts([{"content": content, "entity_type": entity_type, "subjects": subjects or []}], "user")[0]
        now = iso(utcnow())
        rows = await self._run(
            "MERGE (u:User {id: $userId}) "
            "MERGE (u)-[:HAS_CHAPTER]->(ch:MemoryChapter {userId: $userId, heading: $heading, pinned: true}) "
            "ON CREATE SET ch.id = $chapterId, ch.summary = 'Facts saved on request.', ch.sequenceNo = 0, "
            "  ch.createdAt = datetime($now) "
            "CREATE (ch)-[:CONTAINS]->(n:MemoryNode {id: $f.id, userId: $userId, chapterId: ch.id, "
            "  entityType: $f.entityType, content: $f.content, subjects: $f.subjects, subjectsLower: $f.subjectsLower, "
            "  subjectsText: $f.subjectsText, source: 'user', createdAt: datetime($now)}) RETURN n {.*} AS n",
            userId=user_id, heading=PINNED_HEADING, chapterId=new_id(), now=now, f=fact)
        await self._link(user_id, [fact["id"]])
        return self._node(rows[0]["n"])

    async def toc(self, *, user_id: str, conversation_id: str | None = None, limit: int = 30) -> list[dict]:
        if conversation_id:
            rows = await self._run(
                "MATCH (c:Conversation {id: $cid})-[:HAS_CHAPTER]->(ch:MemoryChapter {userId: $userId}) "
                "OPTIONAL MATCH (ch)-[:CONTAINS]->(n:MemoryNode) "
                "RETURN ch {.*} AS ch, count(n) AS nodes ORDER BY ch.sequenceNo LIMIT $limit",
                cid=conversation_id, userId=user_id, limit=limit)
        else:
            rows = await self._run(
                "MATCH (ch:MemoryChapter {userId: $userId}) OPTIONAL MATCH (ch)-[:CONTAINS]->(n:MemoryNode) "
                "RETURN ch {.*} AS ch, count(n) AS nodes ORDER BY ch.createdAt DESC LIMIT $limit",
                userId=user_id, limit=limit)
        return [self._chapter(r["ch"], node_count=r["nodes"]) for r in rows]

    async def chapter(self, *, user_id: str, chapter_id: str) -> dict | None:
        rows = await self._run(
            "MATCH (ch:MemoryChapter {id: $id, userId: $userId}) OPTIONAL MATCH (ch)-[:CONTAINS]->(n:MemoryNode) "
            "WITH ch, n ORDER BY n.createdAt RETURN ch {.*} AS ch, collect(n {.*}) AS nodes",
            id=chapter_id, userId=user_id)
        if not rows:
            return None
        nodes = [self._node(n) for n in rows[0]["nodes"]]
        return {**self._chapter(rows[0]["ch"], node_count=len(nodes)), "nodes": nodes}

    async def recall(self, *, user_id: str, query: str, since: datetime | None = None, until: datetime | None = None,
                     limit: int = 10) -> list[dict]:
        words = keywords(query)
        if not words:
            return []
        rows = await self._run(
            "CALL db.index.fulltext.queryNodes('pa_memory_text', $q) YIELD node, score "
            "WHERE node.userId = $userId AND ($since IS NULL OR node.createdAt >= datetime($since)) "
            "AND ($until IS NULL OR node.createdAt <= datetime($until)) "
            "MATCH (ch:MemoryChapter)-[:CONTAINS]->(node) "
            "OPTIONAL MATCH (node)-[:RECALLED_FROM]->(rel:MemoryNode) "
            "WITH node, ch, score, collect(rel {.id, .content})[..3] AS related "
            "RETURN node {.*} AS node, ch {.*} AS ch, score, related "
            "ORDER BY score DESC, node.createdAt DESC LIMIT $limit",
            q=_lucene(words), userId=user_id, since=iso(since) if since else None,
            until=iso(until) if until else None, limit=limit)
        return [{"score": round(float(r["score"]), 3), "node": self._node(r["node"]), "related": r["related"],
                 "chapter": {"id": r["ch"]["id"], "heading": r["ch"].get("heading"),
                             "summary": r["ch"].get("summary", ""), "conversation_id": r["ch"].get("conversationId"),
                             "conversation_title": r["ch"].get("conversationTitle"),
                             "created_at": _neo_dt(r["ch"].get("createdAt"))}} for r in rows]

    async def update_node(self, *, user_id: str, node_id: str, content: str | None = None,
                          subjects: list[str] | None = None) -> dict | None:
        subs = _clean_subjects(subjects) if subjects is not None else None
        rows = await self._run(
            "MATCH (n:MemoryNode {id: $id, userId: $userId}) "
            "SET n.content = coalesce($content, n.content), n.subjects = coalesce($subjects, n.subjects), "
            "n.subjectsLower = coalesce($lower, n.subjectsLower), n.subjectsText = coalesce($text, n.subjectsText) "
            "RETURN n {.*} AS n",
            id=node_id, userId=user_id, content=content.strip()[:1000] if content is not None else None,
            subjects=subs, lower=[s.lower() for s in subs] if subs is not None else None,
            text=" ".join(subs) if subs is not None else None)
        return self._node(rows[0]["n"]) if rows else None

    async def delete_node(self, *, user_id: str, node_id: str) -> bool:
        rows = await self._run("MATCH (n:MemoryNode {id: $id, userId: $userId}) DETACH DELETE n RETURN count(*) AS c",
                               id=node_id, userId=user_id)
        return bool(rows and rows[0]["c"])

    async def delete_chapter(self, *, user_id: str, chapter_id: str) -> bool:
        rows = await self._run(
            "MATCH (ch:MemoryChapter {id: $id, userId: $userId}) OPTIONAL MATCH (ch)-[:CONTAINS]->(n:MemoryNode) "
            "DETACH DELETE n, ch RETURN count(*) AS c", id=chapter_id, userId=user_id)
        return bool(rows and rows[0]["c"])

    async def delete_conversation(self, *, user_id: str, conversation_id: str) -> int:
        rows = await self._run(
            "MATCH (ch:MemoryChapter {userId: $userId, conversationId: $cid}) RETURN count(ch) AS c",
            userId=user_id, cid=conversation_id)
        await self._run(
            "MATCH (:MemoryChapter {userId: $userId, conversationId: $cid})-[:CONTAINS]->(n:MemoryNode) "
            "DETACH DELETE n",
            userId=user_id, cid=conversation_id)
        await self._run(
            "MATCH (x {userId: $userId}) WHERE (x:MemoryChapter AND x.conversationId = $cid) "
            "OR (x:Conversation AND x.id = $cid) DETACH DELETE x", userId=user_id, cid=conversation_id)
        return int(rows[0]["c"]) if rows else 0

    async def wipe(self, *, user_id: str) -> int:
        """Forget everything remembered for the user. Sessions, app connections and lock audit stay."""
        rows = await self._run("MATCH (ch:MemoryChapter {userId: $userId}) RETURN count(ch) AS c", userId=user_id)
        await self._run(
            "MATCH (x {userId: $userId}) WHERE x:MemoryNode OR x:MemoryChapter OR x:Conversation DETACH DELETE x",
            userId=user_id)
        return int(rows[0]["c"]) if rows else 0

    async def export(self, *, user_id: str) -> dict:
        chapters = []
        for c in reversed(await self.toc(user_id=user_id, limit=100000)):
            full = await self.chapter(user_id=user_id, chapter_id=c["id"])
            if full:
                chapters.append(full)
        return {"store": self.kind, "exported_at": iso(utcnow()), "chapters": chapters}

    async def record_connection(self, *, user_id: str, session_id: str | None, app_id: str, app_name: str,
                                category: str, region: str, url: str, connected: bool) -> None:
        params = {"userId": user_id, "sessionId": session_id or f"{user_id}:unknown", "region": region,
                  "key": f"{region}:{app_id}", "appId": app_id, "name": app_name, "category": category, "url": url}
        await self._run(
            "MERGE (u:User {id: $userId}) MERGE (s:Session {id: $sessionId}) ON CREATE SET s.userId = $userId "
            "MERGE (u)-[:HAS_SESSION]->(s) "
            "MERGE (r:Region {code: $region}) "
            "MERGE (a:App {key: $key}) SET a.id = $appId, a.name = $name, a.category = $category, a.url = $url "
            "MERGE (a)-[:BELONGS_TO]->(r)", **params)
        if connected:
            await self._run("MATCH (s:Session {id: $sessionId}), (a:App {key: $key}) "
                            "MERGE (s)-[c:CONNECTED_TO]->(a) SET c.since = datetime()", **params)
        else:
            await self._run("MATCH (:Session {userId: $userId})-[c:CONNECTED_TO]->(:App {key: $key}) DELETE c",
                            **params)

    async def record_lock_event(self, *, user_id: str, event_id: str, app_id: str | None, region: str | None,
                                event_type: str, resolved: bool) -> None:
        await self._run(
            "MERGE (u:User {id: $userId}) "
            "MERGE (e:CredentialLockEvent {id: $id}) "
            "ON CREATE SET e.userId = $userId, e.appId = $appId, e.eventType = $type, e.occurredAt = datetime() "
            "SET e.resolved = $resolved MERGE (u)-[:LOCKED_BY]->(e) "
            "WITH e WHERE $appId IS NOT NULL AND $region IS NOT NULL "
            "MERGE (a:App {key: $key}) ON CREATE SET a.id = $appId MERGE (a)-[:REQUIRES_REAUTH]->(e)",
            userId=user_id, id=event_id, appId=app_id, type=event_type, resolved=resolved, region=region,
            key=f"{region}:{app_id}" if region and app_id else None)


_palace: SqlPalace | Neo4jPalace | None = None


def palace() -> SqlPalace | Neo4jPalace:
    global _palace
    if _palace is None:
        if settings.neo4j_uri:
            try:
                _palace = Neo4jPalace(settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password,
                                      settings.neo4j_database)
                log.info("memory palace: neo4j at %s", settings.neo4j_uri)
            except ImportError:
                log.error("NEO4J_URI is set but the neo4j driver is missing (pip install neo4j); using SQL palace")
                _palace = SqlPalace()
        else:
            _palace = SqlPalace()
    return _palace


def reset_palace() -> None:
    global _palace
    _palace = None


def window(days_back: float | None) -> datetime | None:
    return utcnow() - timedelta(days=float(days_back)) if days_back else None
