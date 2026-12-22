"""
MCP service layer: token creation/validation, auth resolution, context building.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

MCP_TOKEN_EXPIRE_DAYS = 30


def make_mcp_token(user_id: str) -> tuple[str, datetime]:
    """Create a signed 30-day HS256 JWT for MCP use. Returns (token, expires_at)."""
    from app.core.security import create_access_token
    expires_at = datetime.now(timezone.utc) + timedelta(days=MCP_TOKEN_EXPIRE_DAYS)
    token = create_access_token(
        data={"sub": user_id, "type": "mcp"},
        expires_delta=timedelta(days=MCP_TOKEN_EXPIRE_DAYS),
    )
    return token, expires_at


def validate_mcp_token(token: str, db: Session) -> str:
    """
    Validate an mcp_token JWT. Returns user_id or raises 401.

    A JWT is stateless — decoding it alone proves nothing about whether the
    account behind it is still active, unlike the Bearer session-token path
    (app.api.deps.get_current_user), which re-checks is_active from the DB on
    every request. Without this lookup, deactivating a user/service account
    would not actually revoke a still-unexpired mcp_token — it would keep
    working for up to 30 days. So this now does the same fresh DB check.
    """
    from jose import JWTError, jwt
    from app.core.config import settings
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != "mcp":
            raise HTTPException(
                status_code=401,
                detail="Invalid token type — use a token issued by /api/mcp/token",
            )
        user_id: str = payload.get("sub")
        if not user_id:
            raise HTTPException(status_code=401, detail="Token missing subject")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired MCP token")

    from app.db.models.user import User
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Account not found or deactivated")
    return user_id


def authenticate(
    email: Optional[str],
    password: Optional[str],
    access_token: Optional[str],
    db: Session,
) -> str:
    """
    Authenticate via Azure SSO token or email+password, for POST /api/mcp/token's
    one-time "log in to obtain a token" options B/C — a legitimate, one-shot use
    of a password/SSO token, distinct from using either as a standing per-call
    credential (which resolve_auth below no longer accepts; see api-key
    replacement in app/domain/auth/crud.py). Returns user_id.
    """
    from app.domain.auth.crud import authenticate_user, get_user_by_azure_oid, get_user_by_email, link_azure_oid

    if access_token:
        try:
            from app.services.azure_token_validator import AzureTokenValidator
            validator = AzureTokenValidator()
            claims = validator.validate_azure_token(access_token)
        except Exception as e:
            raise HTTPException(status_code=401, detail=f"Azure token validation failed: {e}")

        oid = claims.get("oid")
        email = claims.get("email") or claims.get("preferred_username", "")
        user = get_user_by_azure_oid(db, oid)
        if user is None:
            user = get_user_by_email(db, email)
            if user is None:
                raise HTTPException(
                    status_code=403,
                    detail="No account found for this email — ask an admin to create one first.",
                )
            user = link_azure_oid(db, user.id, oid)
        if not user.is_active:
            raise HTTPException(status_code=403, detail="Account is deactivated.")
        return str(user.id)

    elif email and password:
        user = authenticate_user(db, email, password)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid email or password")
        return str(user.id)

    else:
        raise HTTPException(
            status_code=400,
            detail="Provide either (email + password) or access_token",
        )


def resolve_mcp_token(mcp_token: str, db: Session) -> str:
    """
    Shared mcp_token resolution, used everywhere a caller may present either
    credential shape in this field: a session-style JWT (issued by POST
    /api/mcp/token) or a long-lived "sk_..." API key (issued by an admin via
    POST /api/auth/users/{user_id}/api-keys) — see app/api/deps.py's
    require_user_or_mcp_token, which also delegates here. Returns user_id.
    """
    if mcp_token.startswith("sk_"):
        from app.domain.auth.crud import resolve_api_key
        user_id = resolve_api_key(db, mcp_token)
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid, expired, or revoked API key")
        return user_id
    return validate_mcp_token(mcp_token, db)


def resolve_auth(mcp_token: Optional[str], db: Session) -> str:
    """
    Validate mcp_token (see resolve_mcp_token for the two shapes it accepts).
    The email+password fallback that used to live here was retired: it meant
    an external caller had to hold a real human's login password as a
    standing credential, with no way to scope or revoke it independently — an
    API key replaces that use case properly (instantly revocable, auditable
    via last_used_at). Returns user_id.
    """
    if not mcp_token:
        raise HTTPException(status_code=401, detail="Authentication required — provide mcp_token")
    return resolve_mcp_token(mcp_token, db)


def serialize_structured_context(raw_ctx: Dict[str, Any]) -> Dict[str, Any]:
    _meta = raw_ctx.get("_meta", {})

    def _table_name(t):
        return (
            f"{t.schema_name}.{t.table_name}" if getattr(t, "schema_name", None) else t.table_name
        )

    def _serialize_table(t):
        return {
            "full_name":       getattr(t, "full_name", None) or _table_name(t),
            "schema_name":     getattr(t, "schema_name", None),
            "table_name":      getattr(t, "table_name", ""),
            "description":     getattr(t, "description", None),
            "kpi_summary":     getattr(t, "kpi_summary", None),
            "business_domain": getattr(t, "business_domain", None),
            "row_count":       getattr(t, "row_count", None),
            "primary_keys":    getattr(t, "primary_keys", []) or [],
            "columns": [
                {
                    "name":           c.name,
                    "data_type":      c.data_type,
                    "description":    getattr(c, "description", None),
                    "is_primary_key": getattr(c, "is_primary_key", False),
                    "is_foreign_key": getattr(c, "is_foreign_key", False),
                    "is_nullable":    getattr(c, "is_nullable", True),
                }
                for c in (getattr(t, "columns", None) or [])
                if getattr(c, "is_active", True)
            ],
        }

    return {
        "selected_tables": [_serialize_table(t) for t in raw_ctx["selected_tables"]],
        "matched_terms": [
            {
                "term": t.term, "category": t.category, "definition": t.definition,
                "formula": getattr(t, "formula", None),
                "synonyms": getattr(t, "synonyms", []) or [],
            }
            for t in raw_ctx["matched_terms"]
        ],
        "business_rules": [
            {
                "rule_type": r.rule_type, "rule": r.rule,
                "applies_to": getattr(r, "applies_to", []) or [],
            }
            for r in raw_ctx["business_rules"]
        ],
        "matched_examples": [
            {
                "natural_language": e.natural_language, "sql": e.sql,
                "tags": getattr(e, "tags", []) or [],
            }
            for e in raw_ctx["matched_examples"]
        ],
        "tribal_knowledge": [
            {
                "title": tk.title, "content": tk.content, "scope": tk.scope,
                "time_range": getattr(tk, "time_range", None),
            }
            for tk in raw_ctx["tribal_knowledge"]
        ],
        "relationships": [
            {
                "from_table":      getattr(r, "from_table", ""),
                "from_column":     getattr(r, "from_column", ""),
                "to_table":        getattr(r, "to_table", ""),
                "to_column":       getattr(r, "to_column", ""),
                "join_instruction": getattr(r, "join_instruction", None),
            }
            for r in raw_ctx["relationships"]
        ],
        "tables_count":         _meta.get("tables_count", 0),
        "ontology_terms_count": _meta.get("ontology_terms_count", 0),
        # Present only when `settings.DETERMINISTIC_INTENT_EXTRACTION` is on
        # (build_query_context_deterministic) — absent (defaults below) otherwise.
        "kpis": [
            {"term": t.term, "definition": t.definition, "formula": getattr(t, "formula", None)}
            for t in raw_ctx.get("kpis", [])
        ],
        "dimensions": [
            {"term": t.term, "definition": t.definition}
            for t in raw_ctx.get("dimensions", [])
        ],
        "filters": raw_ctx.get("filters", []),
        "grain": raw_ctx.get("grain"),
        "time_period": raw_ctx.get("time_period"),
        "ranking": raw_ctx.get("ranking"),
        "unmatched": raw_ctx.get("unmatched", []),
        "unavailable_at_requested_grain": raw_ctx.get("unavailable_at_requested_grain", []),
    }


# ── Smart context routing helpers ─────────────────────────────────────────────

def _get_structured_kpi_signals(db: Session, workspace_id: str) -> list:
    from app.db.models.ontology import OntologyTermModel
    terms = (
        db.query(OntologyTermModel)
        .filter(
            OntologyTermModel.workspace_id == workspace_id,
            OntologyTermModel.is_active == True,
            OntologyTermModel.data_scope.in_(["structured", "both"]),
        )
        .all()
    )
    return [
        {"term": t.term, "category": t.category, "definition": t.definition}
        for t in terms
    ]


def _get_unstructured_doc_signals(db: Session, workspace_id: str) -> list:
    from app.domain.workspace.crud import list_sources
    from app.domain.document import crud as doc_crud
    sources = list_sources(db, workspace_id)
    unstructured_sources = [s for s in sources if getattr(s, "source_type", None) == "unstructured"]
    signals = []
    for src in unstructured_sources:
        for doc in doc_crud.list_documents_in_source(db, src.id):
            profile = doc_crud.get_profile(db, doc.id)
            if profile and profile.summary:
                signals.append({
                    "filename": doc.original_filename,
                    "doc_type": profile.doc_type,
                    "topics": doc_crud.topics_from_json(profile.topics_json),
                    "summary_snippet": (profile.summary or "")[:300],
                })
    return signals


def _has_unstructured_sources(db: Session, workspace_id: str) -> bool:
    from app.domain.workspace.crud import list_sources
    sources = list_sources(db, workspace_id)
    return any(getattr(s, "source_type", None) == "unstructured" for s in sources)


def _route_result(source: str, confidence: float, reasoning: str) -> Dict[str, Any]:
    return {"source": source, "confidence": confidence, "reasoning": reasoning}


def route_question_to_source(db: Session, workspace_id: str, question: str) -> Dict[str, Any]:
    """
    Decide which source(s) a question needs. Returns {source, confidence, reasoning}
    where source is "structured" | "unstructured" | "both".
    """
    structured_signals = _get_structured_kpi_signals(db, workspace_id)
    if not structured_signals:
        # Nothing to route against (no KPIs defined yet).
        return _route_result("structured", 1.0, "No structured KPIs defined in this workspace.")

    has_unstructured = _has_unstructured_sources(db, workspace_id)
    unstructured_signals = _get_unstructured_doc_signals(db, workspace_id) if has_unstructured else []

    if not unstructured_signals:
        # No documents to route to — the answer can only be structured, so skip the LLM call.
        return _route_result("structured", 1.0, "No unstructured documents in this workspace.")

    try:
        from app.core.config import settings
        from openai import AzureOpenAI
        client = AzureOpenAI(
            api_key=settings.AZURE_OPENAI_API_KEY,
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            api_version=settings.AZURE_OPENAI_API_VERSION,
        )
        kpi_list = "\n".join([
            f"- {s['term']} ({s['category']}): {s['definition']}"
            for s in structured_signals[:40]
        ]) or "None"
        doc_list = "\n".join([
            f"- {s['filename']} ({s['doc_type'] or 'unknown type'}): {s['summary_snippet']} | topics: {', '.join(s['topics'])}"
            for s in unstructured_signals[:20]
        ])
        prompt = (
            "A user asked a question in a business analytics workspace with two data sources:\n"
            "1. STRUCTURED — a SQL database queryable via defined KPIs/metrics.\n"
            "2. UNSTRUCTURED — uploaded documents (reports, specs, playbooks, etc).\n\n"
            f"Available KPIs (structured):\n{kpi_list}\n\n"
            f"Available documents (unstructured):\n{doc_list}\n\n"
            f"User question: \"{question}\"\n\n"
            "STEP 1 — Decide which source(s) the question needs:\n"
            "- \"structured\" if it asks for a metric/number/trend matching a KPI, and a document isn't "
            "needed to make the answer complete.\n"
            "- \"unstructured\" if it asks about explanations, architecture, processes, policies, or "
            "content matching a document's topic/summary, and structured data isn't needed.\n"
            "- \"both\" if the question needs a structured metric AND document content to be answered completely.\n"
            "When in doubt, default to structured.\n\n"
            "STEP 2 — Write \"reasoning\": if source is \"both\", it MUST explicitly number each part of the "
            "question and say which source it needs, in this exact shape (do not vary it):\n"
            "\"The question asks for (1) <first part, in your own words>, which <maps to/requires> "
            "<specific KPI(s)/table(s) name, or 'structured data'>, and (2) <second part>, which requires "
            "<unstructured/document content — name the topic/policy>; both sources are needed for a "
            "complete answer.\" Number every part this way, (1), (2), (3)... — never write a vague "
            "one-liner without saying which part needs which source. If source is \"structured\" or "
            "\"unstructured\" (not \"both\"), reasoning stays a plain one-sentence explanation.\n\n"
            "Abstract shape for a \"both\" reasoning string (illustrative placeholders only, not real "
            "data): \"The question asks for (1) <first part>, which maps to <KPI/table X>, and (2) <second "
            "part>, which requires <document/topic Y>; both sources are needed for a complete answer.\"\n\n"
            'Return JSON: {"source": "structured"|"unstructured"|"both", "confidence": float 0-1, "reasoning": "..."}'
        )
        resp = client.chat.completions.create(
            model=settings.AZURE_OPENAI_DEPLOYMENT,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0,
            max_tokens=600,
        )
        data = json.loads(resp.choices[0].message.content)
        source = data.get("source")
        if source not in ("structured", "unstructured", "both"):
            source = "structured"

        return _route_result(source, float(data.get("confidence", 0.5)), data.get("reasoning", ""))
    except Exception as e:
        logger.warning(f"[route_question_to_source] LLM routing failed, using heuristic: {e}")
        question_lower = question.lower()
        kpi_hit = any(s["term"].lower() in question_lower for s in structured_signals)
        topic_hit = any(
            any(t.lower() in question_lower for t in s["topics"])
            for s in unstructured_signals
        )
        if topic_hit and not kpi_hit:
            return _route_result("unstructured", 0.4, "Fallback: topic keyword match.")
        return _route_result("structured", 0.4, "Fallback: default to structured.")


async def build_structured_context_only(db: Session, workspace_id: str, question: str) -> Dict[str, Any]:
    from app.domain.nl_to_sql.service import build_query_context_only
    raw_ctx = await build_query_context_only(db=db, workspace_id=workspace_id, question=question, timeout=30.0)
    return serialize_structured_context(raw_ctx)


def build_unstructured_context_only(
    db: Session, workspace_id: str, question: str, document_name: Optional[str] = None,
    source_id: Optional[str] = None,
) -> Dict[str, Any]:
    from app.domain.nl_to_doc.service import build_doc_context_for_question
    return build_doc_context_for_question(
        db=db, workspace_id=workspace_id, question=question, document_name=document_name,
        source_id=source_id,
    )


AUTO_CONTEXT_CONFIDENCE_THRESHOLD = 0.6
# "both" is a stronger claim than picking one source, so it needs a higher bar —
# a wishy-washy "both" call collapses back to structured via the check below,
# same as a low-confidence single-source call already does.
BOTH_CONTEXT_CONFIDENCE_THRESHOLD = 0.75


def _build_unstructured_context_own_session(
    workspace_id: str, question: str, document_name: Optional[str], source_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Runs build_unstructured_context_only on its own fresh DB session, for use
    inside asyncio.to_thread. SQLAlchemy Session objects are not safe for
    concurrent use across threads — sharing the request's session between this
    thread-offloaded call and any concurrently-running structured context call
    (which uses the request's session on the event-loop thread) would risk
    corrupting the session's internal state.
    """
    from app.db.session import SessionLocal
    thread_db = SessionLocal()
    try:
        return build_unstructured_context_only(thread_db, workspace_id, question, document_name, source_id=source_id)
    finally:
        thread_db.close()


