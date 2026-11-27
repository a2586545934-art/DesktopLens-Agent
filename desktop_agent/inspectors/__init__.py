"""Unified dispatcher for inspecting any DesktopItem by file kind."""

from __future__ import annotations

from pathlib import Path

from desktop_agent.file_types import ALL_TEXT_CODE_EXTENSIONS
from desktop_agent.inspectors.document_inspector import (
    inspect_docx,
    inspect_legacy_doc,
    inspect_pdf,
    inspect_pptx,
    inspect_spreadsheet,
    inspect_text_or_code,
)
from desktop_agent.inspectors.folder_inspector import inspect_folder
from desktop_agent.inspectors.shortcut_inspector import inspect_shortcut_or_exe
from desktop_agent.models import DesktopItem, InspectionResult, ItemKind


def detect_item_kind(path: Path, is_dir: bool) -> ItemKind:
    """Classify low-level item kind from filesystem entry and extension."""
    if is_dir:
        return "folder"
    ext = path.suffix.lower()
    if ext in {".lnk", ".appref-ms"}:
        return "software_shortcut"
    if ext == ".url":
        return "web_shortcut"
    if ext in {".exe", ".msi", ".bat", ".cmd"}:
        return "executable"
    if ext == ".pdf":
        return "pdf"
    if ext in {".docx", ".doc", ".rtf", ".odt"}:
        return "word"
    if ext in {".xlsx", ".xls", ".csv", ".ods"}:
        return "spreadsheet"
    if ext in {".pptx", ".ppt", ".odp"}:
        return "presentation"
    if ext in {
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico",
        ".cr2", ".nef", ".arw", ".dng", ".heic", ".heif", ".raw", ".raf", ".orf", ".rw2", ".tif", ".tiff", ".psd",
    }:
        return "image"
    if ext in {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz"}:
        return "archive"
    if ext in {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mp3", ".wav", ".flac", ".aac", ".ogg"}:
        return "media"
    if ext in ALL_TEXT_CODE_EXTENSIONS:
        return "text_code"
    return "other"


def inspect_desktop_item(item: DesktopItem) -> InspectionResult:
    """Run deep read-only inspection appropriate for the DesktopItem kind."""
    if item.kind == "system_shell":
        return InspectionResult(
            inspector_name="windows_shell_inspector",
            success=True,
            title=item.display_name,
            clues=["Windows 系统桌面固有图标（如回收站 / 此电脑）"],
            text_excerpt="系统桌面核心功能图标，建议保留在桌面左上角。",
        )
    if item.kind == "uwp_app":
        return InspectionResult(
            inspector_name="windows_uwp_inspector",
            success=True,
            title=item.display_name,
            clues=["Windows 商店 / UWP 桌面应用入口"],
            text_excerpt=f"通过 Windows 桌面视图识别到的应用入口：{item.display_name}。",
        )

    path = Path(item.path)
    if not path.exists():
        return InspectionResult(
            inspector_name="missing_item",
            success=False,
            title=item.display_name,
            error="目标路径不存在",
            clues=["路径不存在"],
        )

    kind = item.kind
    ext = path.suffix.lower()

    if kind == "folder":
        return inspect_folder(path)
    if kind in {"software_shortcut", "web_shortcut", "executable"}:
        return inspect_shortcut_or_exe(path)
    if kind == "pdf":
        return inspect_pdf(path)
    if kind == "word":
        if ext == ".docx":
            return inspect_docx(path)
        if ext == ".doc":
            return inspect_legacy_doc(path)
        return inspect_text_or_code(path)
    if kind == "spreadsheet":
        return inspect_spreadsheet(path)
    if kind == "presentation":
        return inspect_pptx(path)
    if kind == "text_code":
        return inspect_text_or_code(path)
    if kind == "image":
        clues = [f"图片/摄影素材 ({ext})"]
        if ext in {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"} and item.size_bytes <= 12 * 1024 * 1024:
            try:
                from PIL import Image  # type: ignore

                with Image.open(path) as img:
                    clues.append(f"分辨率: {img.width}×{img.height}")
            except Exception:
                pass
        return InspectionResult(
            inspector_name="image_inspector",
            success=True,
            title=item.display_name,
            clues=clues,
            text_excerpt=" | ".join(clues),
        )
    if kind == "archive":
        clues = [f"压缩归档文件 ({ext})"]
        excerpt = ""
        if ext == ".zip":
            try:
                import zipfile

                with zipfile.ZipFile(path, "r") as zf:
                    names = zf.namelist()[:20]
                    clues.append(f"内含 {len(zf.namelist())} 个条目")
                    excerpt = "压缩包内文件预览:\n" + "\n".join(names)
            except Exception as exc:
                clues.append(f"ZIP 读取异常: {exc}")
        return InspectionResult(
            inspector_name="archive_inspector",
            success=True,
            title=item.display_name,
            clues=clues,
            text_excerpt=excerpt or " | ".join(clues),
        )

    return InspectionResult(
        inspector_name="metadata_inspector",
        success=True,
        title=item.display_name,
        clues=[f"扩展名: {ext or '无'}", f"大小: {item.size_bytes} 字节"],
        text_excerpt="",
    )
