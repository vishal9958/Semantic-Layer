"""
Schema Change Detection Module

Compares stored DatabaseContext against live schema to detect changes.
Uses heuristic rename detection for probable column renames.
"""
import uuid
from datetime import datetime
from typing import List, Dict, Set
from difflib import SequenceMatcher

from app.domain.connection.types import TableInfo, SchemaChange


class SchemaChangeDetector:
    """Detects schema changes between stored and live database schema."""

    @staticmethod
    def detect_changes(stored_tables: List[TableInfo], live_tables: List[TableInfo]) -> List[SchemaChange]:
        """
        Compare stored context against live schema and detect all changes.

        Returns list of SchemaChange objects ordered by severity (breaking first).
        """
        changes = []
        now = datetime.utcnow().isoformat()

        # Build lookup dicts (case-insensitive)
        stored_dict = {t.full_name.lower(): t for t in stored_tables}
        live_dict = {t.full_name.lower(): t for t in live_tables}

        stored_names = set(stored_dict.keys())
        live_names = set(live_dict.keys())

        # ─── STEP 1: Table-level diff ────────────────────────────────────────

        # New tables/views
        for name in live_names - stored_names:
            table = live_dict[name]
            is_view = table.object_type == "view"
            changes.append(SchemaChange(
                change_id=str(uuid.uuid4()),
                change_type="new_view" if is_view else "new_table",
                severity="additive",
                table_name=table.full_name,
                description=f"{'View' if is_view else 'Table'} '{table.full_name}' was added to the database",
                detected_at=now
            ))

        # Dropped tables/views
        for name in stored_names - live_names:
            table = stored_dict[name]
            is_view = table.object_type == "view"
            changes.append(SchemaChange(
                change_id=str(uuid.uuid4()),
                change_type="dropped_view" if is_view else "dropped_table",
                severity="breaking",
                table_name=table.full_name,
                description=f"{'View' if is_view else 'Table'} '{table.full_name}' no longer exists in the database",
                detected_at=now
            ))

        # ─── STEP 2-4: Column-level diff for tables that exist in both ───────

        for name in stored_names & live_names:
            stored_table = stored_dict[name]
            live_table = live_dict[name]

            column_changes = SchemaChangeDetector._detect_column_changes(
                stored_table, live_table, now
            )
            changes.extend(column_changes)

        # ─── STEP 5: Relationship diff ───────────────────────────────────────

        relationship_changes = SchemaChangeDetector._detect_relationship_changes(
            stored_tables, live_tables, now
        )
        changes.extend(relationship_changes)

        # Sort: breaking first, then additive, then informational
        severity_order = {"breaking": 0, "additive": 1, "informational": 2}
        changes.sort(key=lambda c: severity_order[c.severity])

        return changes

    @staticmethod
    def _detect_column_changes(
        stored_table: TableInfo,
        live_table: TableInfo,
        now: str
    ) -> List[SchemaChange]:
        """Detect column-level changes for a single table."""
        changes = []

        # Build column dicts keyed by LOWERCASE name (order-independent)
        stored_cols = {col.name.lower(): col for col in stored_table.columns}
        live_cols = {col.name.lower(): col for col in live_table.columns}

        stored_names = set(stored_cols.keys())
        live_names = set(live_cols.keys())

        # Find candidates for drops and adds
        dropped_candidates = stored_names - live_names
        added_candidates = live_names - stored_names

        # ─── STEP 3: Heuristic rename detection ──────────────────────────────

        probable_renames = []  # [(old_name, new_name, confidence, old_col, new_col), ...]
        confirmed_drops = set()
        confirmed_adds = set()

        for dropped_name in dropped_candidates:
            old_col = stored_cols[dropped_name]
            best_match = None
            best_similarity = 0.0

            for added_name in added_candidates:
                if added_name in confirmed_adds:
                    continue

                new_col = live_cols[added_name]

                # Calculate name similarity
                similarity = SequenceMatcher(None, dropped_name, added_name).ratio()

                # Check if constraints match
                types_match = old_col.data_type.lower() == new_col.data_type.lower()
                nullable_match = old_col.is_nullable == new_col.is_nullable
                pk_match = old_col.is_primary_key == new_col.is_primary_key
                fk_match = old_col.is_foreign_key == new_col.is_foreign_key

                # Rename criteria: similarity >= 0.6 AND all constraints match
                if (similarity >= 0.6 and types_match and nullable_match and
                    pk_match and fk_match and similarity > best_similarity):
                    best_similarity = similarity
                    best_match = (added_name, new_col)

            if best_match:
                probable_renames.append((
                    dropped_name, best_match[0], best_similarity,
                    old_col, best_match[1]
                ))
                confirmed_drops.add(dropped_name)
                confirmed_adds.add(best_match[0])

        # Emit probable_rename changes
        for old_name, new_name, confidence, old_col, new_col in probable_renames:
            changes.append(SchemaChange(
                change_id=str(uuid.uuid4()),
                change_type="probable_rename",
                severity="breaking",
                table_name=stored_table.full_name,
                column_name=old_name,
                old_value=old_name,
                new_value=new_name,
                description=(
                    f"Column '{old_name}' may have been renamed to '{new_name}' — "
                    f"same type and constraints, {confidence*100:.0f}% name similarity"
                ),
                detected_at=now,
                rename_candidate=new_name,
                confidence=confidence
            ))

        # Emit actual drops (not part of renames)
        for dropped_name in dropped_candidates:
            if dropped_name not in confirmed_drops:
                changes.append(SchemaChange(
                    change_id=str(uuid.uuid4()),
                    change_type="dropped_column",
                    severity="breaking",
                    table_name=stored_table.full_name,
                    column_name=dropped_name,
                    description=f"Column '{dropped_name}' was removed from table '{stored_table.full_name}'",
                    detected_at=now
                ))

        # Emit actual adds (not part of renames)
        for added_name in added_candidates:
            if added_name not in confirmed_adds:
                new_col = live_cols[added_name]
                changes.append(SchemaChange(
                    change_id=str(uuid.uuid4()),
                    change_type="new_column",
                    severity="additive",
                    table_name=stored_table.full_name,
                    column_name=added_name,
                    new_value=new_col.data_type,
                    description=f"Column '{added_name}' ({new_col.data_type}) was added to table '{stored_table.full_name}'",
                    detected_at=now
                ))

        # ─── STEP 4: Property changes for columns that exist in both ────────

        for col_name in stored_names & live_names:
            old_col = stored_cols[col_name]
            new_col = live_cols[col_name]

            # Type changed
            if old_col.data_type.lower() != new_col.data_type.lower():
                changes.append(SchemaChange(
                    change_id=str(uuid.uuid4()),
                    change_type="type_changed",
                    severity="breaking",
                    table_name=stored_table.full_name,
                    column_name=col_name,
                    old_value=old_col.data_type,
                    new_value=new_col.data_type,
                    description=f"Column '{col_name}' in {stored_table.full_name} changed type from '{old_col.data_type}' to '{new_col.data_type}'",
                    detected_at=now
                ))

            # Nullable changed
            if old_col.is_nullable != new_col.is_nullable:
                changes.append(SchemaChange(
                    change_id=str(uuid.uuid4()),
                    change_type="constraint_changed",
                    severity="informational",
                    table_name=stored_table.full_name,
                    column_name=col_name,
                    old_value=str(old_col.is_nullable),
                    new_value=str(new_col.is_nullable),
                    description=f"Column '{col_name}' in {stored_table.full_name} nullability changed from {old_col.is_nullable} to {new_col.is_nullable}",
                    detected_at=now
                ))

            # PK status changed
            if old_col.is_primary_key != new_col.is_primary_key:
                changes.append(SchemaChange(
                    change_id=str(uuid.uuid4()),
                    change_type="constraint_changed",
                    severity="breaking",
                    table_name=stored_table.full_name,
                    column_name=col_name,
                    description=f"Column '{col_name}' in {stored_table.full_name} primary key status changed",
                    detected_at=now
                ))

            # FK status changed
            if old_col.is_foreign_key != new_col.is_foreign_key:
                changes.append(SchemaChange(
                    change_id=str(uuid.uuid4()),
                    change_type="constraint_changed",
                    severity="breaking",
                    table_name=stored_table.full_name,
                    column_name=col_name,
                    description=f"Column '{col_name}' in {stored_table.full_name} foreign key status changed",
                    detected_at=now
                ))

        return changes

    @staticmethod
    def _detect_relationship_changes(
        stored_tables: List[TableInfo],
        live_tables: List[TableInfo],
        now: str
    ) -> List[SchemaChange]:
        """Detect relationship changes (FK constraints only)."""
        changes = []

        # Build relationship sets for comparison
        def build_rel_set(tables: List[TableInfo]) -> Set[tuple]:
            rels = set()
            for table in tables:
                for fk in table.foreign_keys:
                    # Normalize to lowercase for comparison
                    rels.add((
                        table.full_name.lower(),
                        fk.from_column.lower(),
                        fk.to_table.lower(),
                        fk.to_column.lower()
                    ))
            return rels

        stored_rels = build_rel_set(stored_tables)
        live_rels = build_rel_set(live_tables)

        # New relationships
        for rel in live_rels - stored_rels:
            from_table, from_col, to_table, to_col = rel
            changes.append(SchemaChange(
                change_id=str(uuid.uuid4()),
                change_type="new_relationship",
                severity="additive",
                table_name=from_table,
                column_name=from_col,
                description=f"New foreign key: {from_table}.{from_col} → {to_table}.{to_col}",
                detected_at=now
            ))

        # Dropped relationships
        for rel in stored_rels - live_rels:
            from_table, from_col, to_table, to_col = rel
            changes.append(SchemaChange(
                change_id=str(uuid.uuid4()),
                change_type="dropped_relationship",
                severity="breaking",
                table_name=from_table,
                column_name=from_col,
                description=f"Foreign key removed: {from_table}.{from_col} → {to_table}.{to_col}",
                detected_at=now
            ))

        return changes
