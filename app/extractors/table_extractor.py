import re
import json
from dataclasses import dataclass, field
from typing import List, Tuple


@dataclass
class ExtractedTable:
    page: int
    table_index: int
    row_count: int
    col_count: int
    col_headers: List[str]
    grid: List[List[str]]
    raw_json: str


_TABLE_BLOCK_RE = re.compile(
    r"\[TABLE_JSON\](.*?)\[/TABLE_JSON\]", re.DOTALL
)


def extract_tables_from_pages(
    pages: List[Tuple[int, str]],
) -> Tuple[List[Tuple[int, str]], List[ExtractedTable]]:
    clean_pages: List[Tuple[int, str]] = []
    all_tables: List[ExtractedTable] = []

    for page_num, text in pages:
        table_idx = 0
        for m in _TABLE_BLOCK_RE.finditer(text):
            raw_json = m.group(1)
            try:
                parsed = json.loads(raw_json)
            except Exception:
                table_idx += 1
                continue

            grid: List[List[str]] = parsed.get("rows") or []
            row_count = len(grid)
            col_count = max((len(r) for r in grid), default=0)

            if grid:
                col_headers = [h for h in grid[0] if h]
            else:
                col_headers = []

            all_tables.append(
                ExtractedTable(
                    page=page_num,
                    table_index=table_idx,
                    row_count=row_count,
                    col_count=col_count,
                    col_headers=col_headers,
                    grid=grid,
                    raw_json=raw_json,
                )
            )
            table_idx += 1

        clean_text = _TABLE_BLOCK_RE.sub("", text).strip()
        clean_pages.append((page_num, clean_text))

    return clean_pages, all_tables


def generate_table_description(table: ExtractedTable) -> str:
    base = (
        f"Table on page {table.page} with {table.row_count} rows "
        f"and {table.col_count} columns."
    )
    if table.col_headers:
        cols = ", ".join(table.col_headers)
        return f"{base} Columns: {cols}"
    return base
