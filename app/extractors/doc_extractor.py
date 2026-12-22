import os
import re
import json
import logging
from collections import defaultdict
from typing import Any, Dict, List, Tuple

from azure.core.credentials import AzureKeyCredential
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeDocumentRequest

from app.core.config import settings

logger = logging.getLogger(__name__)

TEXTLIKE_MIMES = {
    "text/plain",
    "text/markdown",
    "text/csv",
    "text/html",
    "application/json",
    "application/xml",
}
TEXTLIKE_EXTS = {".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm", ".log"}

_di_client: DocumentIntelligenceClient | None = None


def _get_di_client() -> DocumentIntelligenceClient:
    global _di_client
    if _di_client is None:
        _di_client = DocumentIntelligenceClient(
            endpoint=settings.AZURE_DI_ENDPOINT,
            credential=AzureKeyCredential(settings.AZURE_DI_KEY),
        )
    return _di_client


def _ext(name: str) -> str:
    n = (name or "").lower()
    dot = n.rfind(".")
    return n[dot:] if dot != -1 else ""


def _guess_content_type(mime_type: str, file_name: str) -> str:
    m = (mime_type or "").lower().strip()
    ext = _ext(file_name)

    if ext == ".pdf":
        return "application/pdf"
    if ext == ".png":
        return "image/png"
    if ext in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if ext == ".tiff":
        return "image/tiff"
    if ext == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if ext == ".pptx":
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    if ext == ".xlsx":
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    return m or "application/octet-stream"


def _clean_cell(s: str) -> str:
    return (
        (s or "")
        .replace(" ", " ")
        .replace("\t", " ")
        .replace("\r", " ")
        .replace("\n", " ")
        .strip()
    )


def _assert_valid_pdf_if_needed(local_path: str, file_name: str):
    """Fail fast if the file is named .pdf but bytes are not a valid PDF."""
    if _ext(file_name) != ".pdf":
        return

    size = os.path.getsize(local_path)
    if size < 16:
        raise RuntimeError(f"Downloaded PDF too small ({size} bytes). Not a real PDF.")

    with open(local_path, "rb") as f:
        head = f.read(5)

    if head != b"%PDF-":
        with open(local_path, "rb") as f:
            peek = f.read(32).hex()
        raise RuntimeError(
            f"Downloaded file is not a valid PDF (missing %PDF- header). "
            f"size={size} first32_hex={peek}"
        )


