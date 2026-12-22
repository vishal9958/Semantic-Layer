import asyncio
import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import (
    ensure_workspace_active,
    ensure_workspace_member,
    get_current_user,
    get_db,
    get_optional_user,
    require_workspace_viewer_flex_np,
)
from app.db.models.user import User
from app.domain.mcp.schemas import (
    AutoContextResponse,
    AvailableSourcesResponse,
    DocumentSearchRequest,
    DocumentSearchResponse,
    MCPTokenRequest,
    MCPTokenResponse,
    MCPContextRequest,
    StructuredContextResponse,
    UnstructuredContextResponse,
)
from app.domain.mcp.service import (
    authenticate,
    build_auto_answer_stream,
    build_auto_context,
    build_structured_context_only,
    build_unstructured_context_only,
    get_available_sources,
    make_mcp_token,
    resolve_auth,
    search_documents,
)
from app.domain.workspace.crud import get_source


class AutoAnswerRequest(BaseModel):
    question: str
    workspace_id: str
    document_name: Optional[str] = None

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mcp", tags=["MCP"])


def _validate_source_id(db: Session, workspace_id: str, source_id: Optional[str]) -> None:
    """Rejects a source_id up front (404) if it doesn't exist, belongs to a
    different workspace, or isn't an unstructured (document) source — rather
    than silently retrieving nothing for the rest of the request."""
    if not source_id:
        return
    source = get_source(db, source_id)
    if source is None or source.workspace_id != workspace_id or source.source_type != "unstructured":
        raise HTTPException(status_code=404, detail="Source not found in this workspace")


@router.post("/token", response_model=MCPTokenResponse)
async def mcp_get_token(
    req: MCPTokenRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_optional_user),
):
    """
    Issue a 30-day MCP token. Three ways to authenticate:

    **Option A — Already logged in (Bearer token in Authorization header):**
    Send an empty body `{}` — the existing session token is used directly.

    **Option B — Local account:**
    ```json
    { "email": "user@company.com", "password": "..." }
    ```

    **Option C — Microsoft SSO:**
    ```json
    { "access_token": "<MSAL RS256 token>" }
    ```
    """
    if current_user is not None:
        # Already-authenticated user — skip re-authentication
        user = current_user
        user_id = str(user.id)
    else:
        user_id = authenticate(
            email=req.email,
            password=req.password,
            access_token=req.access_token,
            db=db,
        )
        from app.domain.auth.crud import get_user_by_id
        user = get_user_by_id(db, user_id)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

    token, expires_at = make_mcp_token(user_id)

    return MCPTokenResponse(
        mcp_token=token,
        expires_at=expires_at.isoformat(),
        user_id=user_id,
        email=user.email,
        name=getattr(user, "name", None) or "",
    )


@router.post("/context/structured", response_model=StructuredContextResponse)
async def mcp_context_structured(req: MCPContextRequest, db: Session = Depends(get_db)):
    """Return only the structured (SQL/KPI) context for a question."""
    user_id = resolve_auth(req.mcp_token, db)
    ensure_workspace_active(db, req.workspace_id)
    ensure_workspace_member(db, req.workspace_id, user_id)
    structured = await build_structured_context_only(db, req.workspace_id, req.question)
    return StructuredContextResponse(
        question=req.question,
        workspace_id=req.workspace_id,
        structured_context=structured,
    )


@router.post("/context/unstructured", response_model=UnstructuredContextResponse)
async def mcp_context_unstructured(req: MCPContextRequest, db: Session = Depends(get_db)):
    """Return only the unstructured (document) context for a question.
    Optional source_id restricts retrieval to that one source's documents."""
    user_id = resolve_auth(req.mcp_token, db)
    ensure_workspace_active(db, req.workspace_id)
    ensure_workspace_member(db, req.workspace_id, user_id)
    _validate_source_id(db, req.workspace_id, req.source_id)
    unstructured = build_unstructured_context_only(
        db, req.workspace_id, req.question, document_name=req.document_name, source_id=req.source_id,
    )
    return UnstructuredContextResponse(
        question=req.question,
        workspace_id=req.workspace_id,
        unstructured_context=unstructured,
    )


@router.post("/context/auto", response_model=AutoContextResponse)
async def mcp_context_auto(req: MCPContextRequest, db: Session = Depends(get_db)):
    """Route the question to structured or unstructured source via LLM, return
    that source's context. Optional source_id restricts unstructured retrieval
    to that one source's documents (no effect if the question routes structured)."""
    user_id = resolve_auth(req.mcp_token, db)
    ensure_workspace_active(db, req.workspace_id)
    ensure_workspace_member(db, req.workspace_id, user_id)
    _validate_source_id(db, req.workspace_id, req.source_id)
    return await build_auto_context(
        db, req.workspace_id, req.question, document_name=req.document_name, source_id=req.source_id,
    )


@router.get("/context/sources", response_model=AvailableSourcesResponse)
def mcp_context_sources(
    workspace_id: str,
    db: Session = Depends(get_db),
    _role: str = Depends(require_workspace_viewer_flex_np),
):
    """Report which source types (structured/unstructured) are active in a
    workspace. Password-free auth (Bearer or mcp_token/API key only) — this
    is part of the /api/mcp/* surface, which never accepts email+password."""
    return get_available_sources(db, workspace_id)


@router.post("/documents/search", response_model=DocumentSearchResponse)
def search_workspace_documents(
    req: DocumentSearchRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_optional_user),
):
    """
    Search active documents in a workspace by filename (partial match).
    Auth: Bearer token in Authorization header **or** mcp_token in body.
    Empty `query` returns the 20 most recently uploaded documents.
    """
    user_id = str(current_user.id) if current_user is not None else resolve_auth(req.mcp_token, db)
    ensure_workspace_active(db, req.workspace_id)
    ensure_workspace_member(db, req.workspace_id, user_id)
    return search_documents(db, req.workspace_id, req.query or "")


@router.post("/answer/auto")
async def mcp_answer_auto_stream(
    body: AutoAnswerRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Stream the auto-routed answer as Server-Sent Events.

    Event types emitted in order:
    - ``routing``   — which source was chosen and confidence score
    - ``step``      — pipeline progress (table selection, SQL generation, doc retrieval, etc.)
    - ``token``     — incremental answer text (unstructured path only)
    - ``section``   — separator label when ambiguous (structured / unstructured)
    - ``result``    — final answer payload for the source that ran
    - ``error``     — if something fails mid-stream
    """
    ensure_workspace_active(db, body.workspace_id)
    ensure_workspace_member(db, body.workspace_id, current_user.id)
    queue: asyncio.Queue = asyncio.Queue()

    async def _run():
        await build_auto_answer_stream(
            db=db,
            workspace_id=body.workspace_id,
            question=body.question,
            queue=queue,
            document_name=body.document_name,
        )

    async def _event_stream():
        task = asyncio.create_task(_run())
        try:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield "data: " + json.dumps(event, default=str) + "\n\n"
        finally:
            task.cancel()

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Access-Control-Allow-Origin": "*",
        },
    )
