import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_active_workspace, get_current_user, get_db, require_workspace_viewer
from app.db.models.user import User
from app.domain.nl_to_sql.schemas import NLToSQLRequest, NLToSQLResponse
from app.domain.nl_to_sql.service import run_nl_to_sql

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/connections/{connection_id}/query",
    tags=["nl-to-sql"],
    dependencies=[Depends(require_workspace_viewer)],
)

stream_router = APIRouter(
    prefix="/api/workspaces/{workspace_id}",
    tags=["nl-to-sql"],
    dependencies=[Depends(require_workspace_viewer)],
)


class NLToSQLStreamRequest(BaseModel):
    question: str
    connection_id: str


@router.post("", response_model=NLToSQLResponse)
async def nl_to_sql(
    workspace_id: str,
    connection_id: str,
    body: NLToSQLRequest,
    db: Session = Depends(get_db),
    _workspace=Depends(get_active_workspace),
):
    """Translate a natural-language question into SQL and return results + narrative."""
    try:
        result = await run_nl_to_sql(
            question=body.question,
            workspace_id=workspace_id,
            connection_id=connection_id,
            db=db,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"NL-to-SQL failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="NL-to-SQL processing failed")

    return NLToSQLResponse(
        question=result["question"],
        sql=result["sql"],
        results=result["results"],
        row_count=result["row_count"],
        narrative=result["narrative"],
        execution_error=result.get("execution_error"),
        context_used=result["context_used"],
        attempts=result["attempts"],
        execution_time_ms=result["execution_time_ms"],
    )


@stream_router.post("/nl-to-sql/stream")
async def nl_to_sql_stream(
    workspace_id: str,
    body: NLToSQLStreamRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _workspace=Depends(get_active_workspace),
):
    """Stream NL-to-SQL pipeline progress as Server-Sent Events."""
    queue: asyncio.Queue = asyncio.Queue()

    async def _run_query():
        try:
            result = await asyncio.wait_for(
                run_nl_to_sql(
                    question=body.question,
                    workspace_id=workspace_id,
                    connection_id=body.connection_id,
                    db=db,
                    progress_callback=queue.put,
                ),
                timeout=120.0,
            )
            await queue.put({"type": "result", **result})
        except asyncio.TimeoutError:
            await queue.put({"type": "error", "message": "Query timed out after 120 seconds"})
        except Exception as e:
            logger.error(f"NL-to-SQL stream failed: {e}", exc_info=True)
            await queue.put({"type": "error", "message": str(e)})
        finally:
            await queue.put(None)

    async def _event_stream():
        task = asyncio.create_task(_run_query())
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
