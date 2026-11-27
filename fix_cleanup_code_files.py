"""Safely route code/statistical files out of 【待确认清理区】 into functional partitions or 【代码文件】."""

from __future__ import annotations

import argparse
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from desktop_agent.agent import _classify_item_locally, _enforce_code_classification_guardrail
from desktop_agent.file_types import NON_CLEANUP_CODE_EXTENSIONS
from desktop_agent.inspectors import detect_item_kind, inspect_desktop_item
from desktop_agent.models import DesktopItem, TransactionEntry, TransactionRecord
from desktop_agent.organizer import (
    DEFAULT_TX_DIR,
    GUIDE_FILENAME,
    _compute_file_sha256,
    _now_str,
    _resolve_unique_dst,
    _save_transaction,
    partition_dir_name,
)


def _detect_desktop_dir() -> Path:
    user_profile = Path(os.environ.get("USERPROFILE", Path.home()))
    return user_profile / "Desktop"


def _build_item_from_path(path: Path) -> DesktopItem:
    stat = path.stat()
    ext = path.suffix.lower()
    kind = detect_item_kind(path, is_dir=False)
    item = DesktopItem(
        id=f"fix_{uuid.uuid4().hex[:10]}",
        name=path.name,
        display_name=path.name,
        path=str(path),
        source="user_desktop",
        extension=ext,
        is_dir=False,
        is_hidden=False,
        kind=kind,
        size_bytes=stat.st_size,
        modified_at=datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        created_at=datetime.fromtimestamp(stat.st_ctime).strftime("%Y-%m-%d %H:%M:%S"),
    )
    try:
        item.inspection = inspect_desktop_item(item)
    except Exception:
        pass
    return item


