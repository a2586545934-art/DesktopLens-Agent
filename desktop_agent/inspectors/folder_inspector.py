"""Bounded, time-budgeted deep inspector for desktop folders (handles huge photo/media folders fast)."""

from __future__ import annotations

import os
import time
from collections import Counter
from pathlib import Path

from desktop_agent.inspectors.document_inspector import inspect_docx, inspect_pdf, inspect_text_or_code
from desktop_agent.models import InspectionResult

SKIP_HEAVY_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".idea",
    ".vscode",
    "dist",
    "build",
    "target",
}

PROJECT_MARKERS = {
    "package.json": "Node.js / 前端项目",
    "pyproject.toml": "Python 项目",
    "requirements.txt": "Python 项目",
    "setup.py": "Python 项目",
    "cargo.toml": "Rust 项目",
    "go.mod": "Go 项目",
    "pom.xml": "Java Maven 项目",
    "build.gradle": "Gradle 项目",
    "cmakelists.txt": "C/C++ CMake 项目",
    ".gitignore": "Git 版本控制目录",
    "dockerfile": "Docker 容器项目",
}

IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico",
    ".cr2", ".nef", ".arw", ".dng", ".heic", ".heif", ".raw", ".raf", ".orf", ".rw2", ".tif", ".tiff", ".psd",
}


