"""
Recover a deleted workspace from a point-in-time-restored copy of the system DB.

Copies every row belonging to one workspace (workspace, members, sources,
connections, tables, ontology, rules, examples, anomaly data, ...) from the
RESTORED database into the LIVE database. Discovery is generic: it follows the
`workspace_id` column and foreign keys, so it does not need to know the schema.

Safe by default: runs as a DRY RUN. Nothing is written without --apply, and
--apply runs in a single transaction (all-or-nothing). Existing rows in the live
DB (same primary key) are never overwritten.

Usage (from the backend folder, with the venv active):

  set RESTORE_DB_HOST=semantic-intelligence-restore.mysql.database.azure.com
  set RESTORE_DB_USER=...
  set RESTORE_DB_PASSWORD=...
  set RESTORE_DB_NAME=edi-semantic-layer
  python scripts/recover_workspace.py eccd843e-181d-43a2-9c38-985a9d0a3c40            # dry run
  python scripts/recover_workspace.py eccd843e-181d-43a2-9c38-985a9d0a3c40 --apply    # write

The LIVE target is taken from the app's .env (SYSTEM_DB_*).
"""
import argparse
import os
import sys
from urllib.parse import quote_plus

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import MetaData, create_engine, select, and_, or_, tuple_  # noqa: E402

from app.core.config import settings  # noqa: E402

# Never copied: identity data that must already exist in the live DB.
SKIP_TABLES = {"users", "refresh_tokens", "user_api_keys", "alembic_version"}
CHUNK = 500