def extract_code_files_from_cleanup_zone(
    desktop_dir: Path | str | None = None,
    tx_dir: Path | str | None = None,
    dry_run: bool = False,
    recheck_code_dir: bool = True,
) -> dict[str, object]:
    """
    Route code/statistical files from 【待确认清理区】 (and optionally re-check 【代码文件】):
    - Recognizable purpose (e.g. homework/lecture/project/finance/work) -> functional partition (e.g. 【学习与资料】)
    - Unrecognizable purpose -> dedicated 【代码文件】
    """
    root = Path(desktop_dir).resolve() if desktop_dir else _detect_desktop_dir().resolve()
    target_tx_dir = Path(tx_dir).resolve() if tx_dir else DEFAULT_TX_DIR
    cleanup_dir = root / partition_dir_name("临时与安装包")
    code_dir = root / partition_dir_name("代码文件")

    scan_dirs: list[tuple[Path, bool]] = []
    if cleanup_dir.exists() and cleanup_dir.is_dir():
        scan_dirs.append((cleanup_dir, False))
    if recheck_code_dir and code_dir.exists() and code_dir.is_dir():
        scan_dirs.append((code_dir, True))

    if not scan_dirs:
        return {
            "status": "no_target_dir",
            "desktop_dir": str(root),
            "cleanup_dir": str(cleanup_dir),
            "code_dir": str(code_dir),
            "moved_count": 0,
            "moved_files": [],
            "tx_id": None,
        }

    reserved: set[str] = set()
    planned: list[tuple[Path, Path, str, str]] = []
    created_dirs: list[str] = []

    for folder, from_code_dir in scan_dirs:
        candidates = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in NON_CLEANUP_CODE_EXTENSIONS),
            key=lambda p: p.name.lower(),
        )
        for src in candidates:
            item = _build_item_from_path(src)
            cls = _enforce_code_classification_guardrail(item, _classify_item_locally(item))
            target_cat = cls.category if cls.category != "临时与安装包" else "代码文件"
            # When already inside 【代码文件】, only move files whose purpose IS clearly recognized elsewhere
            if from_code_dir and target_cat == "代码文件":
                continue
            target_part_dir = root / partition_dir_name(target_cat)
            if not target_part_dir.exists() and str(target_part_dir) not in created_dirs:
                created_dirs.append(str(target_part_dir))
            dst, _ = _resolve_unique_dst(target_part_dir / src.name, reserved, origin_hint="代码分类修正")
            if dst.resolve() == src.resolve():
                continue
            planned.append((src, dst, target_cat, cls.content_type))

    if dry_run or not planned:
        return {
            "status": "dry_run" if dry_run else "no_changes_needed",
            "desktop_dir": str(root),
            "cleanup_dir": str(cleanup_dir),
            "code_dir": str(code_dir),
            "moved_count": len(planned),
            "moved_files": [
                {"src": str(s), "dst": str(d), "category": cat, "content_type": ctype}
                for s, d, cat, ctype in planned
            ],
            "tx_id": None,
        }

    target_tx_dir.mkdir(parents=True, exist_ok=True)
    tx_id = f"tx_codefix_{_now_str().replace('-', '').replace(':', '').replace(' ', '_')}_{uuid.uuid4().hex[:6]}"
    entries: list[TransactionEntry] = []
    for idx, (src, dst, cat, ctype) in enumerate(planned, start=1):
        size_bytes = src.stat().st_size
        entries.append(
            TransactionEntry(
                op_id=f"codefix_{idx:03d}",
                action="move",
                display_name=src.name,
                category=cat,
                content_type=ctype,
                src_path=str(src),
                dst_path=str(dst),
                status="pending",
                size_bytes=size_bytes,
                sha256=_compute_file_sha256(src, size_bytes),
            )
        )

    tx = TransactionRecord(
        tx_id=tx_id,
        plan_id="code_partition_smart_route",
        report_id="manual_code_route",
        archive_root=str(root),
        created_at=_now_str(),
        status="running",
        entries=entries,
        created_partition_dirs=created_dirs,
        note="能识别用途的代码文件归入原功能分区，无法识别用途的兜底放入【代码文件】",
    )
    _save_transaction(tx, target_tx_dir)

    moved_files: list[dict[str, str]] = []
    errors: list[str] = []
    committed = 0
    for entry in tx.entries:
        src = Path(entry.src_path)
        dst = Path(entry.dst_path)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            entry.status = "committed"
            committed += 1
            moved_files.append(
                {
                    "src": str(src),
                    "dst": str(dst),
                    "category": entry.category,
                    "content_type": entry.content_type,
                }
            )
        except Exception as exc:
            entry.status = "failed"
            entry.error = str(exc)
            errors.append(f"{entry.display_name}: {exc}")
        _save_transaction(tx, target_tx_dir)

    guide_path = root / GUIDE_FILENAME
    section_lines = [
        "",
        f"## 补充修正（{_now_str()} | 事务 `{tx_id}`）：按用途智能分流代码与统计分析文件",
        "",
        f"- 本次共安全迁出 **{committed}** 个文件（零删除，支持在 DesktopLens 中一键还原）：能识别出课程/项目/业务用途的归入对应功能大文件夹，无法识别具体用途的保留或归入 **`{code_dir.name}`**。",
        "",
        "| 文件名 | 识别分类 | 原路径 | 现位置 |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for entry in tx.entries:
        if entry.status == "committed":
            section_lines.append(
                f"| {entry.display_name} | {entry.category} ({entry.content_type}) | `{entry.src_path}` | `{entry.dst_path}` |"
            )
    if guide_path.exists():
        existing_guide = guide_path.read_text(encoding="utf-8")
        guide_path.write_text(existing_guide.rstrip() + "\n" + "\n".join(section_lines) + "\n", encoding="utf-8")
    else:
        guide_path.write_text("# 桌面整理说明\n" + "\n".join(section_lines) + "\n", encoding="utf-8")
    tx.guide_md_path = str(guide_path)

    tx.finished_at = _now_str()
    tx.status = "completed" if not errors else "partial"
    tx.conservation_report = {
        "total_before": len(entries),
        "committed": committed,
        "kept": 0,
        "skipped": len(errors),
        "deleted_count": 0,
        "total_after_accounted": len(entries),
        "conserved": len(errors) == 0,
    }
    _save_transaction(tx, target_tx_dir)

    return {
        "status": tx.status,
        "tx_id": tx.tx_id,
        "desktop_dir": str(root),
        "cleanup_dir": str(cleanup_dir),
        "code_dir": str(code_dir),
        "moved_count": committed,
        "errors": errors,
        "moved_files": moved_files,
        "guide_md_path": str(guide_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Route code/statistical files by purpose or into 【代码文件】.")
    parser.add_argument("--desktop", type=str, default=None, help="Desktop directory path (defaults to current user Desktop)")
    parser.add_argument("--dry-run", action="store_true", help="Preview files to move without changing anything")
    parser.add_argument("--no-recheck-code-dir", action="store_true", help="Do not re-check files already in 【代码文件】")
    args = parser.parse_args()

    res = extract_code_files_from_cleanup_zone(
        desktop_dir=args.desktop,
        dry_run=args.dry_run,
        recheck_code_dir=not args.no_recheck_code_dir,
    )
    print(f"status={res['status']} tx_id={res['tx_id']} moved_count={res['moved_count']} code_dir={res['code_dir']}")
    for row in res.get("moved_files", []):
        print(f"  [{row['category']}] {row['src']} -> {row['dst']}")


if __name__ == "__main__":
    main()
