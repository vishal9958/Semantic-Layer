"""
Database Schema Extractors
Supports: MySQL, PostgreSQL, SQL Server, Microsoft Fabric (Warehouse/Lakehouse)
"""
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, Tuple
import pyodbc
import sqlalchemy
import uuid
from sqlalchemy import create_engine, text, inspect
from sqlalchemy.pool import QueuePool
from app.domain.connection.types import ConnectionConfig, TableInfo, ColumnInfo, RelationshipInfo, DBType
import logging

logger = logging.getLogger(__name__)


class BaseExtractor(ABC):
    def __init__(self, config: ConnectionConfig):
        self.config = config
        self.engine = self._create_engine()

    @abstractmethod
    def _create_engine(self):
        pass

    @abstractmethod
    def get_tables(self) -> List[str]:
        pass

    @abstractmethod
    def get_table_info(self, table_name: str, schema: Optional[str] = None) -> TableInfo:
        pass

    @abstractmethod
    def get_sample_values(self, table_name: str, column_name: str, schema: Optional[str] = None, limit: int = 5) -> List[Any]:
        pass

    def get_sample_values_bulk(
        self, table_name: str, column_names: List[str], schema: Optional[str] = None,
        limit: int = 5, scan_rows: int = 200,
    ) -> Dict[str, List[Any]]:
        """
        Sample every column from ONE cheap `SELECT TOP/LIMIT n *` instead of one
        `SELECT DISTINCT ...` per column. Meant for views: a per-column DISTINCT
        forces the engine to evaluate the whole view each time (23 columns = 23
        full evaluations), which for a non-trivial view takes minutes and times
        the request out. Distinct non-null values are picked in Python from the
        first `scan_rows` rows. Columns with no non-null value in that window get [].
        """
        result: Dict[str, List[Any]] = {c: [] for c in column_names}
        try:
            stmt = (
                sqlalchemy.select(sqlalchemy.literal_column("*"))
                .select_from(sqlalchemy.table(table_name, schema=schema))
                .limit(scan_rows)
            )
            with self.engine.connect() as conn:
                rows = conn.execute(stmt).mappings().all()
        except Exception as e:
            logger.warning(f"bulk sample failed for {schema}.{table_name}: {e}")
            return result
        for row in rows:
            for c in column_names:
                bucket = result[c]
                if len(bucket) >= limit:
                    continue
                val = row.get(c)
                if val is None:
                    continue
                sval = str(val)
                if sval not in bucket:
                    bucket.append(sval)
        return result

    @abstractmethod
    def get_views(self) -> List[Tuple[str, Optional[str]]]:
        """Return list of (view_name, schema_name) tuples"""
        pass

    @abstractmethod
    def get_view_definition(self, view_name: str, schema: Optional[str] = None) -> Optional[str]:
        """Return the SQL definition of the view"""
        pass

    # Set True on an instance to make get_row_count return None without querying —
    # COUNT(*) over a complex view can take tens of seconds.
    skip_row_count: bool = False

    def get_row_count(self, table_name: str, schema: Optional[str] = None) -> int:
        if self.skip_row_count:
            return None
        try:
            full = f"{schema}.{table_name}" if schema else table_name
            with self.engine.connect() as conn:
                result = conn.execute(text(f"SELECT COUNT(*) FROM {full}"))
                return result.scalar() or 0
        except Exception:
            return -1

    def get_distinct_count(self, table_name: str, column_name: str, schema: Optional[str] = None) -> int:
        try:
            full = f"{schema}.{table_name}" if schema else table_name
            with self.engine.connect() as conn:
                result = conn.execute(text(f'SELECT COUNT(DISTINCT "{column_name}") FROM {full}'))
                return result.scalar() or 0
        except Exception:
            return -1

    def test_connection(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception as e:
            logger.error(f"Connection test failed: {e}")
            return False

    def close(self):
        if self.engine:
            self.engine.dispose()


class MySQLExtractor(BaseExtractor):
    def _create_engine(self):
        port = self.config.port or 3306
        url = (f"mysql+pymysql://{self.config.username}:{self.config.password}"
               f"@{self.config.host}:{port}/{self.config.database}")
        return create_engine(url, pool_pre_ping=True)

    def get_tables(self) -> List[Tuple[str, Optional[str]]]:
        with self.engine.connect() as conn:
            result = conn.execute(text(
                "SELECT TABLE_NAME, TABLE_SCHEMA FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = :db AND TABLE_TYPE = 'BASE TABLE'"
            ), {"db": self.config.database})
            return [(row[0], row[1]) for row in result]

    def get_table_info(self, table_name: str, schema: Optional[str] = None) -> TableInfo:
        schema = schema or self.config.database
        columns = []
        with self.engine.connect() as conn:
            col_result = conn.execute(text("""
                SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT,
                       CHARACTER_MAXIMUM_LENGTH, COLUMN_KEY, COLUMN_COMMENT
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table
                ORDER BY ORDINAL_POSITION
            """), {"schema": schema, "table": table_name})

            pks = set()
            fk_cols = set()

            pk_result = conn.execute(text("""
                SELECT COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE
                WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table
                AND CONSTRAINT_NAME = 'PRIMARY'
            """), {"schema": schema, "table": table_name})
            pks = {row[0] for row in pk_result}

            fk_result = conn.execute(text("""
                SELECT COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
                FROM information_schema.KEY_COLUMN_USAGE
                WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table
                AND REFERENCED_TABLE_NAME IS NOT NULL
            """), {"schema": schema, "table": table_name})
            fk_map = {row[0]: (row[1], row[2]) for row in fk_result}
            fk_cols = set(fk_map.keys())

            for row in col_result:
                col_name, data_type, nullable, default, max_len, col_key, comment = row
                col = ColumnInfo(
                    name=col_name,
                    data_type=data_type,
                    is_nullable=(nullable == "YES"),
                    is_primary_key=(col_name in pks),
                    is_foreign_key=(col_name in fk_cols),
                    default_value=str(default) if default else None,
                    max_length=max_len,
                    description=comment if comment else None,
                )
                columns.append(col)

        fk_relations = []
        for col_name, (ref_table, ref_col) in fk_map.items():
            fk_relations.append(RelationshipInfo(
                id=str(uuid.uuid4()),
                from_table=table_name, from_column=col_name,
                to_table=ref_table, to_column=ref_col,
                is_inferred=False
            ))

        row_count = self.get_row_count(table_name, schema)
        return TableInfo(
            schema_name=schema, table_name=table_name,
            full_name=f"{schema}.{table_name}",
            row_count=row_count, columns=columns,
            primary_keys=list(pks), foreign_keys=fk_relations
        )

    def get_sample_values(self, table_name: str, column_name: str, schema: Optional[str] = None, limit: int = 5) -> List[Any]:
        schema = schema or self.config.database
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text(
                    f"SELECT DISTINCT `{column_name}` FROM `{schema}`.`{table_name}` "
                    f"WHERE `{column_name}` IS NOT NULL LIMIT {limit}"
                ))
                return [str(row[0]) for row in result]
        except Exception:
            return []

    def get_views(self) -> List[Tuple[str, Optional[str]]]:
        with self.engine.connect() as conn:
            result = conn.execute(text(
                "SELECT TABLE_NAME, TABLE_SCHEMA FROM information_schema.VIEWS "
                "WHERE TABLE_SCHEMA = :db"
            ), {"db": self.config.database})
            return [(row[0], row[1]) for row in result]

    def get_view_definition(self, view_name: str, schema: Optional[str] = None) -> Optional[str]:
        schema = schema or self.config.database
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text(
                    "SELECT VIEW_DEFINITION FROM information_schema.VIEWS "
                    "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :view"
                ), {"schema": schema, "view": view_name})
                row = result.fetchone()
                return row[0] if row else None
        except Exception:
            return None


