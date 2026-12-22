"""
Azure AI Search — TableInfo serialization helpers.
"""
import json
import logging

logger = logging.getLogger(__name__)


def _table_to_json(table) -> str:
    """Serialize a TableInfo to JSON for storage as a retrievable index field."""
    try:
        if hasattr(table, "model_dump"):
            data = table.model_dump()
        else:
            data = dict(table)
        data.pop("content_vector", None)
        return json.dumps(data, default=str)
    except Exception as e:
        logger.warning(f"_table_to_json failed: {e}")
        return "{}"


def _table_from_json(raw: str):
    """Rebuild a TableInfo from the stored JSON (used at query time)."""
    from app.domain.connection.types import TableInfo
    try:
        return TableInfo(**json.loads(raw or "{}"))
    except Exception as e:
        logger.warning(f"_table_from_json failed: {e}")
        return None
