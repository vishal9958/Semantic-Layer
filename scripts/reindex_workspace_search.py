"""
Rebuild the Azure AI Search entries for a recovered workspace from the live DB
(terms, business rules, tribal knowledge, query examples, table descriptions).

Run AFTER scripts/recover_workspace.py --apply.

  python scripts/reindex_workspace_search.py eccd843e-181d-43a2-9c38-985a9d0a3c40

Unstructured documents (uploaded files / their chunks) are NOT handled here:
the delete also removed their blobs. See the notes from the recovery session.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db.session import SessionLocal  # noqa: E402
from app.domain.connection import crud as conn_crud  # noqa: E402
from app.domain.ontology import crud as onto  # noqa: E402
from app.domain.workspace import crud as ws_crud  # noqa: E402
from app.search.client import azure_search_client  # noqa: E402


def main(ws_id: str) -> None:
    db = SessionLocal()
    try:
        for t in onto.list_terms(db, ws_id):
            azure_search_client.upsert_term(ws_id, t)
        for r in onto.list_rules(db, ws_id):
            azure_search_client.upsert_rule(ws_id, r)
        for k in onto.list_tribal(db, ws_id):
            azure_search_client.upsert_tribal(ws_id, k)
        for e in onto.list_examples(db, ws_id):
            azure_search_client.upsert_example(ws_id, e)

        tables = []
        for source in ws_crud.list_sources(db, ws_id):
            conn = conn_crud.get_connection_by_workspace_source(db, source.id)
            if conn:
                tables += [conn_crud.deserialize_db_table(r)
                           for r in conn_crud.list_db_tables(db, conn.id, ws_id)]
        azure_search_client.index_table_descriptions(ws_id, tables)
        print(f"Reindexed: {len(onto.list_terms(db, ws_id))} terms, {len(tables)} tables (+rules/tribal/examples).")
    finally:
        db.close()


if __name__ == "__main__":
    main(sys.argv[1])
