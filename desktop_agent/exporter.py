"""Standalone self-contained HTML exporter for DesktopAnalysisReport."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from desktop_agent.models import DesktopAnalysisReport

WEB_DIR = Path(__file__).resolve().parent / "web"


def _escape_inline_json(raw_json: str) -> str:
    return (
        raw_json.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def export_standalone_html(
    report: DesktopAnalysisReport,
    folder_reports: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Build a single self-contained interactive HTML snapshot with CSS, JS, and report JSON inlined."""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")

    merged_folders: dict[str, Any] = {}
    if report.folder_reports:
        merged_folders.update(report.folder_reports)
    if folder_reports:
        merged_folders.update(folder_reports)

    safe_json = _escape_inline_json(report.model_dump_json())
    safe_folders_json = _escape_inline_json(json.dumps(merged_folders, ensure_ascii=False))

    inline_data_script = (
        f"<script>window.__STANDALONE_REPORT__ = {safe_json};"
        f"window.__STANDALONE_FOLDERS__ = {safe_folders_json};</script>"
    )
    inline_app_script = f"<script>\n{js}\n</script>"

    html = html.replace('<link rel="stylesheet" href="/styles.css" />', f"<style>\n{css}\n</style>")
    html = html.replace("<!-- STANDALONE_DATA_PLACEHOLDER -->", inline_data_script)
    html = html.replace('<script src="/app.js"></script>', inline_app_script)
    return html