def inspect_folder(
    path: Path,
    max_depth: int = 3,
    max_entries: int = 180,
    max_seconds: float = 1.2,
) -> InspectionResult:
    """Walk folder safely using scandir with bounded depth, entry count, and wall-clock time budget."""
    start_ts = time.monotonic()
    ext_counts: Counter[str] = Counter()
    top_children: list[str] = []
    sample_files: list[str] = []
    markers_found: list[str] = []
    has_git_dir = False
    total_files = 0
    total_dirs = 0
    direct_children_count = 0
    readme_excerpt = ""
    sample_doc_excerpt = ""
    truncated = False

    base_depth = len(path.parts)

    try:
        with os.scandir(path) as it:
            for entry in it:
                direct_children_count += 1
                name = entry.name
                lname = name.lower()
                is_dir = entry.is_dir(follow_symlinks=False)
                if len(top_children) < 40:
                    top_children.append(f"{'📁 ' if is_dir else '📄 '}{name}")
                if lname == ".git":
                    has_git_dir = True
                    markers_found.append("包含 .git 仓库")
                if not is_dir and lname in PROJECT_MARKERS:
                    markers_found.append(f"发现 {name} ({PROJECT_MARKERS[lname]})")
                if direct_children_count >= 500 or (time.monotonic() - start_ts) > 0.5:
                    truncated = True
                    break
    except OSError as exc:
        return InspectionResult(
            inspector_name="folder_inspector",
            success=False,
            title=path.name,
            error=str(exc),
            clues=[f"目录无法访问: {exc}"],
        )

    visited = 0
    doc_candidates: list[Path] = []
    readme_candidate: Path | None = None

    for root, dirs, files in os.walk(path):
        if (time.monotonic() - start_ts) > max_seconds:
            truncated = True
            break
        root_path = Path(root)
        rel_depth = len(root_path.parts) - base_depth

        kept_dirs: list[str] = []
        for d in dirs:
            if d.lower() in SKIP_HEAVY_DIRS:
                if d.lower() == ".git" and not has_git_dir:
                    markers_found.append("包含 .git 仓库")
                elif d.lower() == "node_modules":
                    markers_found.append("包含 node_modules 依赖目录")
                continue
            total_dirs += 1
            if rel_depth < max_depth and len(kept_dirs) < 40:
                kept_dirs.append(d)
        dirs[:] = kept_dirs

        for fname in files:
            visited += 1
            if visited > max_entries or (time.monotonic() - start_ts) > max_seconds:
                truncated = True
                break
            fpath = root_path / fname
            total_files += 1
            ext = fpath.suffix.lower() or "(无后缀)"
            ext_counts[ext] += 1

            if len(sample_files) < 20:
                sample_files.append(str(fpath.relative_to(path)))

            lname = fname.lower()
            if lname in PROJECT_MARKERS and len(markers_found) < 8:
                msg = f"发现 {fpath.relative_to(path)} ({PROJECT_MARKERS[lname]})"
                if msg not in markers_found:
                    markers_found.append(msg)
            if lname.startswith("readme") and readme_candidate is None:
                readme_candidate = fpath
            if ext in {".pdf", ".docx"} and len(doc_candidates) < 4:
                doc_candidates.append(fpath)

        if truncated:
            break

    if readme_candidate is not None and (time.monotonic() - start_ts) < max_seconds:
        res = inspect_text_or_code(readme_candidate)
        if res.text_excerpt:
            readme_excerpt = f"[{readme_candidate.name}]\n{res.text_excerpt[:600]}"

    # Skip heavy document sampling for image-heavy folders or when near time budget
    img_count = sum(ext_counts.get(e, 0) for e in IMAGE_EXTS)
    is_media_heavy = img_count >= 3 and img_count >= max(1, total_files) * 0.5

    sampled_doc_summaries: list[str] = []
    if not is_media_heavy:
        for doc_path in doc_candidates[:4]:
            if (time.monotonic() - start_ts) > max_seconds:
                break
            try:
                if doc_path.stat().st_size > 25 * 1024 * 1024:
                    sampled_doc_summaries.append(f"- {doc_path.name}: 大体积文档（已跳过正文预览）")
                    continue
                d_ext = doc_path.suffix.lower()
                if d_ext == ".pdf":
                    res = inspect_pdf(doc_path)
                elif d_ext == ".docx":
                    res = inspect_docx(doc_path)
                else:
                    continue
                snippet = (res.text_excerpt or "").replace("\n", " ")[:160]
                title_info = f" ({res.title})" if res.title and res.title != doc_path.stem else ""
                sampled_doc_summaries.append(f"- {doc_path.name}{title_info}: {snippet}")
            except Exception:
                continue

    if sampled_doc_summaries:
        sample_doc_excerpt = "内部文档抽样:\n" + "\n".join(sampled_doc_summaries)

    distinct_doc_exts = [e for e in (".pdf", ".docx", ".doc", ".pptx", ".xlsx") if ext_counts.get(e, 0) > 0]
    is_mixed_docs = len(distinct_doc_exts) >= 2 or ext_counts.get(".pdf", 0) >= 2

    clues: list[str] = [
        f"抽样统计: {total_files} 个文件, {total_dirs} 个子文件夹" + (" (已限流截断)" if truncated else ""),
    ]
    if is_mixed_docs:
        clues.append("检测到包含多份或多种类型文档（可双击点开查看内部每份文件的细分类型）")
    if top_children:
        clues.append("顶层内容: " + ", ".join(top_children[:10]))
    if ext_counts:
        top_exts = ", ".join(f"{k}×{v}" for k, v in ext_counts.most_common(6))
        clues.append(f"主要文件类型分布: {top_exts}")
    clues.extend(markers_found)

    excerpt_parts: list[str] = []
    if top_children:
        excerpt_parts.append("顶层目录:\n" + "\n".join(top_children[:15]))
    if sample_files:
        excerpt_parts.append("抽样文件:\n" + "\n".join(sample_files[:15]))
    if readme_excerpt:
        excerpt_parts.append(readme_excerpt)
    if sample_doc_excerpt:
        excerpt_parts.append(sample_doc_excerpt)

    return InspectionResult(
        inspector_name="folder_inspector",
        success=True,
        title=path.name,
        folder_stats={
            "total_files": total_files,
            "total_dirs": total_dirs,
            "direct_children_count": direct_children_count,
            "truncated": truncated,
            "is_mixed_docs": is_mixed_docs,
            "top_extensions": dict(ext_counts.most_common(10)),
            "top_children": top_children[:20],
            "markers": markers_found,
        },
        text_excerpt="\n\n".join(excerpt_parts),
        clues=clues,
    )