class PostgreSQLExtractor(BaseExtractor):
    def _create_engine(self):
        port = self.config.port or 5432
        url = (f"postgresql+psycopg2://{self.config.username}:{self.config.password}"
               f"@{self.config.host}:{port}/{self.config.database}")
        return create_engine(url, pool_pre_ping=True)

    def get_tables(self) -> List[Tuple[str, Optional[str]]]:
        with self.engine.connect() as conn:
            result = conn.execute(text("""
                SELECT tablename, schemaname FROM pg_tables
                WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
            """))
            return [(row[0], row[1]) for row in result]

    def get_table_info(self, table_name: str, schema: Optional[str] = "public") -> TableInfo:
        columns = []
        pks = set()
        fk_map = {}

        with self.engine.connect() as conn:
            pk_result = conn.execute(text("""
                SELECT a.attname FROM pg_index i
                JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
                JOIN pg_class c ON c.oid = i.indrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE i.indisprimary AND c.relname = :table AND n.nspname = :schema
            """), {"table": table_name, "schema": schema})
            pks = {row[0] for row in pk_result}

            fk_result = conn.execute(text("""
                SELECT kcu.column_name, ccu.table_name AS foreign_table, ccu.column_name AS foreign_col
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                    ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
                JOIN information_schema.constraint_column_usage ccu
                    ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema
                WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_name = :table AND tc.table_schema = :schema
            """), {"table": table_name, "schema": schema})
            fk_map = {row[0]: (row[1], row[2]) for row in fk_result}

            col_result = conn.execute(text("""
                SELECT c.column_name, c.data_type, c.is_nullable, c.column_default,
                       c.character_maximum_length, pgd.description
                FROM information_schema.columns c
                LEFT JOIN pg_catalog.pg_statio_all_tables st ON st.relname = c.table_name
                LEFT JOIN pg_catalog.pg_description pgd ON pgd.objoid = st.relid
                    AND pgd.objsubid = c.ordinal_position
                WHERE c.table_name = :table AND c.table_schema = :schema
                ORDER BY c.ordinal_position
            """), {"table": table_name, "schema": schema})

            for row in col_result:
                col_name, data_type, nullable, default, max_len, comment = row
                col = ColumnInfo(
                    name=col_name, data_type=data_type,
                    is_nullable=(nullable == "YES"),
                    is_primary_key=(col_name in pks),
                    is_foreign_key=(col_name in fk_map),
                    default_value=str(default) if default else None,
                    max_length=max_len,
                    description=comment,
                )
                columns.append(col)

        fk_relations = [
            RelationshipInfo(
                id=str(uuid.uuid4()),
                from_table=table_name, from_column=col,
                to_table=ref[0], to_column=ref[1],
                is_inferred=False
            )
            for col, ref in fk_map.items()
        ]
        row_count = self.get_row_count(table_name, schema)
        return TableInfo(
            schema_name=schema, table_name=table_name,
            full_name=f"{schema}.{table_name}",
            row_count=row_count, columns=columns,
            primary_keys=list(pks), foreign_keys=fk_relations
        )

    def get_sample_values(self, table_name: str, column_name: str, schema: Optional[str] = "public", limit: int = 5) -> List[Any]:
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text(
                    f'SELECT DISTINCT "{column_name}" FROM "{schema}"."{table_name}" '
                    f'WHERE "{column_name}" IS NOT NULL LIMIT {limit}'
                ))
                return [str(row[0]) for row in result]
        except Exception:
            return []

    def get_views(self) -> List[Tuple[str, Optional[str]]]:
        with self.engine.connect() as conn:
            result = conn.execute(text("""
                SELECT viewname, schemaname FROM pg_views
                WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
            """))
            return [(row[0], row[1]) for row in result]

    def get_view_definition(self, view_name: str, schema: Optional[str] = "public") -> Optional[str]:
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text("""
                    SELECT definition FROM pg_views
                    WHERE viewname = :view AND schemaname = :schema
                """), {"view": view_name, "schema": schema})
                row = result.fetchone()
                return row[0] if row else None
        except Exception:
            return None