def _load_restore_vars_from_dotenv() -> None:
    """pydantic-settings doesn't export .env into os.environ, so read RESTORE_DB_* ourselves."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line.startswith("RESTORE_DB_") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def restore_url() -> str:
    _load_restore_vars_from_dotenv()
    host = os.environ["RESTORE_DB_HOST"]
    user = os.environ["RESTORE_DB_USER"]
    pwd = quote_plus(os.environ["RESTORE_DB_PASSWORD"])
    name = os.environ.get("RESTORE_DB_NAME", settings.SYSTEM_DB_NAME)
    port = os.environ.get("RESTORE_DB_PORT", "3306")
    return f"mysql+pymysql://{user}:{pwd}@{host}:{port}/{name}"


def chunks(seq, n=CHUNK):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("workspace_id")
    ap.add_argument("--apply", action="store_true", help="actually write to the live DB")
    args = ap.parse_args()
    ws_id = args.workspace_id

    src = create_engine(restore_url(), connect_args=settings.database_connect_args)
    dst = create_engine(settings.database_url, connect_args=settings.database_connect_args)
    print(f"RESTORED (read-only): {src.url.host}/{src.url.database}")
    print(f"LIVE (target):        {dst.url.host}/{dst.url.database}")
    if src.url.host == dst.url.host:
        print("ERROR: restore host equals live host. Restore to a NEW server first.")
        return 1

    smeta, dmeta = MetaData(), MetaData()
    smeta.reflect(src)
    dmeta.reflect(dst)

    if ws_id not in {r[0] for r in src.connect().execute(select(smeta.tables["workspaces"].c.id))}:
        print("ERROR: workspace not found in the restored DB. Restore to an earlier time.")
        return 1

    # ── 1. Discover rows to copy, in FK order ────────────────────────────────
    selected: dict[str, list[dict]] = {}   # table -> list of row dicts
    pk_sets: dict[str, set] = {}           # table -> set of pk tuples (single-col pk only used for FK matching)

    with src.connect() as sc:
        for table in smeta.sorted_tables:
            if table.name in SKIP_TABLES or table.name not in dmeta.tables:
                continue
            conds = []
            if "workspace_id" in table.c:
                conds.append(table.c.workspace_id == ws_id)
            if table.name == "workspaces":
                conds.append(table.c.id == ws_id)
            for fk in table.foreign_keys:
                parent = fk.column.table.name
                if parent == table.name or parent in SKIP_TABLES or parent not in selected:
                    continue
                if len(fk.column.table.primary_key.columns) != 1:
                    continue
                vals = [row[fk.column.name] for row in selected[parent]]
                for part in chunks(vals):
                    conds.append(fk.parent.in_(part)) if part else None
            if not conds:
                continue
            rows, seen = [], set()
            # Evaluate each condition separately (chunked IN lists), dedupe by PK.
            pk_cols = [c.name for c in table.primary_key.columns]
            for cond in conds:
                for r in sc.execute(select(table).where(cond)).mappings():
                    key = tuple(r[c] for c in pk_cols)
                    if key not in seen:
                        seen.add(key)
                        rows.append(dict(r))
            if rows:
                selected[table.name] = rows

    print("\nRows found in restored DB:")
    for name, rows in selected.items():
        print(f"  {name:32s} {len(rows)}")

    # ── 2. Insert into live, skipping existing PKs ───────────────────────────
    inserted_total = 0
    with dst.connect() as dc:
        trans = dc.begin()
        try:
            live_users = {r[0] for r in dc.execute(select(dmeta.tables["users"].c.id))}
            live_ws = {r[0] for r in dc.execute(select(dmeta.tables["workspaces"].c.id))}

            print("\nInserting:")
            for table in dmeta.sorted_tables:
                rows = selected.get(table.name)
                if not rows:
                    continue
                pk_cols = [c.name for c in table.primary_key.columns]
                common = set(table.c.keys())
                existing = set()
                if len(pk_cols) == 1:
                    pk = pk_cols[0]
                    for part in chunks([r[pk] for r in rows]):
                        existing |= {x[0] for x in dc.execute(select(table.c[pk]).where(table.c[pk].in_(part)))}
                else:
                    for part in chunks([tuple(r[c] for c in pk_cols) for r in rows]):
                        existing |= {tuple(x) for x in dc.execute(
                            select(*[table.c[c] for c in pk_cols]).where(
                                tuple_(*[table.c[c] for c in pk_cols]).in_(part)))}

                todo = []
                for r in rows:
                    key = r[pk_cols[0]] if len(pk_cols) == 1 else tuple(r[c] for c in pk_cols)
                    if key in existing:
                        continue
                    row = {k: v for k, v in r.items() if k in common}
                    # Dangling references to users / other workspaces: null them if allowed.
                    for fk in table.foreign_keys:
                        col, parent = fk.parent.name, fk.column.table.name
                        val = row.get(col)
                        if val is None:
                            continue
                        missing = (parent == "users" and val not in live_users) or \
                                  (parent == "workspaces" and val not in live_ws and val != ws_id)
                        if missing:
                            if not fk.parent.nullable:
                                raise RuntimeError(f"{table.name}.{col}={val} missing in live {parent} and not nullable")
                            print(f"  ! {table.name}.{col}: {val} not in live {parent}; setting NULL")
                            row[col] = None
                    todo.append(row)

                for part in chunks(todo):
                    dc.execute(table.insert(), part)
                inserted_total += len(todo)
                print(f"  {table.name:32s} +{len(todo)} (skipped {len(rows) - len(todo)} existing)")
                if table.name == "workspaces":
                    live_ws.add(ws_id)

            # Restore promoted_from_id on other workspaces that pointed here (SET NULL on delete).
            wst_s, wst_d = smeta.tables["workspaces"], dmeta.tables["workspaces"]
            with src.connect() as sc:
                children = [r[0] for r in sc.execute(
                    select(wst_s.c.id).where(wst_s.c.promoted_from_id == ws_id))]
            if children:
                res = dc.execute(
                    wst_d.update()
                    .where(and_(wst_d.c.id.in_(children), wst_d.c.promoted_from_id.is_(None)))
                    .values(promoted_from_id=ws_id))
                print(f"  workspaces.promoted_from_id relinked on {res.rowcount} workspace(s)")

            if args.apply:
                trans.commit()
                print(f"\nAPPLIED. {inserted_total} rows inserted into live DB.")
            else:
                trans.rollback()
                print(f"\nDRY RUN ONLY (rolled back). {inserted_total} rows would be inserted. Re-run with --apply.")
        except Exception:
            trans.rollback()
            raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
