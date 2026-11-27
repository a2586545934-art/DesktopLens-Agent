"""Safe v2 Desktop Organization Engine: zero deletion, Dry-Run planning, WAL journal, conservation check, and rollback."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from desktop_agent.config import PROJECT_ROOT
from desktop_agent.file_types import NON_CLEANUP_CODE_EXTENSIONS, TEMP_CLEANUP_OTHER_EXTENSIONS
from desktop_agent.models import (
    DesktopAnalysisReport,
    DesktopItem,
    ManifestEntry,
    OrganizationPlan,
    PlanAction,
    PlanOperation,
    TransactionEntry,
    TransactionRecord,
)

DEFAULT_TX_DIR = PROJECT_ROOT / "transactions"
MAX_SHA256_BYTES = 32 * 1024 * 1024  # 32 MB full hash cap for snappy execution

GUIDE_FILENAME = "桌面整理说明.md"

PARTITION_FOLDER_NAMES: dict[str, str] = {
    "软件与常用工具": "【软件与常用工具】",
    "代码文件": "【代码文件】",
    "开发与项目": "【开发与项目】",
    "工作文档": "【工作文档】",
    "学习与资料": "【学习与资料】",
    "财务与票据": "【财务与票据】",
    "媒体与设计": "【媒体与设计】",
    "生活与娱乐": "【生活与娱乐】",
    "临时与安装包": "【待确认清理区】",
}

PROTECTED_GENERATED_NAMES = set(PARTITION_FOLDER_NAMES.values()) | {GUIDE_FILENAME}

FORBIDDEN_SYSTEM_PREFIXES = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
)


def partition_dir_name(category: str) -> str:
    """Map semantic category to a clear, single desktop partition folder name."""
    if category in PARTITION_FOLDER_NAMES:
        return PARTITION_FOLDER_NAMES[category]
    return f"【{_sanitize_component(category)}】"


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def default_archive_root(report: DesktopAnalysisReport) -> str:
    """Default to the scanned Desktop directory itself so each partition creates one folder on Desktop."""
    if report.scan_mode == "custom_dir" and report.current_folder_path:
        return str(Path(report.current_folder_path).resolve())
    for p in report.scanned_paths:
        if p and not str(p).startswith("shell://"):
            return str(Path(p).resolve())
    from desktop_agent.scanner import resolve_windows_desktop_paths

    win_paths = resolve_windows_desktop_paths()
    if win_paths:
        return str(win_paths[0][1].resolve())
    return str((Path.home() / "Desktop").resolve())


def _sanitize_component(name: str) -> str:
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in invalid else ch for ch in (name or "其他")).strip(" .")
    return cleaned or "其他"


def _is_within_roots(target: Path, roots: list[Path]) -> bool:
    try:
        resolved = target.resolve()
    except OSError:
        return False
    low = str(resolved).lower()
    if any(low.startswith(pref) for pref in FORBIDDEN_SYSTEM_PREFIXES):
        return False
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except ValueError:
            continue
    return False


def _resolve_unique_dst(candidate: Path, reserved: set[str], origin_hint: str = "") -> tuple[Path, bool]:
    """Ensure target path never overwrites an existing file or another planned destination."""
    norm = str(candidate).lower()
    if norm not in reserved and not candidate.exists():
        reserved.add(norm)
        return candidate, False

    stem = candidate.stem
    suffix = candidate.suffix
    parent = candidate.parent
    hint = f"来自{_sanitize_component(origin_hint)}_" if origin_hint else ""
    counter = 1
    while True:
        new_name = f"{stem} ({hint}{counter}){suffix}"
        alt = parent / new_name
        alt_norm = str(alt).lower()
        if alt_norm not in reserved and not alt.exists():
            reserved.add(alt_norm)
            return alt, True
        counter += 1


def _compute_file_sha256(path: Path, size_bytes: int) -> str | None:
    if size_bytes > MAX_SHA256_BYTES or not path.is_file():
        return None
    try:
        h = hashlib.sha256()
        with path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _snapshot_entry(path: Path) -> ManifestEntry:
    try:
        st = path.stat()
        is_dir = path.is_dir()
        size_b = 0 if is_dir else st.st_size
        sha = None if is_dir else _compute_file_sha256(path, size_b)
        return ManifestEntry(
            path=str(path),
            is_dir=is_dir,
            size_bytes=size_b,
            mtime_ns=st.st_mtime_ns,
            sha256=sha,
        )
    except OSError:
        return ManifestEntry(path=str(path), is_dir=path.is_dir())


def _validate_archive_root(archive_root: Path, scanned_roots: list[Path]) -> None:
    resolved_arch = archive_root.resolve()
    arch_low = str(resolved_arch).lower()
    if any(arch_low.startswith(pref) for pref in FORBIDDEN_SYSTEM_PREFIXES):
        raise ValueError(f"禁止将系统目录作为归档路径: {resolved_arch}")
    for root in scanned_roots:
        r_res = root.resolve()
        # Allow archive_root == Desktop itself (in-place partitions), but disallow nesting inside an existing Desktop subfolder
        if resolved_arch != r_res and str(resolved_arch).lower().startswith(str(r_res).lower() + os.sep):
            raise ValueError("目标目录不能嵌套在桌面子文件夹内部，请直接设为桌面根目录或独立文件夹。")


def _collect_all_files_flat(folder: Path, limit: int = 300) -> list[Path]:
    files: list[Path] = []
    for root, _, names in os.walk(folder):
        for n in sorted(names):
            files.append(Path(root) / n)
            if len(files) >= limit:
                return files
    return files


def build_organization_plan(
    report: DesktopAnalysisReport,
    archive_root: str | None = None,
    action_overrides: dict[str, str] | None = None,
    category_overrides: dict[str, str] | None = None,
) -> OrganizationPlan:
    """
    Build a deterministic, non-destructive Dry-Run OrganizationPlan from a DesktopAnalysisReport.
    Strictly never deletes any file; resolves naming collisions up front.
    """
    chosen_root = Path((archive_root or default_archive_root(report)).strip()).resolve()
    scanned_roots = [Path(p).resolve() for p in report.scanned_paths if p and not str(p).startswith("shell://")]
    _validate_archive_root(chosen_root, scanned_roots)

    action_overrides = action_overrides or {}
    category_overrides = category_overrides or {}
    reserved_dsts: set[str] = set()
    operations: list[PlanOperation] = []
    warnings: list[str] = []
    date_tag = _today_str()

    for item in report.items:
        cls = report.classifications.get(item.id)
        category = category_overrides.get(item.id) or (cls.category if cls else "工作文档")
        content_type = cls.content_type if cls else item.kind
        confidence = cls.confidence if cls else 0.8

        # 1. Locked system/UWP/Public Desktop/existing partition items (never auto-moved)
        if item.kind in {"system_shell", "uwp_app"} or item.source == "public_desktop" or item.name in PROTECTED_GENERATED_NAMES:
            if item.name in PROTECTED_GENERATED_NAMES:
                lock_reason = "DesktopLens 分区大文件夹或整理说明文档，已锁定保留在桌面"
            elif item.kind in {"system_shell", "uwp_app"}:
                lock_reason = "系统/微软商店固有入口，禁止移动"
            else:
                lock_reason = "公共桌面项目受多用户/UAC 权限保护，默认只读保留"
            operations.append(
                PlanOperation(
                    op_id=f"op_{item.id}",
                    item_id=item.id,
                    display_name=item.display_name,
                    name=item.name,
                    kind=item.kind,
                    is_dir=item.is_dir,
                    action="keep",
                    selected=False,
                    locked=True,
                    lock_reason=lock_reason,
                    risk_level="locked",
                    category=category,
                    content_type=content_type,
                    src_path=item.path,
                    dst_path=None,
                    reason=lock_reason,
                    size_bytes=item.size_bytes,
                )
            )
            continue

        src_path = Path(item.path)
        if not _is_within_roots(src_path, scanned_roots):
            operations.append(
                PlanOperation(
                    op_id=f"op_{item.id}",
                    item_id=item.id,
                    display_name=item.display_name,
                    name=item.name,
                    kind=item.kind,
                    is_dir=item.is_dir,
                    action="keep",
                    selected=False,
                    locked=True,
                    lock_reason="路径越界或不在允许扫描范围内",
                    risk_level="locked",
                    category=category,
                    content_type=content_type,
                    src_path=item.path,
                    reason="安全策略拦截：源路径不在扫描根目录下",
                    size_bytes=item.size_bytes,
                )
            )
            continue

        # 2. Choose default safe action based on item semantics
        ins = item.inspection
        stats = ins.folder_stats if ins else {}
        markers = " ".join(stats.get("markers", [])).lower()
        is_code_dir = item.is_dir and (
            category == "开发与项目"
            or ".git" in markers
            or "项目" in markers
            or "node_modules" in markers
        )
        is_media_dir = item.is_dir and category == "媒体与设计"

        default_action: PlanAction
        default_selected: bool
        risk: str = "safe"
        reason: str = cls.summary if cls and cls.summary else "按内容分类安全归档"

        if item.kind in {"software_shortcut", "web_shortcut"}:
            default_action = "keep"
            default_selected = False
            reason = "常用软件快捷方式建议保留桌面（仅移动 .lnk 入口，不触碰程序本体）"
        elif item.is_dir:
            if is_code_dir:
                default_action = "move_folder"
                default_selected = False
                risk = "review"
                reason = "代码工程目录严禁拆散，勾选后将整目录安全迁移"
            elif is_media_dir:
                default_action = "move_folder"
                default_selected = False
                risk = "review"
                reason = "摄影/视觉素材目录建议整目录迁移归档"
            else:
                # Document/mixed folder: only default to split_folder when multiple distinct categories coexist
                f_key = str(src_path.resolve()).lower()
                sub_rep = report.folder_reports.get(f_key)
                if (
                    sub_rep
                    and len(sub_rep.get("categories", [])) >= 2
                    and sub_rep.get("total_items", 0) > 0
                    and not any(it.get("is_dir") for it in sub_rep.get("items", []))
                ):
                    default_action = "split_folder"
                    default_selected = True
                    risk = "review"
                    reason = "检测到内部混有多种分类文档，建议拆开归档，原空文件夹移入备份区"
                else:
                    default_action = "move_folder"
                    default_selected = True
                    risk = "review"
                    reason = "整目录安全归档到对应分类文件夹"
        else:
            item_ext = (item.extension or Path(item.name).suffix).lower()
            if not item.is_dir and item_ext in NON_CLEANUP_CODE_EXTENSIONS and category == "临时与安装包":
                category = "代码文件"
            elif item.kind == "other" and category == "临时与安装包" and item_ext not in TEMP_CLEANUP_OTHER_EXTENSIONS:
                category = "工作文档"
                confidence = min(confidence, 0.60)

            if category == "临时与安装包" or item.kind == "executable":
                default_action = "quarantine"
                default_selected = True
                reason = "移入安全隔离暂存区（不删除，保留供人工确认）"
            elif item.kind == "other" and confidence < 0.70:
                default_action = "keep"
                default_selected = False
                risk = "review"
                reason = "未知/特殊扩展名文件，默认保留原位待人工确认（绝不放入待清理区）"
            else:
                default_action = "move"
                default_selected = confidence >= 0.75
                if confidence < 0.75:
                    risk = "review"
                    reason = "识别置信度较低，默认需你确认后再移动"

        override = action_overrides.get(item.id)
        chosen_action: PlanAction = override if override in {"keep", "move", "move_folder", "split_folder", "quarantine"} else default_action  # type: ignore[assignment]
        if item.is_dir and chosen_action in {"move", "quarantine"}:
            chosen_action = "move_folder"
        if not item.is_dir and chosen_action in {"move_folder", "split_folder"}:
            chosen_action = "move"
        if is_code_dir and chosen_action == "split_folder":
            chosen_action = "move_folder"
            warnings.append(f"安全策略已拦截对代码工程「{item.display_name}」的内部拆分，自动改为整目录迁移。")

        selected = False if chosen_action == "keep" else (True if override else default_selected)

        dst_path_str: str | None = None
        conflict_resolved = False
        child_ops: list[dict[str, Any]] = []

        if chosen_action == "move":
            cand = chosen_root / partition_dir_name(category) / item.name
            resolved_dst, conflict_resolved = _resolve_unique_dst(cand, reserved_dsts)
            dst_path_str = str(resolved_dst)
        elif chosen_action == "quarantine":
            cand = chosen_root / partition_dir_name("临时与安装包") / item.name
            resolved_dst, conflict_resolved = _resolve_unique_dst(cand, reserved_dsts)
            dst_path_str = str(resolved_dst)
        elif chosen_action == "move_folder":
            part_name = partition_dir_name("临时与安装包" if category == "临时与安装包" else category)
            cand = chosen_root / part_name / item.name
            resolved_dst, conflict_resolved = _resolve_unique_dst(cand, reserved_dsts)
            dst_path_str = str(resolved_dst)
        elif chosen_action == "split_folder":
            f_key = str(src_path.resolve()).lower()
            sub_rep = report.folder_reports.get(f_key)
            if sub_rep and sub_rep.get("items"):
                sub_items = sub_rep["items"]
                sub_cls_map = sub_rep.get("classifications", {})
                has_nested_dir = any(si.get("is_dir") for si in sub_items)
                if has_nested_dir:
                    cand = chosen_root / partition_dir_name(category) / item.name
                    resolved_dst, conflict_resolved = _resolve_unique_dst(cand, reserved_dsts)
                    dst_path_str = str(resolved_dst)
                    chosen_action = "move_folder"
                    reason = "含嵌套子文件夹，自动采用整目录安全归档"
                else:
                    for si in sub_items:
                        s_cls = sub_cls_map.get(si["id"], {})
                        s_cat = s_cls.get("category", category)
                        s_ext = Path(si["name"]).suffix.lower()
                        s_conf = float(s_cls.get("confidence", 0.85))
                        if not si.get("is_dir") and s_ext in NON_CLEANUP_CODE_EXTENSIONS and (
                            s_cat == "临时与安装包" or s_conf < 0.72
                        ):
                            s_cat = "代码文件"
                        elif not si.get("is_dir") and si.get("kind") == "other" and s_cat == "临时与安装包" and s_ext not in TEMP_CLEANUP_OTHER_EXTENSIONS:
                            s_cat = "工作文档"
                        s_part = partition_dir_name(s_cat)
                        s_cand = chosen_root / s_part / si["name"]
                        s_dst, s_conf = _resolve_unique_dst(s_cand, reserved_dsts, origin_hint=item.display_name)
                        if s_conf:
                            conflict_resolved = True
                        child_ops.append(
                            {
                                "item_id": si["id"],
                                "name": si["name"],
                                "display_name": si["display_name"],
                                "category": s_cat,
                                "content_type": s_cls.get("content_type", si.get("kind", "")),
                                "src_path": si["path"],
                                "dst_path": str(s_dst),
                                "conflict_resolved": s_conf,
                                "size_bytes": si.get("size_bytes", 0),
                            }
                        )
                    dst_path_str = f"拆入桌面各分区大文件夹（共 {len(child_ops)} 项）"
            else:
                cand = chosen_root / partition_dir_name(category) / item.name
                resolved_dst, conflict_resolved = _resolve_unique_dst(cand, reserved_dsts)
                dst_path_str = str(resolved_dst)
                chosen_action = "move_folder"

        operations.append(
            PlanOperation(
                op_id=f"op_{item.id}",
                item_id=item.id,
                display_name=item.display_name,
                name=item.name,
                kind=item.kind,
                is_dir=item.is_dir,
                action=chosen_action,
                selected=selected,
                locked=False,
                risk_level=risk,  # type: ignore[arg-type]
                category=category,
                content_type=content_type,
                src_path=item.path,
                dst_path=dst_path_str,
                conflict_resolved=conflict_resolved,
                reason=reason,
                size_bytes=item.size_bytes,
                child_ops=child_ops,
            )
        )

    summary = _summarize_plan(operations)
    return OrganizationPlan(
        plan_id=f"plan_{uuid.uuid4().hex[:10]}",
        report_id=report.report_id,
        created_at=_now_str(),
        archive_root=str(chosen_root),
        zero_delete_guarantee=True,
        operations=operations,
        summary=summary,
        warnings=warnings,
    )


def _summarize_plan(operations: list[PlanOperation]) -> dict[str, int]:
    return {
        "total_items": len(operations),
        "selected_moves": sum(1 for o in operations if o.selected and o.action in {"move", "move_folder"}),
        "selected_quarantines": sum(1 for o in operations if o.selected and o.action == "quarantine"),
        "selected_splits": sum(1 for o in operations if o.selected and o.action == "split_folder"),
        "keeps": sum(1 for o in operations if not o.selected or o.action == "keep"),
        "locked_count": sum(1 for o in operations if o.locked),
        "conflicts_resolved": sum(1 for o in operations if o.selected and o.conflict_resolved),
        "deletes": 0,  # Strictly zero deletions
    }


def _tx_file(tx_dir: Path, tx_id: str) -> Path:
    return tx_dir / f"{tx_id}.json"


def _save_transaction(tx: TransactionRecord, tx_dir: Path) -> None:
    tx_dir.mkdir(parents=True, exist_ok=True)
    _tx_file(tx_dir, tx.tx_id).write_text(tx.model_dump_json(indent=2), encoding="utf-8")


def list_transactions(tx_dir: Path | None = None) -> list[TransactionRecord]:
    """Load saved WAL transaction records ordered newest-first."""
    target_dir = tx_dir or DEFAULT_TX_DIR
    if not target_dir.exists():
        return []
    records: list[TransactionRecord] = []
    for p in sorted(target_dir.glob("tx_*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            records.append(TransactionRecord.model_validate_json(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    return records


def execute_organization_plan(
    plan: OrganizationPlan,
    selected_op_ids: set[str] | None = None,
    tx_dir: Path | None = None,
) -> TransactionRecord:
    """
    Safely execute user-confirmed OrganizationPlan operations with:
    - Zero deletions
    - Pre-flight disk check + SHA-256 manifest
    - Persistent WAL journal before any move
    - Post-flight conservation reconciliation (auto-rollbacks on mismatch)
    """
    target_tx_dir = tx_dir or DEFAULT_TX_DIR
    archive_root = Path(plan.archive_root).resolve()
    archive_root.mkdir(parents=True, exist_ok=True)

    active_ops: list[PlanOperation] = []
    for op in plan.operations:
        is_selected = op.selected if selected_op_ids is None else (op.op_id in selected_op_ids)
        if op.locked:
            is_selected = False
        active_ops.append(op.model_copy(update={"selected": is_selected}))

    # 1. Pre-flight manifest & entry list
    manifest_before: list[ManifestEntry] = []
    tx_entries: list[TransactionEntry] = []
    split_folders_to_check: list[tuple[Path, str, list[str]]] = []
    total_move_bytes = 0

    for op in active_ops:
        if op.kind in {"system_shell", "uwp_app"}:
            continue
        src = Path(op.src_path)
        if not op.selected or op.action == "keep":
            if src.exists():
                manifest_before.append(_snapshot_entry(src))
            tx_entries.append(
                TransactionEntry(
                    op_id=op.op_id,
                    action="keep",
                    display_name=op.display_name,
                    category=op.category,
                    content_type=op.content_type,
                    src_path=op.src_path,
                    dst_path=op.src_path,
                    status="kept",
                    size_bytes=op.size_bytes,
                )
            )
            continue

        if op.action == "split_folder" and op.child_ops:
            child_ids: list[str] = []
            for ch in op.child_ops:
                c_src = Path(ch["src_path"])
                if not c_src.exists():
                    continue
                snap = _snapshot_entry(c_src)
                manifest_before.append(snap)
                total_move_bytes += snap.size_bytes
                c_op_id = f"{op.op_id}__{ch['item_id']}"
                child_ids.append(c_op_id)
                tx_entries.append(
                    TransactionEntry(
                        op_id=c_op_id,
                        action="split_child",
                        display_name=ch["display_name"],
                        category=ch.get("category", op.category),
                        content_type=ch.get("content_type", ""),
                        src_path=str(c_src),
                        dst_path=ch["dst_path"],
                        status="pending",
                        size_bytes=snap.size_bytes,
                        sha256=snap.sha256,
                    )
                )
            split_folders_to_check.append((src, op.name, child_ids))
            continue

        if not src.exists():
            continue
        snap = _snapshot_entry(src)
        manifest_before.append(snap)
        if src.is_dir():
            for f in _collect_all_files_flat(src, limit=300):
                try:
                    total_move_bytes += f.stat().st_size
                except OSError:
                    pass
        else:
            total_move_bytes += snap.size_bytes

        tx_entries.append(
            TransactionEntry(
                op_id=op.op_id,
                action=op.action,
                display_name=op.display_name,
                category=op.category,
                content_type=op.content_type,
                src_path=str(src),
                dst_path=str(op.dst_path or src),
                status="pending",
                size_bytes=snap.size_bytes,
                sha256=snap.sha256,
            )
        )

    # Check free space on archive drive
    try:
        free_bytes = shutil.disk_usage(archive_root).free
        if free_bytes < int(total_move_bytes * 1.05):
            raise RuntimeError(f"目标磁盘空间不足：需要约 {total_move_bytes} 字节，可用 {free_bytes} 字节。")
    except OSError:
        pass

    tx_id = f"tx_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    tx = TransactionRecord(
        tx_id=tx_id,
        plan_id=plan.plan_id,
        created_at=_now_str(),
        archive_root=str(archive_root),
        status="running",
        entries=tx_entries,
        manifest_before=manifest_before,
    )
    _save_transaction(tx, target_tx_dir)

    # 2. Execute moves safely (never overwrite; skip locked files cleanly)
    reserved_live: set[str] = set()
    created_dirs_set: set[str] = set()
    entry_by_op = {e.op_id: e for e in tx.entries}
    moved_since_flush = 0

    def _ensure_partition_dir(p_dir: Path) -> None:
        if not p_dir.exists():
            p_dir.mkdir(parents=True, exist_ok=True)
            key = str(p_dir.resolve())
            if key not in created_dirs_set:
                created_dirs_set.add(key)
                tx.created_partition_dirs.append(key)

    for entry in tx.entries:
        if entry.status != "pending":
            continue
        src = Path(entry.src_path)
        dst = Path(entry.dst_path)
        try:
            if not src.exists():
                entry.status = "skipped"
                entry.error = "源文件已不存在"
                continue
            _ensure_partition_dir(dst.parent)
            safe_dst, _ = _resolve_unique_dst(dst, reserved_live)
            entry.dst_path = str(safe_dst)
            shutil.move(str(src), str(safe_dst))
            entry.status = "committed"
        except Exception as exc:
            entry.status = "skipped"
            entry.error = str(exc)
        moved_since_flush += 1
        if moved_since_flush >= 15:
            _save_transaction(tx, target_tx_dir)
            moved_since_flush = 0

    _save_transaction(tx, target_tx_dir)

    # 3. Move completely-emptied split folders into 【待确认清理区】\_已拆分空目录备份 (NEVER delete!)
    quarantine_part_dir = archive_root / partition_dir_name("临时与安装包")
    backup_empty_root = quarantine_part_dir / "_已拆分空目录备份" / tx_id
    for folder_path, folder_name, child_ids in split_folders_to_check:
        if not folder_path.exists():
            continue
        all_children_committed = all(entry_by_op[cid].status == "committed" for cid in child_ids if cid in entry_by_op)
        try:
            remaining = [p for p in folder_path.iterdir() if p.name.lower() not in {"desktop.ini", "thumbs.db"}]
        except OSError:
            remaining = [folder_path]
        if all_children_committed and len(remaining) == 0:
            try:
                _ensure_partition_dir(quarantine_part_dir)
                backup_empty_root.mkdir(parents=True, exist_ok=True)
                backup_dst, _ = _resolve_unique_dst(backup_empty_root / folder_name, reserved_live)
                shutil.move(str(folder_path), str(backup_dst))
                tx.empty_dirs_moved.append({"src": str(folder_path), "backup": str(backup_dst)})
            except Exception:
                pass

    # 4. Post-flight conservation check
    manifest_after: list[ManifestEntry] = []
    committed_ok = 0
    kept_ok = 0
    skipped_ok = 0
    anomalies: list[str] = []

    for entry in tx.entries:
        if entry.status == "committed":
            dst = Path(entry.dst_path)
            if not dst.exists():
                anomalies.append(f"目标丢失: {entry.dst_path}")
                continue
            after_snap = _snapshot_entry(dst)
            manifest_after.append(after_snap)
            if not after_snap.is_dir and after_snap.size_bytes != entry.size_bytes:
                anomalies.append(f"大小不一致: {entry.display_name}")
                continue
            if entry.sha256 and after_snap.sha256 and entry.sha256 != after_snap.sha256:
                anomalies.append(f"SHA256 校验不一致: {entry.display_name}")
                continue
            committed_ok += 1
        elif entry.status == "kept":
            src = Path(entry.src_path)
            if not src.exists():
                anomalies.append(f"保留项丢失: {entry.src_path}")
                continue
            manifest_after.append(_snapshot_entry(src))
            kept_ok += 1
        elif entry.status == "skipped":
            src = Path(entry.src_path)
            if src.exists():
                manifest_after.append(_snapshot_entry(src))
            skipped_ok += 1

    total_before = len(tx.manifest_before)
    total_accounted = committed_ok + kept_ok + skipped_ok
    conservation_ok = (len(anomalies) == 0) and (total_accounted == total_before)

    tx.manifest_after = manifest_after
    tx.conservation_ok = conservation_ok
    tx.conservation_report = {
        "total_before": total_before,
        "committed": committed_ok,
        "kept": kept_ok,
        "skipped": skipped_ok,
        "total_after": total_accounted,
        "deleted": 0,
        "anomalies": anomalies,
    }
    tx.finished_at = _now_str()

    if not conservation_ok:
        tx.status = "failed"
        _save_transaction(tx, target_tx_dir)
        # Auto-rollback if conservation check ever fails
        rollback_transaction(tx.tx_id, tx_dir=target_tx_dir, note="守恒校验异常，已自动回滚")
        return TransactionRecord.model_validate_json(_tx_file(target_tx_dir, tx.tx_id).read_text(encoding="utf-8"))

    # 5. Generate Markdown guide on Desktop explaining each partition folder & file mapping
    if committed_ok > 0:
        guide_path = _write_desktop_guide_md(tx, archive_root)
        tx.guide_md_path = str(guide_path)

    tx.status = "partial" if skipped_ok > 0 else "completed"
    _save_transaction(tx, target_tx_dir)
    return tx


def _write_desktop_guide_md(tx: TransactionRecord, archive_root: Path) -> Path:
    """Write 桌面整理说明.md directly inside archive_root summarizing every partition and moved item."""
    guide_path = archive_root / GUIDE_FILENAME
    cr = tx.conservation_report or {}

    by_partition: dict[str, list[TransactionEntry]] = {}
    kept_items: list[TransactionEntry] = []
    skipped_items: list[TransactionEntry] = []

    for e in tx.entries:
        if e.status == "committed":
            try:
                rel = Path(e.dst_path).relative_to(archive_root)
                part_name = rel.parts[0] if rel.parts else partition_dir_name(e.category or "工作文档")
            except ValueError:
                part_name = Path(e.dst_path).parent.name
            by_partition.setdefault(part_name, []).append(e)
        elif e.status == "kept":
            kept_items.append(e)
        elif e.status == "skipped":
            skipped_items.append(e)

    lines: list[str] = [
        "# 桌面整理说明",
        "",
        f"- **整理时间**：{tx.finished_at or tx.created_at}",
        f"- **事务编号**：`{tx.tx_id}`",
        f"- **整理目录**：`{archive_root}`",
        f"- **安全校验**：整理前 `{cr.get('total_before', 0)}` 项 = 已归档 `{cr.get('committed', 0)}` + 保留原位 `{cr.get('kept', 0)}` + 跳过未动 `{cr.get('skipped', 0)}`，**永久删除 `0` 项**",
        "- **一键复原方法**：打开 DesktopLens 桌面整理助手 → 进入「🛡️ 安全整理方案」或「📜 事务还原与清单」→ 点击对应事务右侧的 **「↩️ 一键还原」** 即可全部恢复原位。",
        "",
        "## 一、桌面分区大文件夹一览",
        "",
    ]

    for part_name, entries in sorted(by_partition.items()):
        lines.append(f"### 📁 {part_name}（共 {len(entries)} 项）")
        lines.append("")
        lines.append("| 名称 | 识别类型 | 原路径 | 现位置 |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for e in entries:
            lines.append(
                f"| {e.display_name} | {e.content_type or e.category or '-'} | `{e.src_path}` | `{e.dst_path}` |"
            )
        lines.append("")

    if kept_items:
        lines.extend([
            f"## 二、保留在桌面原位的项目（共 {len(kept_items)} 项）",
            "",
        ])
        for e in kept_items:
            lines.append(f"- **{e.display_name}**（`{e.content_type or e.category or '桌面项'}`）")
        lines.append("")

    if skipped_items:
        lines.extend([
            f"## 三、因占用或权限跳过未动的项目（共 {len(skipped_items)} 项，仍在原处）",
            "",
        ])
        for e in skipped_items:
            lines.append(f"- **{e.display_name}**：`{e.src_path}`（原因：{e.error or '文件被占用'}）")
        lines.append("")

    guide_path.write_text("\n".join(lines), encoding="utf-8")
    return guide_path


def _is_dir_effectively_empty(d: Path) -> bool:
    if not d.exists() or not d.is_dir():
        return False
    try:
        for child in d.iterdir():
            if child.is_dir():
                if not _is_dir_effectively_empty(child):
                    return False
            elif child.name.lower() not in {"desktop.ini", "thumbs.db"}:
                return False
        return True
    except OSError:
        return False


def rollback_transaction(
    tx_id: str,
    tx_dir: Path | None = None,
    note: str | None = None,
) -> TransactionRecord:
    """
    Restore every moved file and folder in reverse LIFO order back to its original path.
    Handles completed, partial, failed, and interrupted ('running') transactions cleanly.
    """
    target_tx_dir = tx_dir or DEFAULT_TX_DIR
    tx_path = _tx_file(target_tx_dir, tx_id)
    if not tx_path.exists():
        raise FileNotFoundError(f"事务记录不存在: {tx_id}")

    tx = TransactionRecord.model_validate_json(tx_path.read_text(encoding="utf-8"))
    if tx.status == "rolled_back":
        return tx

    # 1. Restore moved empty parent directories first
    reserved: set[str] = set()
    for pair in reversed(tx.empty_dirs_moved):
        src = Path(pair["src"])
        bkp = Path(pair["backup"])
        if bkp.exists() and not src.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(bkp), str(src))
        elif not src.exists():
            src.mkdir(parents=True, exist_ok=True)

    # 2. Reverse committed moves safely; mark leftover pending entries as skipped
    errors: list[str] = []
    restored_count = 0
    for entry in reversed(tx.entries):
        if entry.status == "pending":
            entry.status = "skipped"
            entry.error = "原事务未执行到此项，仍在原位"
            continue
        if entry.status != "committed":
            continue
        dst = Path(entry.dst_path)
        src = Path(entry.src_path)
        try:
            if not dst.exists():
                if src.exists():
                    entry.status = "rolled_back"
                    entry.error = "文件已在原位"
                    restored_count += 1
                    continue
                errors.append(f"找不到待还原文件: {dst}")
                continue
            src.parent.mkdir(parents=True, exist_ok=True)
            restore_target, _ = _resolve_unique_dst(src, reserved, origin_hint="还原")
            shutil.move(str(dst), str(restore_target))
            entry.status = "rolled_back"
            restored_count += 1
        except Exception as exc:
            errors.append(f"{entry.display_name}: {exc}")

    # 3. Clean up generated guide MD and now-empty partition folders by moving them into tx backup (zero deletions!)
    rollback_art_dir = target_tx_dir / f"rolled_back_artifacts_{tx_id}"
    if tx.guide_md_path:
        gp = Path(tx.guide_md_path)
        if gp.exists() and gp.is_file():
            try:
                rollback_art_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(gp), str(rollback_art_dir / gp.name))
            except Exception:
                pass

    # Also clean up empty partition folders created by this tx (plus any empty _已拆分空目录备份 inside 【待确认清理区】)
    candidate_empty_dirs = list(tx.created_partition_dirs)
    arch_root = Path(tx.archive_root)
    for part_name in set(PARTITION_FOLDER_NAMES.values()):
        p_dir = arch_root / part_name
        if str(p_dir) not in candidate_empty_dirs and p_dir.exists():
            candidate_empty_dirs.append(str(p_dir))

    for d_str in candidate_empty_dirs:
        d_path = Path(d_str)
        if _is_dir_effectively_empty(d_path):
            try:
                rollback_art_dir.mkdir(parents=True, exist_ok=True)
                bkp_dst, _ = _resolve_unique_dst(rollback_art_dir / d_path.name, reserved)
                shutil.move(str(d_path), str(bkp_dst))
            except Exception:
                pass

    tx.status = "rolled_back" if not errors else "partial"
    tx.finished_at = _now_str()
    tx.rollback_note = note or (
        f"已完整还原 {restored_count} 项至整理前状态"
        if not errors
        else f"已还原 {restored_count} 项，部分异常: " + "; ".join(errors[:5])
    )
    _save_transaction(tx, target_tx_dir)
    return tx
