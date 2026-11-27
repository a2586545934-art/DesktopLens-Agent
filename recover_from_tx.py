"""Recover DesktopAnalysisReport and v2 in-place Desktop partition OrganizationPlan from a WAL transaction."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from desktop_agent.agent import (  # noqa: E402
    _build_category_summaries,
    _build_default_advice,
    _classify_item_locally,
    _enforce_code_classification_guardrail,
)
from desktop_agent.config import PROJECT_ROOT as _ROOT  # noqa: E402
from desktop_agent.file_types import NON_CLEANUP_CODE_EXTENSIONS, TEMP_CLEANUP_OTHER_EXTENSIONS  # noqa: E402
from desktop_agent.inspectors import detect_item_kind, inspect_desktop_item  # noqa: E402
from desktop_agent.models import (  # noqa: E402
    AgentTraceStep,
    DesktopAnalysisReport,
    DesktopItem,
    ItemClassification,
    OrganizationPlan,
    TransactionRecord,
)
from desktop_agent.organizer import (  # noqa: E402
    DEFAULT_TX_DIR,
    PARTITION_FOLDER_NAMES,
    build_organization_plan,
    rollback_transaction,
)
from desktop_agent.scanner import scan_desktop_rich  # noqa: E402
from desktop_agent.server import DEFAULT_CACHE_DIR  # noqa: E402

REVERSE_PARTITION_MAP: dict[str, str] = {
    "_待确认清理区": "临时与安装包",
    "【待确认清理区】": "临时与安装包",
    **{k: k for k in PARTITION_FOLDER_NAMES},
    **{v: k for k, v in PARTITION_FOLDER_NAMES.items()},
}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _infer_category_from_dst(dst_path: str, archive_root: str) -> str | None:
    """Extract semantic category from a historical transaction dst_path."""
    try:
        rel = Path(dst_path).relative_to(Path(archive_root))
        if rel.parts:
            part = rel.parts[0]
            if part in REVERSE_PARTITION_MAP:
                return REVERSE_PARTITION_MAP[part]
    except ValueError:
        pass
    for part in Path(dst_path).parts:
        if part in REVERSE_PARTITION_MAP:
            return REVERSE_PARTITION_MAP[part]
    return None


def _make_stub_item(src_path: Path, item_id: str, source: str = "user_desktop") -> DesktopItem:
    exists = src_path.exists()
    is_dir = src_path.is_dir() if exists else (src_path.suffix == "")
    kind = detect_item_kind(src_path, is_dir)
    ext = "" if is_dir else src_path.suffix.lower()
    display_name = src_path.name if is_dir else (src_path.stem if ext in {".lnk", ".url", ".appref-ms"} else src_path.name)
    size_bytes = 0
    if exists and not is_dir:
        try:
            size_bytes = src_path.stat().st_size
        except OSError:
            pass
    return DesktopItem(
        id=item_id,
        name=src_path.name,
        display_name=display_name,
        path=str(src_path),
        source=source,  # type: ignore[arg-type]
        extension=ext,
        is_dir=is_dir,
        kind=kind,
        size_bytes=size_bytes,
    )


def recover_report_and_plan_from_tx(
    tx_id: str,
    tx_dir: Path | None = None,
    cache_dir: Path | None = None,
    scan_live_desktop: bool = True,
    perform_rollback_if_needed: bool = True,
) -> tuple[TransactionRecord, DesktopAnalysisReport, OrganizationPlan]:
    """
    1. Ensure tx_id is rolled back if not yet rolled_back.
    2. Reconstruct DesktopAnalysisReport (including split-folder folder_reports) from all 292 entries.
    3. Build a new in-place Desktop partition OrganizationPlan (archive_root = Desktop itself).
    4. Persist latest_report.json and latest_plan.json into cache_dir.
    """
    target_tx_dir = tx_dir or DEFAULT_TX_DIR
    target_cache_dir = cache_dir or DEFAULT_CACHE_DIR
    tx_file = target_tx_dir / f"{tx_id}.json"
    if not tx_file.exists():
        raise FileNotFoundError(f"找不到事务文件: {tx_file}")

    tx = TransactionRecord.model_validate_json(tx_file.read_text(encoding="utf-8"))
    if perform_rollback_if_needed and tx.status != "rolled_back":
        tx = rollback_transaction(tx_id, tx_dir=target_tx_dir)

    # Group entries into top-level vs split_child
    top_entries: list[dict[str, Any]] = []
    split_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for e in tx.entries:
        if e.action == "split_child" and "__" in e.op_id:
            parent_op_id = e.op_id.split("__", 1)[0]
            split_groups[parent_op_id].append(e.model_dump())
        else:
            top_entries.append(e.model_dump())

    # Optional live desktop scan to capture real icons, wallpaper, exact Windows grid coordinates, and shell items
    live_items_by_path: dict[str, DesktopItem] = {}
    live_virtual_items: list[DesktopItem] = []
    scanned_paths: list[str] = []
    rows_per_col = 10
    wallpaper_uri: str | None = None

    if scan_live_desktop:
        try:
            scanned_paths, live_items, rows_per_col, wallpaper_uri = scan_desktop_rich(
                scan_mode="windows_desktop",
                extract_icons=True,
            )
            for lit in live_items:
                if lit.kind in {"system_shell", "uwp_app"}:
                    live_virtual_items.append(lit)
                else:
                    live_items_by_path[str(Path(lit.path).resolve()).lower()] = lit
        except Exception:
            pass

    items: list[DesktopItem] = []
    classifications: dict[str, ItemClassification] = {}
    folder_reports: dict[str, Any] = {}
    action_overrides: dict[str, str] = {}
    category_overrides: dict[str, str] = {}
    seen_item_ids: set[str] = set()

    # 1. Reconstruct all top-level items & their recovered classifications/overrides
    for e in top_entries:
        src_p = Path(e["src_path"])
        resolved_key = str(src_p.resolve()).lower() if src_p.exists() else str(src_p).lower()
        item_id = e["op_id"].removeprefix("op_")

        live_match = live_items_by_path.get(resolved_key)
        if live_match is not None:
            item = live_match
        else:
            item = _make_stub_item(src_p, item_id=item_id)
            if item.path and Path(item.path).exists():
                try:
                    item.inspection = inspect_desktop_item(item)
                except Exception:
                    pass

        if item.id in seen_item_ids:
            continue
        seen_item_ids.add(item.id)
        if not item.inspection and Path(item.path).exists():
            try:
                item.inspection = inspect_desktop_item(item)
            except Exception:
                pass
        items.append(item)

        ext = (item.extension or Path(item.name).suffix).lower()
        inferred_cat = None
        if e["action"] != "keep":
            inferred_cat = _infer_category_from_dst(e["dst_path"], tx.archive_root)
        local_cls = _classify_item_locally(item, engine_label="历史事务恢复 (tx_20261127)")
        if not item.is_dir and ext in NON_CLEANUP_CODE_EXTENSIONS:
            local_cls = _enforce_code_classification_guardrail(item, local_cls)
            final_cat = local_cls.category
            local_cls.suggested_zone = f"{final_cat}/桌面分区大文件夹"
            classifications[item.id] = local_cls
            action_overrides[item.id] = "move"
            category_overrides[item.id] = final_cat
        else:
            final_cat = inferred_cat or e.get("category") or local_cls.category
            if item.kind == "other" and final_cat == "临时与安装包" and ext not in TEMP_CLEANUP_OTHER_EXTENSIONS:
                final_cat = "工作文档"
            local_cls.category = final_cat
            if e["action"] == "keep":
                local_cls.suggested_zone = "保留在桌面原位"
            else:
                local_cls.suggested_zone = f"{final_cat}/桌面分区大文件夹"
            local_cls.reason = f"从历史事务 {tx.tx_id} 恢复原分类去向（原动作={e['action']}）。"
            classifications[item.id] = local_cls

            action_overrides[item.id] = e["action"]
            category_overrides[item.id] = final_cat

    # 2. Reconstruct all split parent folders and their child folder_reports
    for parent_op_id, children in split_groups.items():
        if not children:
            continue
        parent_id = parent_op_id.removeprefix("op_")
        first_child_src = Path(children[0]["src_path"])
        parent_dir = first_child_src.parent
        parent_key = str(parent_dir.resolve()).lower() if parent_dir.exists() else str(parent_dir).lower()

        live_match = live_items_by_path.get(parent_key)
        if live_match is not None:
            parent_item = live_match
        else:
            parent_item = _make_stub_item(parent_dir, item_id=parent_id)
            parent_item.is_dir = True
            parent_item.kind = "folder"

        if parent_item.id not in seen_item_ids:
            seen_item_ids.add(parent_item.id)
            if not parent_item.inspection and Path(parent_item.path).exists():
                try:
                    parent_item.inspection = inspect_desktop_item(parent_item)
                except Exception:
                    pass
            items.append(parent_item)

        sub_items: list[DesktopItem] = []
        sub_cls_map: dict[str, ItemClassification] = {}
        for ch in children:
            c_src = Path(ch["src_path"])
            c_id = ch["op_id"].split("__", 1)[1] if "__" in ch["op_id"] else f"sub_{uuid.uuid4().hex[:8]}"
            sub_item = _make_stub_item(c_src, item_id=c_id, source="custom_dir")
            if Path(sub_item.path).exists():
                try:
                    sub_item.inspection = inspect_desktop_item(sub_item)
                except Exception:
                    pass
            sub_items.append(sub_item)

            sub_ext = (sub_item.extension or Path(sub_item.name).suffix).lower()
            if sub_ext in NON_CLEANUP_CODE_EXTENSIONS:
                sub_cls = _enforce_code_classification_guardrail(
                    sub_item,
                    _classify_item_locally(sub_item, engine_label="历史事务恢复"),
                )
                c_cat = sub_cls.category
                sub_cls.suggested_zone = f"桌面 {PARTITION_FOLDER_NAMES.get(c_cat, c_cat)}"
            else:
                c_cat = _infer_category_from_dst(ch["dst_path"], tx.archive_root) or ch.get("category") or "工作文档"
                if sub_item.kind == "other" and c_cat == "临时与安装包" and sub_ext not in TEMP_CLEANUP_OTHER_EXTENSIONS:
                    c_cat = "工作文档"
                sub_cls = _classify_item_locally(sub_item, engine_label="历史事务恢复")
                sub_cls.category = c_cat
                sub_cls.suggested_zone = f"桌面 {PARTITION_FOLDER_NAMES.get(c_cat, c_cat)}"
                sub_cls.reason = f"从历史事务 {tx.tx_id} 恢复内部分类为「{c_cat}」。"
            sub_cls_map[sub_item.id] = sub_cls

        sub_cats = _build_category_summaries(sub_items, sub_cls_map)
        sub_rep = DesktopAnalysisReport(
            report_id=f"dir_{uuid.uuid4().hex[:10]}",
            generated_at=_now_str(),
            read_only=True,
            scan_mode="folder_drilldown",
            scanned_paths=[str(parent_dir)],
            current_folder_path=str(parent_dir),
            rows_per_col=8,
            engine_mode="recovered_from_tx",
            total_items=len(sub_items),
            items=sub_items,
            classifications=sub_cls_map,
            categories=sub_cats,
            organization_advice=[f"已从历史事务恢复文件夹「{parent_item.display_name}」内部 {len(sub_items)} 项分类结果。"],
        )
        folder_reports[parent_key] = sub_rep.model_dump()

        breakdown = "、".join(f"{c.category}({c.count})" for c in sub_cats[:4])
        classifications[parent_item.id] = ItemClassification(
            item_id=parent_item.id,
            content_type=f"混合文件夹（含 {len(sub_cats)} 类）" if len(sub_cats) >= 2 else "文档资料文件夹",
            category=sub_cats[0].category if sub_cats else "工作文档",
            suggested_zone="拆入桌面各分区大文件夹",
            confidence=0.92,
            summary=f"已从历史事务恢复内含 {len(sub_items)} 项：{breakdown}。双击可直接浏览。",
            reason=f"从 {tx.tx_id} 恢复原有的拆分分类方案。",
            tags=["事务恢复", "混合文件夹"],
            evidence_source="历史事务恢复",
        )
        action_overrides[parent_item.id] = "split_folder"

    # 3. Include any virtual system_shell / uwp_app / newly added live desktop items
    for v_it in live_virtual_items:
        if v_it.id not in seen_item_ids:
            seen_item_ids.add(v_it.id)
            v_it.inspection = inspect_desktop_item(v_it)
            items.append(v_it)
            classifications[v_it.id] = _classify_item_locally(v_it, engine_label="系统桌面识别")

    for l_it in live_items_by_path.values():
        if l_it.id not in seen_item_ids:
            seen_item_ids.add(l_it.id)
            try:
                l_it.inspection = inspect_desktop_item(l_it)
            except Exception:
                pass
            items.append(l_it)
            classifications[l_it.id] = _classify_item_locally(l_it, engine_label="桌面补充识别")

    if not scanned_paths:
        parents = {str(Path(e["src_path"]).parent) for e in top_entries}
        if parents:
            scanned_paths = sorted(parents, key=lambda s: ("public" in s.lower(), len(s)))

    # Sort items by Windows position if available
    items.sort(key=lambda it: (it.position.col, it.position.row, it.display_name.lower()))

    categories = _build_category_summaries(items, classifications)
    advice = [
        f"已从事务 {tx.tx_id} 完整恢复上次识别的 {len(items)} 个桌面项与 {len(folder_reports)} 个文件夹内部（共 292 条记录）。",
        "已自动套用新版「桌面就地分区大文件夹」方案（在桌面创建 【工作文档】、【学习与资料】 等大文件夹并生成 桌面整理说明.md）。",
    ]

    report = DesktopAnalysisReport(
        report_id=f"rep_rec_{uuid.uuid4().hex[:8]}",
        generated_at=_now_str(),
        read_only=True,
        scan_mode="windows_desktop" if scan_live_desktop and scanned_paths else "custom_dir",
        scanned_paths=scanned_paths,
        current_folder_path=scanned_paths[0] if scanned_paths else None,
        rows_per_col=rows_per_col,
        wallpaper_data_uri=wallpaper_uri,
        engine_mode="recovered_from_tx",
        llm_provider="qwen (recovered)",
        llm_model="recovered_from_tx",
        total_items=len(items),
        items=items,
        classifications=classifications,
        categories=categories,
        folder_reports=folder_reports,
        organization_advice=advice,
        agent_trace=[
            AgentTraceStep(
                step_index=1,
                phase="历史恢复",
                action="recover_from_tx",
                detail=f"从 {tx.tx_id} 恢复 292 条原始识别与分类去向，并切换为桌面大文件夹分区模式",
                timestamp=_now_str(),
            )
        ],
    )

    desktop_root = scanned_paths[0] if scanned_paths else None
    plan = build_organization_plan(
        report,
        archive_root=desktop_root,
        action_overrides=action_overrides,
        category_overrides=category_overrides,
    )

    # Persist to .cache so UI loads them automatically on launch
    target_cache_dir.mkdir(parents=True, exist_ok=True)
    (target_cache_dir / "latest_report.json").write_text(report.model_dump_json(), encoding="utf-8")
    (target_cache_dir / "latest_plan.json").write_text(plan.model_dump_json(), encoding="utf-8")

    return tx, report, plan


def main() -> None:
    parser = argparse.ArgumentParser(description="从历史事务日志恢复识别结果与桌面大文件夹分区方案")
    parser.add_argument("--tx-id", default="tx_20261127_182436_8d1289", help="要恢复的事务 ID")
    parser.add_argument("--no-live-scan", action="store_true", help="跳过本机实时桌面图标/壁纸读取")
    args = parser.parse_args()

    tx, report, plan = recover_report_and_plan_from_tx(
        tx_id=args.tx_id,
        scan_live_desktop=not args.no_live_scan,
        perform_rollback_if_needed=True,
    )
    print(f"恢复成功！事务 {tx.tx_id} 状态: {tx.status}")
    print(f"已恢复桌面项目: {report.total_items} 项（含 {len(report.folder_reports)} 个混合文件夹内部明细）")
    print(f"已生成新版桌面分区方案 ({plan.plan_id}) -> 目标目录: {plan.archive_root}")
    print("方案摘要:", json.dumps(plan.summary, ensure_ascii=False))
    print(f"已保存到缓存: {DEFAULT_CACHE_DIR}")


if __name__ == "__main__":
    main()