class SQLServerExtractor(BaseExtractor):
    """
    Uses the creator pattern to build a raw pyodbc connection string,
    which correctly handles Azure SQL auth, driver version, and encryption
    without SQLAlchemy mangling the connection parameters.
    """

    def _build_odbc_string(self) -> str:
        driver = self.config.driver or "ODBC Driver 18 for SQL Server"
        port = self.config.port or 1433
        encrypt = "yes" if self.config.encrypt else "no"
        trust = "yes" if self.config.trust_server_certificate else "no"

        parts = [
            f"Driver={{{driver}}}",
            f"Server=tcp:{self.config.host},{port}",
            f"Database={self.config.database}",
            f"Uid={self.config.username}",
            f"Pwd={self.config.password}",
            f"Encrypt={encrypt}",
            f"TrustServerCertificate={trust}",
            "Connection Timeout=30",
        ]

        if self.config.authentication:
            parts.append(f"Authentication={self.config.authentication}")

        return ";".join(parts)

    def _create_engine(self):
        odbc_string = self._build_odbc_string()

        def creator():
            return pyodbc.connect(odbc_string, autocommit=True)

        return create_engine(
            "mssql+pyodbc://",
            creator=creator,
            poolclass=QueuePool,
            pool_size=5,
            max_overflow=10,
            pool_pre_ping=True,
            pool_recycle=3600,
            pool_timeout=30,
            echo=False,
        )

    def get_tables(self) -> List[Tuple[str, Optional[str]]]:
        with self.engine.connect() as conn:
            result = conn.execute(text("""
                SELECT TABLE_NAME, TABLE_SCHEMA FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_TYPE = 'BASE TABLE'
            """))
            return [(row[0], row[1]) for row in result]

    def get_table_info(self, table_name: str, schema: Optional[str] = "dbo") -> TableInfo:
        columns = []
        pks = set()
        fk_map = {}

        with self.engine.connect() as conn:
            pk_result = conn.execute(text("""
                SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                    ON kcu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
                AND kcu.TABLE_NAME = :table AND kcu.TABLE_SCHEMA = :schema
            """), {"table": table_name, "schema": schema})
            pks = {row[0] for row in pk_result}

            fk_result = conn.execute(text("""
                SELECT kcu.COLUMN_NAME, kcu2.TABLE_NAME, kcu2.COLUMN_NAME
                FROM INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS rc
                JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                    ON rc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
                JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu2
                    ON rc.UNIQUE_CONSTRAINT_NAME = kcu2.CONSTRAINT_NAME
                WHERE kcu.TABLE_NAME = :table AND kcu.TABLE_SCHEMA = :schema
            """), {"table": table_name, "schema": schema})
            fk_map = {row[0]: (row[1], row[2]) for row in fk_result}

            col_result = conn.execute(text("""
                SELECT c.COLUMN_NAME, c.DATA_TYPE, c.IS_NULLABLE, c.COLUMN_DEFAULT,
                       c.CHARACTER_MAXIMUM_LENGTH, CAST(ep.value AS NVARCHAR(MAX)) as description
                FROM INFORMATION_SCHEMA.COLUMNS c
                LEFT JOIN sys.extended_properties ep
                    ON ep.major_id = OBJECT_ID(c.TABLE_SCHEMA + '.' + c.TABLE_NAME)
                    AND ep.minor_id = c.ORDINAL_POSITION
                    AND ep.name = 'MS_Description'
                WHERE c.TABLE_NAME = :table AND c.TABLE_SCHEMA = :schema
                ORDER BY c.ORDINAL_POSITION
            """), {"table": table_name, "schema": schema})

            for row in col_result:
                col_name, data_type, nullable, default, max_len, comment = row
                col = ColumnInfo(
                    name=col_name, data_type=data_type,
                    is_nullable=(nullable == "YES"),
                    is_primary_key=(col_name in pks),
                    is_foreign_key=(col_name in fk_map),
                    default_value=str(default) if default else None,
                    max_length=max_len,
                    description=str(comment) if comment else None,
                )
                columns.append(col)

        fk_relations = [
            RelationshipInfo(
                id=str(uuid.uuid4()),
                from_table=table_name, from_column=col,
                to_table=ref[0], to_column=ref[1],
                is_inferred=False
            )
            for col, ref in fk_map.items()
        ]
        row_count = self.get_row_count(table_name, schema)
        return TableInfo(
            schema_name=schema, table_name=table_name,
            full_name=f"{schema}.{table_name}",
            row_count=row_count, columns=columns,
            primary_keys=list(pks), foreign_keys=fk_relations
        )

    def get_sample_values(self, table_name: str, column_name: str, schema: Optional[str] = "dbo", limit: int = 5) -> List[Any]:
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text(
                    f"SELECT DISTINCT TOP {limit} [{column_name}] FROM [{schema}].[{table_name}] "
                    f"WHERE [{column_name}] IS NOT NULL"
                ))
                return [str(row[0]) for row in result]
        except Exception:
            return []

    def get_views(self) -> List[Tuple[str, Optional[str]]]:
        with self.engine.connect() as conn:
            result = conn.execute(text("""
                SELECT TABLE_NAME, TABLE_SCHEMA FROM INFORMATION_SCHEMA.VIEWS
                WHERE TABLE_SCHEMA NOT IN ('sys', 'INFORMATION_SCHEMA', 'guest')
            """))
            return [(row[0], row[1]) for row in result]

    def get_view_definition(self, view_name: str, schema: Optional[str] = "dbo") -> Optional[str]:
        try:
            with self.engine.connect() as conn:
                # INFORMATION_SCHEMA.VIEWS.VIEW_DEFINITION is silently cut at 4000
                # chars; OBJECT_DEFINITION returns the full text.
                row = conn.execute(text(
                    "SELECT OBJECT_DEFINITION(OBJECT_ID(:fq))"
                ), {"fq": f"[{schema}].[{view_name}]"}).fetchone()
                if row and row[0]:
                    return row[0]
                result = conn.execute(text("""
                    SELECT VIEW_DEFINITION FROM INFORMATION_SCHEMA.VIEWS
                    WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :view
                """), {"schema": schema, "view": view_name})
                row = result.fetchone()
                return row[0] if row else None
        except Exception:
            return None


