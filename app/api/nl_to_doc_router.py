import logging

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_active_workspace, get_current_user, get_db, require_workspace_viewer
from app.db.models.user import User
from app.domain.nl_to_doc.schemas import NLToDocAnswerResponse, NLToDocContextResponse, NLToDocRequest
from app.domain.nl_to_doc.service import build_doc_answer_for_question, build_doc_context_for_question

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/nl-to-doc",
    tags=["nl-to-doc"],
    dependencies=[Depends(require_workspace_viewer)],
)


@router.post("/context", response_model=NLToDocContextResponse)
def get_doc_context(
    workspace_id: str,
    body: NLToDocRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _workspace=Depends(get_active_workspace),
):
    result = build_doc_context_for_question(
        db=db,
        workspace_id=workspace_id,
        question=body.question,
        document_name=body.document_name,
    )
    return NLToDocContextResponse(
        question=result["question"],
        workspace_id=result["workspace_id"],
        documents=result["documents"],
        chunks=result["chunks"],
        tables=result["tables"],
        retrieval_meta=result["retrieval_meta"],
        semantic_context=result.get("semantic_context"),
        has_context=result["has_context"],
    )


@router.post("/answer", response_model=NLToDocAnswerResponse)
def nl_to_doc_answer(
    workspace_id: str,
    body: NLToDocRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _workspace=Depends(get_active_workspace),
):
    result = build_doc_answer_for_question(
        db=db,
        workspace_id=workspace_id,
        question=body.question,
        document_name=body.document_name,
    )
    return result
