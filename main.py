import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.ws_router import ws_router
from app.api.auth_router import router as auth_router
from app.api.workspace_router import router as workspace_router
from app.api.connection_router import router as connection_router
from app.api.schema_router import router as schema_router
from app.api.schema_monitor_router import router as schema_monitor_router
from app.api.ontology_router import router as ontology_router, public_router as ontology_public_router
from app.api.nl_to_sql_router import router as nl_to_sql_router, stream_router as nl_to_sql_stream_router
from app.api.mcp_router import router as mcp_router
from app.api.why_rules_router import router as why_rules_router
from app.api.dimensions_router import router as dimensions_router
from app.api.calendar_router import router as calendar_router
from app.api.document_router import router as document_router
from app.api.nl_to_doc_router import router as nl_to_doc_router
from app.api.anomaly_router import router as anomaly_router
from app.api.anomaly_insights_router import router as anomaly_insights_router
from app.core.cache import context_cache
from app.core.config import settings
from app.search.client import azure_search_client

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("EDI Semantic Layer API starting up...")
    context_cache.warm_up()
    try:
        await azure_search_client.create_indexes()
        azure_search_client.warm_up()
    except Exception as e:
        logger.warning(f"Azure AI Search startup failed (non-fatal): {e}")
    yield
    logger.info("EDI Semantic Layer API shutting down.")


def create_app() -> FastAPI:
    app = FastAPI(
        title="EDI Semantic Layer API",
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth_router)
    app.include_router(workspace_router)
    app.include_router(connection_router)
    app.include_router(schema_router)
    app.include_router(schema_monitor_router)
    app.include_router(ontology_router)
    app.include_router(ontology_public_router)
    app.include_router(nl_to_sql_router)
    app.include_router(nl_to_sql_stream_router)
    app.include_router(mcp_router)
    app.include_router(why_rules_router)
    app.include_router(dimensions_router)
    app.include_router(calendar_router)
    app.include_router(document_router)
    app.include_router(nl_to_doc_router)
    app.include_router(anomaly_router)
    app.include_router(anomaly_insights_router)
    app.include_router(ws_router)

    @app.get("/health", tags=["health"])
    async def health():
        return {"status": "ok"}

    return app


app = create_app()
