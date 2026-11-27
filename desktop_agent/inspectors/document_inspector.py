"""Deep content inspectors for PDF, Word (.docx/.doc), spreadsheets, presentations, and text files."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

from desktop_agent.file_types import BINARY_STAT_CODE_EXTENSIONS, STAT_CODE_LABELS
from desktop_agent.models import InspectionResult

MAX_EXCERPT_CHARS = 2400


def _clean_text(text: str, max_chars: int = MAX_EXCERPT_CHARS) -> str:
    cleaned = re.sub(r"[ \t]+", " ", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip() + "..."
    return cleaned


def _decode_pdf_string_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="ignore")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="ignore")
    # Try UTF-8 first, then GBK, then Latin-1
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            decoded = raw.decode(enc)
            if decoded:
                return decoded
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="ignore")


def _unescape_pdf_literal(raw: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(raw)
    escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
    while i < n:
        ch = raw[i]
        if ch == 92 and i + 1 < n:  # backslash
            nxt = raw[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
            elif 48 <= nxt <= 55:  # octal \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(n, i + 4) and 48 <= raw[j] <= 55:
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
            elif nxt in (10, 13):
                i += 2
                if nxt == 13 and i < n and raw[i] == 10:
                    i += 1
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    return bytes(out)


def _parse_tounicode_cmaps(streams: list[bytes]) -> dict[int, str]:
    cmap: dict[int, str] = {}
    for blob in streams:
        if b"beginbfchar" not in blob and b"beginbfrange" not in blob:
            continue
        text = blob.decode("latin-1", errors="ignore")
        for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.DOTALL):
            for src_hex, dst_hex in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
                try:
                    code = int(src_hex, 16)
                    val = bytes.fromhex(dst_hex).decode("utf-16-be", errors="ignore")
                    if val:
                        cmap[code] = val
                except ValueError:
                    continue
        for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.DOTALL):
            for start_hex, end_hex, dst_hex in re.findall(
                r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block
            ):
                try:
                    start_c = int(start_hex, 16)
                    end_c = int(end_hex, 16)
                    dst_val = int(dst_hex, 16)
                    if end_c - start_c <= 512:
                        for offset in range(end_c - start_c + 1):
                            cmap[start_c + offset] = chr(dst_val + offset)
                except ValueError:
                    continue
    return cmap


def _decode_pdf_hex_token(hex_str: str, cmap: dict[int, str]) -> str:
    clean_hex = re.sub(r"\s+", "", hex_str)
    if len(clean_hex) % 2 == 1:
        clean_hex += "0"
    try:
        raw = bytes.fromhex(clean_hex)
    except ValueError:
        return ""
    if raw.startswith((b"\xfe\xff", b"\xff\xfe")):
        return _decode_pdf_string_bytes(raw)
    if cmap:
        # Try 2-byte glyph codes first, then 1-byte
        if len(raw) % 2 == 0 and len(raw) >= 2:
            chars = [cmap.get(int.from_bytes(raw[i : i + 2], "big"), "") for i in range(0, len(raw), 2)]
            joined = "".join(chars)
            if joined.strip():
                return joined
        chars_1 = [cmap.get(b, "") for b in raw]
        joined_1 = "".join(chars_1)
        if joined_1.strip():
            return joined_1
    return _decode_pdf_string_bytes(raw)


def _extract_pdf_pure_python(path: Path) -> tuple[dict[str, str], int | None, str]:
    """Pure-Python fallback PDF metadata + text extractor (bounded memory & runtime)."""
    start_ts = time.monotonic()
    file_size = path.stat().st_size
    if file_size > 6 * 1024 * 1024:
        # Read bounded head + tail for huge PDF ebooks/manuals to prevent memory/regex hangs
        with path.open("rb") as f:
            head = f.read(3 * 1024 * 1024)
            f.seek(max(0, file_size - 1024 * 1024))
            tail = f.read(1024 * 1024)
        data = head + b"\n" + tail
    else:
        data = path.read_bytes()
    meta: dict[str, str] = {}

    # Metadata keys in Info dictionary (bounded length to prevent backtracking)
    for field in ("Title", "Author", "Subject", "Keywords", "Creator"):
        m_lit = re.search(rf"/{field}\s*\(((?:\\.|[^\\()]){{0,400}})\)".encode("ascii"), data)
        if m_lit:
            val = _decode_pdf_string_bytes(_unescape_pdf_literal(m_lit.group(1))).strip()
            if val:
                meta[field.lower()] = val
            continue
        m_hex = re.search(rf"/{field}\s*<([0-9A-Fa-f\s]{{2,800}})>".encode("ascii"), data)
        if m_hex:
            try:
                raw_hex = bytes.fromhex(re.sub(r"\s+", "", m_hex.group(1).decode("ascii")))
                val = _decode_pdf_string_bytes(raw_hex).strip()
                if val:
                    meta[field.lower()] = val
            except ValueError:
                pass

    # Approximate page count
    page_matches = re.findall(rb"/Type\s*/Page\b(?!s)", data)
    page_count = len(page_matches) if page_matches else None

    # Decompress bounded number of text streams safely
    decompressed_streams: list[bytes] = []
    pos = 0
    stream_scanned = 0
    while stream_scanned < 45 and (time.monotonic() - start_ts) < 1.2:
        s_idx = data.find(b"stream", pos)
        if s_idx == -1:
            break
        nl = data.find(b"\n", s_idx)
        if nl == -1:
            break
        e_idx = data.find(b"endstream", nl + 1)
        if e_idx == -1:
            break
        pos = e_idx + 9
        stream_scanned += 1
        raw_stream = data[nl + 1 : e_idx].rstrip(b"\r\n")
        if not raw_stream or len(raw_stream) > 512_000:
            continue
        decompressed = None
        for wbits in (15, -15):
            try:
                decompressed = zlib.decompress(raw_stream, wbits)
                break
            except zlib.error:
                continue
        decompressed_streams.append(decompressed if decompressed is not None else raw_stream)

    cmap = _parse_tounicode_cmaps(decompressed_streams)

    chunks: list[str] = []
    for stream_bytes in decompressed_streams:
        if (time.monotonic() - start_ts) > 1.5:
            break
        if b"BT" not in stream_bytes and b"Tj" not in stream_bytes and b"TJ" not in stream_bytes:
            continue
        stream_str = stream_bytes[:300_000].decode("latin-1", errors="ignore")
        for bt_block in re.findall(r"BT(.*?)ET", stream_str, re.DOTALL):
            line_parts: list[str] = []
            for tok in re.finditer(
                r"\(((?:\\.|[^\\()]){0,500})\)\s*Tj|<([0-9A-Fa-f\s]{2,1000})>\s*Tj|\[([^\[\]]{1,2000})\]\s*TJ",
                bt_block,
                re.DOTALL,
            ):
                if tok.group(1) is not None:
                    txt = _decode_pdf_string_bytes(_unescape_pdf_literal(tok.group(1).encode("latin-1")))
                    if txt:
                        line_parts.append(txt)
                elif tok.group(2) is not None:
                    txt = _decode_pdf_hex_token(tok.group(2), cmap)
                    if txt:
                        line_parts.append(txt)
                elif tok.group(3) is not None:
                    arr_content = tok.group(3)
                    for sub in re.finditer(r"\(((?:\\.|[^\\()]){0,500})\)|<([0-9A-Fa-f\s]{2,1000})>", arr_content, re.DOTALL):
                        if sub.group(1) is not None:
                            line_parts.append(
                                _decode_pdf_string_bytes(_unescape_pdf_literal(sub.group(1).encode("latin-1")))
                            )
                        elif sub.group(2) is not None:
                            line_parts.append(_decode_pdf_hex_token(sub.group(2), cmap))
            joined = "".join(line_parts).strip()
            if joined:
                chunks.append(joined)
        if sum(len(c) for c in chunks) > MAX_EXCERPT_CHARS * 2:
            break

    return meta, page_count, _clean_text("\n".join(chunks))


def inspect_pdf(path: Path) -> InspectionResult:
    """Inspect a PDF file using PyMuPDF/pypdf if installed, with pure-Python fallback."""
    clues: list[str] = []
    meta: dict[str, str] = {}
    page_count: int | None = None
    excerpt = ""
    backend = "pure_python_pdf"

    # Optional fitz (PyMuPDF)
    try:
        import fitz  # type: ignore

        backend = "pymupdf"
        doc = fitz.open(str(path))
        try:
            page_count = doc.page_count
            raw_meta = doc.metadata or {}
            for k in ("title", "author", "subject", "keywords"):
                if raw_meta.get(k):
                    meta[k] = str(raw_meta[k]).strip()
            texts = []
            for idx in range(min(5, doc.page_count)):
                texts.append(doc[idx].get_text("text"))
            excerpt = _clean_text("\n".join(texts))
        finally:
            doc.close()
    except ImportError:
        # Optional pypdf
        try:
            from pypdf import PdfReader  # type: ignore

            backend = "pypdf"
            reader = PdfReader(str(path))
            page_count = len(reader.pages)
            if reader.metadata:
                for src_k, dst_k in (("/Title", "title"), ("/Author", "author"), ("/Subject", "subject"), ("/Keywords", "keywords")):
                    val = reader.metadata.get(src_k)
                    if val:
                        meta[dst_k] = str(val).strip()
            texts = []
            for idx in range(min(5, len(reader.pages))):
                texts.append(reader.pages[idx].extract_text() or "")
            excerpt = _clean_text("\n".join(texts))
        except ImportError:
            meta, page_count, excerpt = _extract_pdf_pure_python(path)
    except Exception as exc:
        meta, page_count, excerpt = _extract_pdf_pure_python(path)
        clues.append(f"PyMuPDF 回退至内置解析器: {exc}")

    if meta.get("title"):
        clues.append(f"PDF 标题元数据: {meta['title']}")
    if meta.get("author"):
        clues.append(f"作者: {meta['author']}")
    if meta.get("subject"):
        clues.append(f"主题: {meta['subject']}")
    if page_count is not None:
        clues.append(f"页数: {page_count} 页")
    if excerpt:
        clues.append(f"正文提取成功 ({len(excerpt)} 字)")
    else:
        clues.append("未提取到可识别正文（可能是纯扫描图片型 PDF 或加密 PDF）")

    return InspectionResult(
        inspector_name=f"pdf_inspector ({backend})",
        success=True,
        title=meta.get("title") or path.stem,
        author=meta.get("author"),
        page_count=page_count,
        text_excerpt=excerpt,
        clues=clues,
    )


def inspect_docx(path: Path) -> InspectionResult:
    """Inspect Word .docx document (core metadata, headings, paragraphs, tables)."""
    clues: list[str] = []
    title: str | None = None
    author: str | None = None
    paragraphs: list[str] = []

    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "docProps/core.xml" in names:
                core_root = ET.fromstring(zf.read("docProps/core.xml"))
                for elem in core_root.iter():
                    tag = elem.tag.split("}")[-1].lower()
                    text_val = (elem.text or "").strip()
                    if not text_val:
                        continue
                    if tag == "title":
                        title = text_val
                        clues.append(f"文档标题属性: {title}")
                    elif tag == "creator":
                        author = text_val
                        clues.append(f"创建者: {author}")
                    elif tag == "subject":
                        clues.append(f"主题属性: {text_val}")

            if "word/document.xml" in names:
                doc_root = ET.fromstring(zf.read("word/document.xml"))
                w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                for p in doc_root.iter(f"{w_ns}p"):
                    runs = [t.text for t in p.iter(f"{w_ns}t") if t.text]
                    line = "".join(runs).strip()
                    if line:
                        paragraphs.append(line)
                    if sum(len(x) for x in paragraphs) > MAX_EXCERPT_CHARS * 2:
                        break
    except zipfile.BadZipFile:
        return inspect_legacy_doc(path)
    except Exception as exc:
        return InspectionResult(
            inspector_name="word_docx_inspector",
            success=False,
            title=path.stem,
            error=str(exc),
            clues=[f"DOCX 解析失败: {exc}"],
        )

    joined = _clean_text("\n".join(paragraphs))
    word_count = len(joined)
    if paragraphs:
        clues.append(f"首段内容: {paragraphs[0][:80]}")
    clues.append(f"提取段落数: {len(paragraphs)}")

    return InspectionResult(
        inspector_name="word_docx_inspector",
        success=True,
        title=title or (paragraphs[0][:80] if paragraphs else path.stem),
        author=author,
        word_count=word_count,
        text_excerpt=joined,
        clues=clues,
    )


def inspect_legacy_doc(path: Path) -> InspectionResult:
    """Best-effort text extraction from legacy binary .doc files."""
    clues: list[str] = ["旧版 Word 二进制格式 (.doc)"]
    try:
        raw = path.read_bytes()[:512_000]
        # Extract UTF-16LE readable segments (typical of Word 97-2003 Unicode streams)
        utf16_runs = re.findall(rb"(?:[\x20-\x7e\u4e00-\u9fff]|[^\x00]\x00){6,}", raw)
        segments: list[str] = []
        # Scan UTF-16LE Chinese & ASCII runs cleanly
        decoded_u16 = raw.decode("utf-16-le", errors="ignore")
        for seg in re.findall(r"[\u4e00-\u9fffA-Za-z0-9，。、“”：；（）()《》\-_.,!?\s]{8,}", decoded_u16):
            cleaned = re.sub(r"\s+", " ", seg).strip()
            if len(cleaned) >= 8 and not cleaned.startswith("Microsoft"):
                segments.append(cleaned)
        if not segments:
            # Fallback ASCII/GBK printable runs
            decoded_gbk = raw.decode("gbk", errors="ignore")
            for seg in re.findall(r"[\u4e00-\u9fffA-Za-z0-9，。：；\-_. ]{8,}", decoded_gbk):
                cleaned = re.sub(r"\s+", " ", seg).strip()
                if len(cleaned) >= 8:
                    segments.append(cleaned)
        excerpt = _clean_text("\n".join(segments[:40]))
        if excerpt:
            clues.append(f"提取可读片段 ({len(excerpt)} 字)")
        return InspectionResult(
            inspector_name="word_doc_legacy_inspector",
            success=True,
            title=path.stem,
            word_count=len(excerpt),
            text_excerpt=excerpt,
            clues=clues,
        )
    except Exception as exc:
        return InspectionResult(
            inspector_name="word_doc_legacy_inspector",
            success=False,
            title=path.stem,
            error=str(exc),
            clues=[f".doc 解析异常: {exc}"],
        )


def inspect_spreadsheet(path: Path) -> InspectionResult:
    """Inspect .xlsx / .xls / .csv spreadsheets."""
    ext = path.suffix.lower()
    clues: list[str] = []
    lines: list[str] = []

    try:
        if ext == ".csv":
            for enc in ("utf-8-sig", "gbk", "utf-8", "latin-1"):
                try:
                    raw = path.read_text(encoding=enc)
                    lines = raw.splitlines()[:25]
                    break
                except UnicodeDecodeError:
                    continue
            clues.append("CSV 表格文件")
        elif ext == ".xlsx":
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                clues.append(f"工作表: {', '.join(wb.sheetnames[:6])}")
                for sheet_name in wb.sheetnames[:3]:
                    ws = wb[sheet_name]
                    lines.append(f"[Sheet: {sheet_name}]")
                    for row_idx, row in enumerate(ws.iter_rows(values_only=True)):
                        if row_idx >= 15:
                            break
                        vals = [str(v).strip() for v in row[:10] if v is not None and str(v).strip()]
                        if vals:
                            lines.append(" | ".join(vals))
            finally:
                wb.close()
        elif ext == ".xls":
            import xlrd  # type: ignore

            book = xlrd.open_workbook(str(path), on_demand=True)
            clues.append(f"工作表: {', '.join(book.sheet_names()[:6])}")
            for s_idx in range(min(2, book.nsheets)):
                sh = book.sheet_by_index(s_idx)
                lines.append(f"[Sheet: {sh.name}]")
                for r in range(min(15, sh.nrows)):
                    vals = [str(sh.cell_value(r, c)).strip() for c in range(min(10, sh.ncols)) if str(sh.cell_value(r, c)).strip()]
                    if vals:
                        lines.append(" | ".join(vals))
    except Exception as exc:
        clues.append(f"表格读取降级: {exc}")

    excerpt = _clean_text("\n".join(lines))
    return InspectionResult(
        inspector_name="spreadsheet_inspector",
        success=True,
        title=path.stem,
        text_excerpt=excerpt,
        clues=clues,
    )


def inspect_pptx(path: Path) -> InspectionResult:
    """Inspect PowerPoint .pptx slide headings and text."""
    clues: list[str] = []
    slides_text: list[str] = []
    slide_count = 0
    try:
        with zipfile.ZipFile(path, "r") as zf:
            slide_files = sorted(
                n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)
            )
            slide_count = len(slide_files)
            clues.append(f"幻灯片页数: {slide_count} 页")
            a_ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            for sf in slide_files[:8]:
                root = ET.fromstring(zf.read(sf))
                texts = [t.text.strip() for t in root.iter(f"{a_ns}t") if t.text and t.text.strip()]
                if texts:
                    slides_text.append(f"[{Path(sf).stem}] " + " / ".join(texts[:12]))
    except Exception as exc:
        return InspectionResult(
            inspector_name="pptx_inspector",
            success=False,
            title=path.stem,
            error=str(exc),
            clues=[f"PPTX 解析失败: {exc}"],
        )

    return InspectionResult(
        inspector_name="pptx_inspector",
        success=True,
        title=path.stem,
        page_count=slide_count,
        text_excerpt=_clean_text("\n".join(slides_text)),
        clues=clues,
    )


def inspect_text_or_code(path: Path) -> InspectionResult:
    """Inspect plain text, markdown, config, source code, or statistical artifacts."""
    ext = path.suffix.lower() or "无后缀"
    if ext in BINARY_STAT_CODE_EXTENSIONS:
        desc = STAT_CODE_LABELS.get(ext, (f"代码与统计分析文件 ({ext})",))[0]
        return InspectionResult(
            inspector_name="stat_artifact_inspector",
            success=True,
            title=path.stem,
            text_excerpt="",
            clues=[f"代码与统计分析配套文件 ({ext})", f"格式识别: {desc}"],
        )

    clues: list[str] = [f"文本/代码文件 ({ext})"]
    text = ""
    try:
        raw = path.read_bytes()[:64_000]
        for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    except OSError as exc:
        return InspectionResult(
            inspector_name="text_inspector",
            success=False,
            title=path.stem,
            error=str(exc),
            clues=[f"读取失败: {exc}"],
        )

    excerpt = _clean_text(text)
    if excerpt:
        first_line = excerpt.splitlines()[0][:80]
        clues.append(f"首行内容: {first_line}")
    return InspectionResult(
        inspector_name="text_inspector",
        success=True,
        title=path.stem,
        word_count=len(excerpt),
        text_excerpt=excerpt,
        clues=clues,
    )
