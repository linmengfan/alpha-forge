"""Durable research jobs and immutable instruction versions in the shared stock database."""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import storage
from .db_names import apply_ddl

OWNER = "self-hosted-owner"  # Existing application authentication is single-owner, not multi-account.


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def event(kind, payload, job_id=None, conn=None):
    if conn is None:
        with storage.connect() as conn:
            return event(kind, payload, job_id, conn)
    conn.execute("INSERT INTO alpha_forge.agent_step_event(job_id,kind,payload) VALUES(%s,%s,%s)",
                 (job_id, kind, Jsonb(payload)))


def skills(conn=None, enabled=False):
    if conn is None:
        with storage.connect() as conn:
            return skills(conn, enabled)
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("""SELECT s.name,s.enabled,s.active_version AS version,a.digest,a.definition
            FROM alpha_forge.research_skill s JOIN alpha_forge.research_skill_artifact a
            ON a.name=s.name AND a.version=s.active_version WHERE (%s=false OR s.enabled) ORDER BY s.name""", (enabled,)).fetchall()


def save_skill(definition, expected, feedback_id=None):
    name = definition["name"]
    with storage.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(6712053020)")
        if feedback_id:
            feedback = conn.execute("""SELECT f.name,f.base_version,f.published_version FROM alpha_forge.trend_skill_feedback f
                JOIN alpha_forge.trend_job j ON j.id=f.job_id WHERE f.id=%s AND j.owner=%s FOR UPDATE OF f""", (feedback_id, OWNER)).fetchone()
            if not feedback or feedback[:2] != (name, expected) or feedback[2] is not None:
                raise HTTPException(409, "复盘草稿的目标版本已变化或已发布，请重新生成草稿")
        row = conn.execute("SELECT active_version FROM alpha_forge.research_skill WHERE name=%s FOR UPDATE", (name,)).fetchone()
        if (row[0] if row else 0) != expected:
            raise HTTPException(409, "Skill 版本已变化，请刷新后再保存")
        if not row:
            conn.execute("INSERT INTO alpha_forge.research_skill(name) VALUES(%s)", (name,))
        version = conn.execute("SELECT coalesce(max(version),0)+1 FROM alpha_forge.research_skill_artifact WHERE name=%s", (name,)).fetchone()[0]
        sha = digest(definition)
        conn.execute("INSERT INTO alpha_forge.research_skill_artifact VALUES(%s,%s,%s,%s,now())", (name, version, sha, Jsonb(definition)))
        conn.execute("UPDATE alpha_forge.research_skill SET active_version=%s WHERE name=%s", (version, name))
        if feedback_id:
            conn.execute("UPDATE alpha_forge.trend_skill_feedback SET published_version=%s WHERE id=%s", (version, feedback_id))
        event("skill_publish", {"name": name, "version": version, "digest": sha, "feedback_id": feedback_id}, conn=conn)
    return {"version": version, "digest": sha}


def skill_state(name, version, enabled, expected):
    with storage.connect() as conn:
        if not conn.execute("SELECT 1 FROM alpha_forge.research_skill_artifact WHERE name=%s AND version=%s", (name, version)).fetchone():
            raise HTTPException(404, "Skill 版本不存在")
        if not conn.execute("UPDATE alpha_forge.research_skill SET active_version=%s,enabled=%s WHERE name=%s AND active_version=%s RETURNING name",
                            (version, enabled, name, expected)).fetchone():
            raise HTTPException(409, "Skill 版本已变化")
        event("skill_state", {"name": name, "version": version, "enabled": enabled}, conn=conn)


def get_job(job_id, conn=None):
    if conn is None:
        with storage.connect() as conn:
            return get_job(job_id, conn)
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM alpha_forge.trend_job WHERE id=%s AND owner=%s", (job_id, OWNER)).fetchone()
    if not row:
        raise HTTPException(404, "任务不存在")
    return row


def create_job(request_id, payload):
    with storage.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(6712053021)")
        old = conn.execute("SELECT id FROM alpha_forge.trend_job WHERE owner=%s AND request_id=%s", (OWNER, request_id)).fetchone()
        if old:
            return get_job(old[0], conn)
        if conn.execute("SELECT count(*) FROM alpha_forge.trend_job WHERE status IN ('QUEUED','RUNNING')").fetchone()[0] >= 4:
            raise HTTPException(429, "已有四个研究任务，请等待完成")
        payload["skills"] = skills(conn, enabled=True)
        if len(payload["skills"]) > 40:
            raise HTTPException(422, "请将启用的 Skill 控制在 40 个以内")
        job_id = str(uuid4())
        conn.execute("INSERT INTO alpha_forge.trend_job(id,owner,request_id,status,payload) VALUES(%s,%s,%s,'QUEUED',%s)", (job_id, OWNER, request_id, Jsonb(payload)))
        event("created", {"question": payload["message"], "skills": [{"name": s["name"], "version": s["version"], "digest": s["digest"]} for s in payload["skills"]]}, job_id, conn)
        return get_job(job_id, conn)


def checkpoint(job_id, payload, status="RUNNING"):
    with storage.connect() as conn:
        updated = bool(conn.execute("UPDATE alpha_forge.trend_job SET payload=%s,status=%s,updated_at=now() WHERE id=%s AND owner=%s AND status='RUNNING' RETURNING id",
                                    (Jsonb(payload), status, job_id, OWNER)).fetchone())
        if updated:
            from .trend_reviews import materialize
            materialize(conn, job_id, payload)
        return updated


def initialize():
    from .trend_contract import BUILTINS
    with storage.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(6712053020)")
        conn.execute(apply_ddl(Path(__file__).with_name("trend_schema.sql").read_text(encoding="utf-8")))
        existing = {r[0] for r in conn.execute("SELECT name FROM alpha_forge.research_skill")}
        from .trend_reviews import backfill
        backfill(conn)
    for definition in BUILTINS:
        if definition["name"] not in existing:
            try:
                save_skill(definition, 0)
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