def _apply_confidence_thresholds(decision: Dict[str, Any]) -> tuple[str, str]:
    """Collapse a low-confidence routing decision to structured. Returns (source_used, reasoning)."""
    source_used = decision["source"]
    confidence = decision["confidence"]
    if source_used == "both" and confidence < BOTH_CONTEXT_CONFIDENCE_THRESHOLD:
        return "structured", (
            f"Low confidence for 'both' ({confidence}); defaulting to structured. "
            f"Original reasoning: {decision['reasoning']}"
        )
    if source_used != "both" and confidence < AUTO_CONTEXT_CONFIDENCE_THRESHOLD:
        return "structured", (
            f"Low routing confidence ({confidence}); defaulting to structured. "
            f"Original reasoning: {decision['reasoning']}"
        )
    return source_used, decision["reasoning"]


async def build_context_for_source(
    db: Session, workspace_id: str, question: str, source_used: str,
    document_name: Optional[str] = None, source_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieves context for the routed source(s), concurrently when source_used is "both"."""
    structured_task = (
        asyncio.create_task(build_structured_context_only(db, workspace_id, question))
        if source_used in ("structured", "both") else None
    )
    unstructured_task = (
        asyncio.create_task(asyncio.to_thread(
            _build_unstructured_context_own_session, workspace_id, question, document_name, source_id
        ))
        if source_used in ("unstructured", "both") else None
    )

    structured_context = await structured_task if structured_task else None
    unstructured_context = await unstructured_task if unstructured_task else None
    return {"structured_context": structured_context, "unstructured_context": unstructured_context}


async def build_auto_context(
    db: Session, workspace_id: str, question: str, document_name: Optional[str] = None,
    source_id: Optional[str] = None,
) -> Dict[str, Any]:
    decision = route_question_to_source(db, workspace_id, question)
    source_used, reasoning = _apply_confidence_thresholds(decision)

    dual = await build_context_for_source(
        db, workspace_id, question, source_used, document_name=document_name, source_id=source_id,
    )

    return {
        "question": question,
        "workspace_id": workspace_id,
        "source_used": source_used,
        "routing_reasoning": reasoning,
        "routing_confidence": decision["confidence"],
        "structured_context": dual["structured_context"],
        "unstructured_context": dual["unstructured_context"],
    }


def search_documents(db: Session, workspace_id: str, query: str) -> Dict[str, Any]:
    from app.domain.document import crud as doc_crud
    docs = doc_crud.search_documents_by_name(db, workspace_id, query)
    results = []
    for doc in docs:
        profile = doc_crud.get_profile(db, doc.id)
        results.append({
            "document_id": doc.id,
            "filename": doc.original_filename,
            "source_id": doc.source_id,
            "doc_type": profile.doc_type if profile else None,
            "page_count": profile.page_count if profile else None,
        })
    return {"workspace_id": workspace_id, "query": query, "results": results}


async def build_auto_answer_stream(
    db: Session,
    workspace_id: str,
    question: str,
    queue: Any,
    document_name: Optional[str] = None,
) -> None:
    """
    Runs the auto-answer pipeline and pushes SSE events onto `queue`.
    Structured path  → run_nl_to_sql (progress events already emitted) + result event.
    Unstructured path → doc retrieval event + streamed token events + result event.
    Low-confidence routing defaults to structured.
    Sentinel None is pushed when done.
    """
    import asyncio

    async def _run_structured(structured_question: str):
        from app.domain.nl_to_sql.service import run_nl_to_sql
        from app.domain.connection.crud import list_connections

        connections = list_connections(db, workspace_id)
        if not connections:
            await queue.put({"type": "error", "message": "No structured connections found for this workspace."})
            return

        connection_id = connections[0].id

        try:
            result = await asyncio.wait_for(
                run_nl_to_sql(
                    question=structured_question,
                    workspace_id=workspace_id,
                    connection_id=connection_id,
                    db=db,
                    progress_callback=queue.put,
                ),
                timeout=120.0,
            )
            await queue.put({"type": "result", "source": "structured", **result})
        except asyncio.TimeoutError:
            await queue.put({"type": "error", "message": "Structured query timed out after 120 seconds."})
        except Exception as e:
            logger.error(f"[build_auto_answer_stream] structured path failed: {e}", exc_info=True)
            await queue.put({"type": "error", "message": str(e)})

    async def _run_unstructured(answer_question: str):
        from app.domain.nl_to_doc.service import _build_llm_context_string, _fetch_unstructured_semantic_context
        from app.domain.nl_to_doc.generator import generate_answer_stream
        from app.db.session import SessionLocal

        def _build_ctx_own_session():
            # Own session — this runs via asyncio.to_thread and, in the "both"
            # case, concurrently with _run_structured() which uses `db` on the
            # event-loop thread. SQLAlchemy Session isn't safe for concurrent
            # cross-thread use, so this branch must not share that session.
            thread_db = SessionLocal()
            try:
                ctx = build_unstructured_context_only(
                    thread_db, workspace_id, answer_question, document_name
                )
                semantic_str = _fetch_unstructured_semantic_context(thread_db, workspace_id)["context_str"]
                return ctx, semantic_str
            finally:
                thread_db.close()

        try:
            ctx, semantic_str = await asyncio.to_thread(_build_ctx_own_session)
            await queue.put({
                "type": "step", "name": "doc_retrieval", "status": "done",
                "docs_found": len(ctx.get("documents", [])),
                "has_context": ctx["has_context"],
            })

            if not ctx["has_context"]:
                await queue.put({
                    "type": "result", "source": "unstructured",
                    "answer": "The provided documents do not contain enough information to answer this question.",
                    "documents": [],
                    "chunks": [],
                    "tables": [],
                })
                return

            llm_context = _build_llm_context_string(
                ctx["documents"], ctx["chunks"], ctx["tables"], semantic_str
            )

            full_answer = []
            async for token in generate_answer_stream(question=answer_question, context=llm_context):
                await queue.put({"type": "token", "content": token})
                full_answer.append(token)

            await queue.put({
                "type": "result", "source": "unstructured",
                "answer": "".join(full_answer),
                "documents": ctx.get("documents", []),
                "chunks": ctx.get("chunks", []),
                "tables": ctx.get("tables", []),
                "semantic_context": ctx.get("semantic_context"),
            })
        except Exception as e:
            logger.error(f"[build_auto_answer_stream] unstructured path failed: {e}", exc_info=True)
            await queue.put({"type": "error", "message": str(e)})

    try:
        if document_name:
            await queue.put({
                "type": "routing",
                "source": "unstructured",
                "confidence": 1.0,
                "reasoning": f"document_name='{document_name}' provided — bypassing router, answering from that document only.",
            })
            await _run_unstructured(question)
        else:
            decision = route_question_to_source(db, workspace_id, question)
            confidence = decision["confidence"]
            source_used, reasoning = _apply_confidence_thresholds(decision)

            await queue.put({
                "type": "routing",
                "source": source_used,
                "confidence": confidence,
                "reasoning": reasoning,
            })

            if source_used == "both":
                # Independent, concurrent — no cross-influence between the two
                # branches. Events from both interleave on the same queue; each
                # result event is already tagged by "source".
                await asyncio.gather(
                    _run_structured(question),
                    _run_unstructured(question),
                )
            elif source_used == "structured":
                await _run_structured(question)
            else:
                await _run_unstructured(question)

    except Exception as e:
        logger.error(f"[build_auto_answer_stream] routing failed: {e}", exc_info=True)
        await queue.put({"type": "error", "message": str(e)})
    finally:
        await queue.put(None)


def get_available_sources(db: Session, workspace_id: str) -> Dict[str, Any]:
    from app.domain.workspace.crud import list_sources
    sources = list_sources(db, workspace_id)
    structured_sources = [s for s in sources if getattr(s, "source_type", None) == "structured"]
    unstructured_sources = [s for s in sources if getattr(s, "source_type", None) == "unstructured"]
    has_structured = any(s.status == "active" for s in structured_sources)
    has_unstructured = any(s.status == "active" for s in unstructured_sources)
    return {
        "workspace_id": workspace_id,
        "has_structured": has_structured,
        "has_unstructured": has_unstructured,
        "structured_source_count": len(structured_sources),
        "unstructured_source_count": len(unstructured_sources),
    }