class FabricExtractor(SQLServerExtractor):
    """
    Fabric uses ActiveDirectoryServicePrincipal auth with Encrypt=Strict.
    The UID is the Service Principal (App) ID, PWD is the client secret.
    """

    def _build_odbc_string(self) -> str:
        driver = self.config.driver or "ODBC Driver 18 for SQL Server"
        port = self.config.port or 1433
        # Fabric always requires Strict encryption and no self-signed cert trust
        authentication = self.config.authentication or "ActiveDirectoryServicePrincipal"

        parts = [
            f"Driver={{{driver}}}",
            f"Server={self.config.host},{port}",
            f"Database={self.config.database}",
            f"UID={self.config.username}",
            f"PWD={self.config.password}",
            f"Authentication={authentication}",
            "Encrypt=Strict",
            "TrustServerCertificate=No",
            "Connection Timeout=50",
        ]

        return ";".join(parts)

    def _create_engine(self):
        odbc_string = self._build_odbc_string()

        def creator():
            return pyodbc.connect(odbc_string, autocommit=True)

        return create_engine(
            "mssql+pyodbc://",
            creator=creator,
            poolclass=QueuePool,
            pool_size=5,
            max_overflow=10,
            pool_pre_ping=True,
            pool_recycle=3600,
            pool_timeout=30,
            echo=False,
        )

    def get_tables(self) -> List[Tuple[str, Optional[str]]]:
        with self.engine.connect() as conn:
            result = conn.execute(text("""
                SELECT TABLE_NAME, TABLE_SCHEMA FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_TYPE = 'BASE TABLE'
            """))
            return [(row[0], row[1]) for row in result]

    def get_table_info(self, table_name: str, schema: Optional[str] = "dbo") -> TableInfo:
        columns = []
        pks = set()
        fk_map = {}
        with self.engine.connect() as conn:
            pk_result = conn.execute(text("""
                SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                    ON kcu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                WHERE tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
                AND kcu.TABLE_NAME = :table AND kcu.TABLE_SCHEMA = :schema
            """), {"table": table_name, "schema": schema})
            pks = {row[0] for row in pk_result}

            fk_result = conn.execute(text("""
                SELECT kcu.COLUMN_NAME, kcu2.TABLE_NAME, kcu2.COLUMN_NAME
                FROM INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS rc
                JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
                    ON rc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
                JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu2
                    ON rc.UNIQUE_CONSTRAINT_NAME = kcu2.CONSTRAINT_NAME
                WHERE kcu.TABLE_NAME = :table AND kcu.TABLE_SCHEMA = :schema
            """), {"table": table_name, "schema": schema})
            fk_map = {row[0]: (row[1], row[2]) for row in fk_result}

            col_result = conn.execute(text("""
                SELECT c.COLUMN_NAME, c.DATA_TYPE, c.IS_NULLABLE, c.COLUMN_DEFAULT,
                       c.CHARACTER_MAXIMUM_LENGTH, CAST(ep.value AS NVARCHAR(MAX)) as description
                FROM INFORMATION_SCHEMA.COLUMNS c
                LEFT JOIN sys.extended_properties ep
                    ON ep.major_id = OBJECT_ID(c.TABLE_SCHEMA + '.' + c.TABLE_NAME)
                    AND ep.minor_id = c.ORDINAL_POSITION
                    AND ep.name = 'MS_Description'
                WHERE c.TABLE_NAME = :table AND c.TABLE_SCHEMA = :schema
                ORDER BY c.ORDINAL_POSITION
            """), {"table": table_name, "schema": schema})

            for row in col_result:
                col_name, data_type, nullable, default, max_len, comment = row
                col = ColumnInfo(
                    name=col_name, data_type=data_type,
                    is_nullable=(nullable == "YES"),
                    is_primary_key=(col_name in pks),
                    is_foreign_key=(col_name in fk_map),
                    default_value=str(default) if default else None,
                    max_length=max_len,
                    description=str(comment) if comment else None,
                )
                columns.append(col)

        fk_relations = [
            RelationshipInfo(
                id=str(uuid.uuid4()),
                from_table=table_name, from_column=col,
                to_table=ref[0], to_column=ref[1],
                is_inferred=False
            )
            for col, ref in fk_map.items()
        ]
        row_count = self.get_row_count(table_name, schema)
        return TableInfo(
            schema_name=schema, table_name=table_name,
            full_name=f"{schema}.{table_name}",
            row_count=row_count, columns=columns,
            primary_keys=list(pks), foreign_keys=fk_relations
        )

    def get_sample_values(self, table_name: str, column_name: str, schema: Optional[str] = "dbo", limit: int = 5) -> List[Any]:
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text(
                    f"SELECT DISTINCT TOP {limit} [{column_name}] FROM [{schema}].[{table_name}] "
                    f"WHERE [{column_name}] IS NOT NULL"
                ))
                return [str(row[0]) for row in result]
        except Exception:
            return []


def get_extractor(config: ConnectionConfig) -> BaseExtractor:
    extractors = {
        DBType.mysql: MySQLExtractor,
        DBType.postgres: PostgreSQLExtractor,
        DBType.sqlserver: SQLServerExtractor,
        DBType.fabric: FabricExtractor,
    }
    cls = extractors.get(config.db_type)
    if not cls:
        raise ValueError(f"Unsupported DB type: {config.db_type}")
    return cls(config)