def _read_text_file(
    path: str, mime: str, file_name: str
) -> List[Tuple[int, str]]:
    ext = _ext(file_name)
    with open(path, "rb") as f:
        raw = f.read()

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")

    m = (mime or "").lower()
    if ext == ".json" or m == "application/json":
        try:
            obj = json.loads(text)
            text = json.dumps(obj, ensure_ascii=False, indent=2)
        except Exception:
            pass

    if ext in {".html", ".htm"} or m == "text/html":
        text = re.sub(r"(?is)<script.*?>.*?</script>", " ", text)
        text = re.sub(r"(?is)<style.*?>.*?</style>", " ", text)
        text = re.sub(r"(?is)<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()

    return [(1, text.strip())] if text.strip() else []


def _table_to_json(table: Any) -> str:
    cells = getattr(table, "cells", None) or []
    if not cells:
        return ""

    rows = int(getattr(table, "row_count", 0) or 0)
    cols = int(getattr(table, "column_count", 0) or 0)
    if rows <= 0:
        rows = max((getattr(c, "row_index", 0) or 0) for c in cells) + 1
    if cols <= 0:
        cols = max((getattr(c, "column_index", 0) or 0) for c in cells) + 1

    grid = [["" for _ in range(cols)] for __ in range(rows)]
    for c in cells:
        r = int(getattr(c, "row_index", 0) or 0)
        cc = int(getattr(c, "column_index", 0) or 0)
        txt = _clean_cell(getattr(c, "content", "") or "")
        if 0 <= r < rows and 0 <= cc < cols:
            if not grid[r][cc] and txt:
                grid[r][cc] = txt

    payload = {"type": "table", "rows": grid}
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def analyze_with_document_intelligence(
    file_path: str, mime_type: str, file_name: str
) -> List[Tuple[int, str]]:
    """
    DI prebuilt-layout extraction.
    - bytes_source first; stream fallback on UnsupportedContent / InvalidRequest
    - page text from lines; fallback to result.content
    - tables tagged as [TABLE_JSON]{...}[/TABLE_JSON]
    - images ignored entirely
    """
    content_type = _guess_content_type(mime_type, file_name)
    logger.info(f"[DI] Starting analysis for '{file_name}' content_type={content_type}")
    client = _get_di_client()

    def _run_bytes() -> Any:
        with open(file_path, "rb") as f:
            raw = f.read()
        poller = client.begin_analyze_document(
            "prebuilt-layout",
            body=AnalyzeDocumentRequest(bytes_source=raw),
            content_type=content_type,
        )
        return poller.result()

    def _run_stream() -> Any:
        with open(file_path, "rb") as f:
            poller = client.begin_analyze_document(
                "prebuilt-layout",
                body=f,
                content_type=content_type,
            )
        return poller.result()

    try:
        result = _run_bytes()
    except Exception as e:
        msg = str(e)
        if (
            "UnsupportedContent" in msg
            or "Bad or unrecognizable request binary" in msg
            or "InvalidRequest" in msg
        ):
            logger.warning(
                f"DI bytes_source failed; retrying stream-based. "
                f"reason={type(e).__name__}: {e}"
            )
            result = _run_stream()
        else:
            raise

    # page text from lines
    page_texts: Dict[int, str] = {}
    for page_idx, page in enumerate(getattr(result, "pages", None) or []):
        lines: List[str] = []
        for ln in getattr(page, "lines", None) or []:
            c = getattr(ln, "content", None)
            if c:
                lines.append(str(c))
        txt = "\n".join(lines).strip()
        if txt:
            page_texts[page_idx + 1] = txt

    # tables by page
    tables_by_page: Dict[int, List[str]] = defaultdict(list)
    for t in getattr(result, "tables", None) or []:
        md = _table_to_json(t)
        if not md:
            continue
        brs = getattr(t, "bounding_regions", None) or []
        if brs:
            for br in brs:
                pn = getattr(br, "page_number", None)
                if pn:
                    tables_by_page[int(pn)].append(md)
        else:
            tables_by_page[1].append(md)

    # fallback to result.content when lines are empty
    if not page_texts:
        full = (getattr(result, "content", None) or "").strip()
        if full:
            page_texts[1] = full

    # merge: text + table blocks; images are ignored
    pages: List[Tuple[int, str]] = []
    all_page_nums = sorted(set(page_texts.keys()) | set(tables_by_page.keys()))

    for pn in all_page_nums:
        base = (page_texts.get(pn) or "").strip()
        tbls = tables_by_page.get(pn) or []
        blocks = []
        if base:
            blocks.append(base)
        if tbls:
            blocks.extend([f"[TABLE_JSON]{t}[/TABLE_JSON]" for t in tbls])
        merged = "\n".join(blocks).strip()
        if merged:
            pages.append((pn, merged))

    logger.info(f"[DI] Completed '{file_name}': {len(pages)} pages extracted, {sum(len(t) for t in tables_by_page.values())} tables")
    return pages


def _score_page_text(text: str) -> float:
    if not text or len(text) < 20:
        return 0.0
    words = text.split()
    if len(words) < 5:
        return 0.0
    garbage = sum(1 for ch in text if ch == "�" or ord(ch) < 9)
    if garbage / len(text) > 0.05:
        return 0.0
    avg_word_len = sum(len(w) for w in words) / len(words)
    if avg_word_len < 2 or avg_word_len > 15:
        return 0.3
    return 1.0


def _rows_to_table_json(rows: List[List[str]]) -> str:
    grid = [[_clean_cell(cell) for cell in row] for row in rows]
    return json.dumps({"type": "table", "rows": grid}, ensure_ascii=False, separators=(",", ":"))


def _extract_pdf_native(path: str) -> List[Tuple[int, str]]:
    import pdfplumber
    pages: List[Tuple[int, str]] = []
    with pdfplumber.open(path) as pdf:
        for page_idx, page in enumerate(pdf.pages):
            try:
                text = page.extract_text() or ""
                table_blocks: List[str] = []
                for raw_table in page.extract_tables() or []:
                    if raw_table:
                        tbl_json = _rows_to_table_json(raw_table)
                        table_blocks.append(f"[TABLE_JSON]{tbl_json}[/TABLE_JSON]")
                blocks = []
                if text.strip():
                    blocks.append(text.strip())
                blocks.extend(table_blocks)
                combined = "\n".join(blocks).strip()
                pages.append((page_idx + 1, combined))
            except Exception:
                pages.append((page_idx + 1, ""))
    return pages


def _extract_docx_native(path: str) -> List[Tuple[int, str]]:
    import docx
    from docx.oxml.ns import qn

    doc = docx.Document(path)

    # Walk body children in document order (paragraphs and tables are siblings).
    # Detect explicit page breaks; collapse to single page if none found.
    current_blocks: List[str] = []
    pages: List[Tuple[int, str]] = []
    page_num = 1
    found_explicit_break = False

    def _flush_page():
        nonlocal page_num
        combined = "\n".join(current_blocks).strip()
        if combined:
            pages.append((page_num, combined))
        page_num += 1
        current_blocks.clear()

    def _split_para_on_page_breaks(para_element) -> List[Tuple[str, bool]]:
        """
        Walk runs inside a paragraph element and split at <w:br w:type="page"/>.
        Returns list of (text_segment, is_followed_by_page_break).
        Text in <w:t> children of each <w:r> is collected; a page-break run
        triggers a new segment.
        """
        segments: List[Tuple[str, bool]] = []
        current: List[str] = []
        for run in para_element.iter(qn("w:r")):
            has_break = any(
                br.get(qn("w:type")) == "page"
                for br in run.iter(qn("w:br"))
            )
            for t in run.iter(qn("w:t")):
                val = (t.text or "").strip()
                if val:
                    current.append(val)
            if has_break:
                segments.append((" ".join(current), True))
                current = []
        # remaining text after last break (or the whole paragraph if no breaks)
        segments.append((" ".join(current), False))
        return segments

    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag

        if tag == qn("w:p"):
            segments = _split_para_on_page_breaks(child)
            for seg_text, followed_by_break in segments:
                if seg_text:
                    current_blocks.append(seg_text)
                if followed_by_break:
                    found_explicit_break = True
                    _flush_page()

        elif tag == qn("w:tbl"):
            tbl = docx.table.Table(child, doc)
            rows = [[_clean_cell(cell.text) for cell in row.cells] for row in tbl.rows]
            tbl_json = _rows_to_table_json(rows)
            current_blocks.append(f"[TABLE_JSON]{tbl_json}[/TABLE_JSON]")

    # Flush the last page
    _flush_page()

    # If no explicit page breaks were found, collapse everything back into a
    # single page so chunk_text handles splitting without artificial boundaries.
    if not found_explicit_break and pages:
        all_text = "\n".join(text for _, text in pages).strip()
        pages = [(1, all_text)] if all_text else []

    return pages


def _extract_pptx_native(path: str) -> List[Tuple[int, str]]:
    from pptx import Presentation
    prs = Presentation(path)
    pages: List[Tuple[int, str]] = []
    for slide_idx, slide in enumerate(prs.slides):
        text_parts: List[str] = []
        table_blocks: List[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = shape.text_frame.text.strip()
                if t:
                    text_parts.append(t)
            if shape.has_table:
                rows = [
                    [_clean_cell(cell.text) for cell in row.cells]
                    for row in shape.table.rows
                ]
                tbl_json = _rows_to_table_json(rows)
                table_blocks.append(f"[TABLE_JSON]{tbl_json}[/TABLE_JSON]")
        blocks = []
        if text_parts:
            blocks.append("\n".join(text_parts))
        blocks.extend(table_blocks)
        combined = "\n".join(blocks).strip()
        pages.append((slide_idx + 1, combined))
    return pages


def _merge_native_and_di(
    native_pages: List[Tuple[int, str]],
    di_pages: List[Tuple[int, str]],
    poor_pages: set,
) -> List[Tuple[int, str]]:
    _TABLE_RE = re.compile(r"\[TABLE_JSON\](.*?)\[/TABLE_JSON\]", re.DOTALL)

    native_map = {pn: text for pn, text in native_pages}
    di_map = {pn: text for pn, text in di_pages}
    all_pages = sorted(set(native_map) | set(di_map))

    result: List[Tuple[int, str]] = []
    for pn in all_pages:
        if pn in poor_pages:
            base_text = di_map.get(pn, "")
            # DI text already contains DI tables — no need to merge again
            result.append((pn, base_text))
            continue

        base_text = native_map.get(pn, "")

        # collect DI table blocks for this page, deduplicated by content hash
        di_text = di_map.get(pn, "")
        di_table_jsons = _TABLE_RE.findall(di_text)

        # collect table hashes already present in native text to avoid duplicates
        existing_hashes = {
            hash(m) for m in _TABLE_RE.findall(base_text)
        }

        extra_tables: List[str] = []
        for tbl_json in di_table_jsons:
            if hash(tbl_json) not in existing_hashes:
                extra_tables.append(f"[TABLE_JSON]{tbl_json}[/TABLE_JSON]")
                existing_hashes.add(hash(tbl_json))

        if extra_tables:
            base_text = (base_text + "\n" + "\n".join(extra_tables)).strip()

        if base_text:
            result.append((pn, base_text))

    return result


def extract_pages(
    file_path: str, mime_type: str, file_name: str
) -> Tuple[List[Tuple[int, str]], str]:
    ext = _ext(file_name)
    mime = (mime_type or "").lower()

    # Text-like files — direct read, no DI
    if mime in TEXTLIKE_MIMES or ext in TEXTLIKE_EXTS:
        return _read_text_file(file_path, mime, file_name), ""

    # DOCX — always native (always digital)
    if ext == ".docx":
        pages = _extract_docx_native(file_path)
        if pages and any(text.strip() for _, text in pages):
            return pages, ""
        return analyze_with_document_intelligence(file_path, mime, file_name), ""

    # PPTX — always native (always digital)
    if ext == ".pptx":
        pages = _extract_pptx_native(file_path)
        if pages and any(text.strip() for _, text in pages):
            return pages, ""
        return analyze_with_document_intelligence(file_path, mime, file_name), ""

    # Images — always DI (no native path)
    if ext in {".png", ".jpg", ".jpeg", ".tiff"} or mime.startswith("image/"):
        return analyze_with_document_intelligence(file_path, mime, file_name), ""

    # PDF — native-first with full DI fallback on any poor page
    if ext == ".pdf" or mime == "application/pdf":
        try:
            native_pages = _extract_pdf_native(file_path)
            logger.info(f"[extract_pages] Native PDF extraction: {len(native_pages)} pages from '{file_name}'")
        except Exception as e:
            logger.warning(f"[extract_pages] Native PDF extraction failed for '{file_name}', routing to DI. reason={type(e).__name__}: {e}")
            return analyze_with_document_intelligence(file_path, mime, file_name), ""

        if not native_pages:
            logger.info(f"[extract_pages] Native extraction returned 0 pages for '{file_name}', routing to DI")
            return analyze_with_document_intelligence(file_path, mime, file_name), ""

        poor_pages = {pn for pn, text in native_pages if _score_page_text(text) < 1.0}
        logger.info(
            f"[extract_pages] '{file_name}': {len(poor_pages)}/{len(native_pages)} pages scored poor "
            f"(poor_page_nums={sorted(poor_pages)})"
        )

        if not poor_pages:
            logger.info(f"[extract_pages] All pages clean for '{file_name}', using native extraction")
            return native_pages, ""

        # Any poor page → full DI for the entire document
        logger.info(
            f"[extract_pages] {len(poor_pages)} poor page(s) detected in '{file_name}', "
            f"routing entire document to DI"
        )
        try:
            di_pages = analyze_with_document_intelligence(file_path, mime, file_name)
            logger.info(f"[extract_pages] DI returned {len(di_pages)} pages for '{file_name}'")
            return di_pages, ""
        except Exception as e:
            logger.warning(
                f"[extract_pages] DI failed for '{file_name}', falling back to native pages "
                f"(quality may be poor). reason={type(e).__name__}: {e}"
            )
            return native_pages, f"DI failed: {type(e).__name__}: {e}"

    # Everything else — DI
    return analyze_with_document_intelligence(file_path, mime, file_name), ""


def chunk_text(text: str, max_chars: int = 2400, overlap: int = 250) -> List[str]:
    """Table-safe chunking. Strips [IMG_JSON] blocks before chunking."""
    t = (text or "").strip()
    if not t:
        return []

    # strip image blocks entirely
    t = re.sub(r"\[IMG_JSON\].*?\[/IMG_JSON\]", "", t, flags=re.DOTALL).strip()
    if not t:
        return []

    parts = re.split(
        r"(\[TABLE_JSON\].*?\[/TABLE_JSON\])",
        t,
        flags=re.DOTALL,
    )
    chunks: List[str] = []
    cur = ""

    def flush():
        nonlocal cur
        cur = cur.strip()
        if cur:
            chunks.append(cur)
        cur = ""

    for p in parts:
        if not p:
            continue

        if len(cur) + len(p) + 2 > max_chars and cur:
            flush()

        if len(p) > max_chars:
            if p.startswith("[TABLE_JSON]"):
                chunks.append(p.strip())
                continue

            i = 0
            while i < len(p):
                end = min(i + max_chars, len(p))
                seg = p[i:end].strip()
                if seg:
                    chunks.append(seg)
                if end == len(p):
                    break
                i = max(0, end - overlap)
            continue

        cur = (cur + "\n\n" + p).strip() if cur else p.strip()

    flush()
    return chunks
