"""Comprehensive offline tests for DesktopLens Agent (never accesses user's real desktop)."""

from __future__ import annotations

import hashlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_agent.agent import run_desktop_agent
from desktop_agent.config import LLMConfig
from desktop_agent.demo_builder import (
    build_synthetic_docx,
    build_synthetic_lnk,
    build_synthetic_pdf,
    create_demo_desktop,
)
from desktop_agent.exporter import export_standalone_html
from desktop_agent.inspectors.document_inspector import inspect_docx, inspect_pdf
from desktop_agent.inspectors.folder_inspector import inspect_folder
from desktop_agent.inspectors.shortcut_inspector import inspect_shortcut_or_exe
from desktop_agent.llm_client import UnifiedLLMClient
from desktop_agent.server import ServerState, make_handler


def _snapshot_tree_hashes(root: Path) -> dict[str, tuple[str, int]]:
    """Capture SHA-256 and mtime_ns of every file in a directory to verify strict read-only execution."""
    snap: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            snap[str(p.relative_to(root))] = (digest, p.stat().st_mtime_ns)
    return snap


class TestInspectors(unittest.TestCase):
    def test_lnk_and_url_shortcut_inspection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            lnk_path = tmp_dir / "Visual Studio Code.lnk"
            lnk_path.write_bytes(
                build_synthetic_lnk(
                    target_path=r"C:\Program Files\Microsoft VS Code\Code.exe",
                    description="VS Code IDE",
                    working_dir=r"D:\Workspace",
                )
            )
            res = inspect_shortcut_or_exe(lnk_path)
            self.assertTrue(res.success)
            self.assertIn("Code.exe", res.target_path or "")
            self.assertTrue(any("开发工具" in c for c in res.clues))

            url_path = tmp_dir / "Steam.url"
            url_path.write_text("[InternetShortcut]\nURL=steam://rungameid/570\n", encoding="utf-8")
            url_res = inspect_shortcut_or_exe(url_path)
            self.assertTrue(url_res.success)
            self.assertEqual(url_res.target_url, "steam://rungameid/570")

    def test_docx_inspection_chinese_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            doc_path = Path(tmp) / "产品周报.docx"
            build_synthetic_docx(
                doc_path,
                title="2026Q4研发周报",
                author="张三",
                paragraphs=["本周完成了桌面整理Agent的PDF解析模块", "下周继续联调可视化界面"],
            )
            res = inspect_docx(doc_path)
            self.assertTrue(res.success)
            self.assertEqual(res.title, "2026Q4研发周报")
            self.assertEqual(res.author, "张三")
            self.assertIn("PDF解析模块", res.text_excerpt)

    def test_pdf_inspection_compressed_tounicode_chinese(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "外包合同.pdf"
            build_synthetic_pdf(
                pdf_path,
                title="软件开发外包合同",
                author="法务部",
                lines=[
                    "甲方：星辰公司 乙方：云帆工作室",
                    "第一条 保密条款与违约责任",
                ],
            )
            res = inspect_pdf(pdf_path)
            self.assertTrue(res.success)
            self.assertEqual(res.title, "软件开发外包合同")
            self.assertEqual(res.page_count, 1)
            self.assertIn("保密条款", res.text_excerpt)

    def test_folder_inspection_markers_and_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "my_python_app"
            proj.mkdir()
            (proj / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
            (proj / "README.md").write_text("# Demo App\n代码项目说明", encoding="utf-8")
            (proj / "main.py").write_text("print('hi')\n", encoding="utf-8")
            # Heavy ignored dir should not explode file count
            nm = proj / "node_modules"
            nm.mkdir()
            (nm / "junk.js").write_text("x", encoding="utf-8")

            res = inspect_folder(proj)
            self.assertTrue(res.success)
            self.assertEqual(res.folder_stats["total_files"], 3)
            self.assertTrue(any("Python 项目" in m for m in res.folder_stats["markers"]))
            self.assertIn("代码项目说明", res.text_excerpt)

    def test_large_photography_folder_fast_and_bounded(self) -> None:
        from desktop_agent.agent import analyze_folder_contents

        with tempfile.TemporaryDirectory() as tmp:
            photo_dir = Path(tmp) / "摄影"
            photo_dir.mkdir()
            for i in range(600):
                ext = ".cr2" if i % 2 == 0 else ".jpg"
                (photo_dir / f"IMG_{i:04d}{ext}").write_bytes(b"RAW" if ext == ".cr2" else b"\xff\xd8\xff")

            t0 = time.monotonic()
            ins = inspect_folder(photo_dir)
            elapsed_ins = time.monotonic() - t0
            self.assertTrue(ins.success)
            self.assertLess(elapsed_ins, 2.0)

            t1 = time.monotonic()
            rep = analyze_folder_contents(photo_dir, llm_config=LLMConfig(provider="local"), max_items=80)
            elapsed_open = time.monotonic() - t1
            self.assertEqual(rep.total_items, 80)
            self.assertEqual(rep.engine_mode, "fast_media_local")
            self.assertLess(elapsed_open, 2.0)

    def test_large_binary_pdf_no_regex_hang(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            big_pdf = Path(tmp) / "huge_scan.pdf"
            # 7 MB binary blob simulating scanned ebook with unbalanced parens inside binary data
            header = b"%PDF-1.4\n1 0 obj\n<< /Title (Big Photography Book) >>\nendobj\n"
            noise = (b"(" + b"A" * 5000 + b"\\") * 1400
            big_pdf.write_bytes(header + noise + b"\n%%EOF\n")

            t0 = time.monotonic()
            res = inspect_pdf(big_pdf)
            elapsed = time.monotonic() - t0
            self.assertTrue(res.success)
            self.assertEqual(res.title, "Big Photography Book")
            self.assertLess(elapsed, 2.0)


class TestAgentPipelineAndReadOnly(unittest.TestCase):
    def test_demo_desktop_local_fallback_and_strict_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = Path(tmp) / "demo_desktop"
            create_demo_desktop(demo_dir)
            before_snap = _snapshot_tree_hashes(demo_dir)

            cfg = LLMConfig(provider="local")
            report = run_desktop_agent(scan_mode="custom_dir", target_dir=demo_dir, llm_config=cfg)

            after_snap = _snapshot_tree_hashes(demo_dir)
            self.assertEqual(before_snap, after_snap, "Agent MUST NOT modify any desktop file")
            self.assertTrue(report.read_only)
            self.assertEqual(report.engine_mode, "local_fallback")
            self.assertEqual(report.total_items, 18)

            by_name = {it.name: report.classifications[it.id] for it in report.items}
            self.assertIn("混合文件夹", by_name["打印版"].content_type)
            self.assertIn("工作文档(1)", by_name["打印版"].summary)
            # Verify all folders (and nested src) were eagerly pre-analyzed up front
            mixed_key = str((demo_dir / "打印版").resolve()).lower()
            nested_src_key = str((demo_dir / "智能助手前端工程_源码" / "src").resolve()).lower()
            self.assertIn(mixed_key, report.folder_reports)
            self.assertIn(nested_src_key, report.folder_reports)
            self.assertEqual(report.folder_reports[mixed_key]["total_items"], 3)
            self.assertEqual(by_name["Visual Studio Code.lnk"].category, "开发与项目")
            self.assertEqual(by_name["微信 WeChat.lnk"].category, "软件与常用工具")
            self.assertEqual(by_name["Steam.url"].category, "生活与娱乐")
            self.assertEqual(by_name["NodeJS_v24_Setup_Installer.exe"].category, "临时与安装包")
            self.assertEqual(by_name["技术开发外包协议_2026终版.pdf"].category, "工作文档")
            self.assertEqual(by_name["Attention_Is_All_You_Need_中文精读.pdf"].category, "学习与资料")
            self.assertEqual(by_name["11月差旅报销电子发票汇总.pdf"].category, "财务与票据")
            self.assertEqual(by_name["2026Q4产品研发周报_第12周.docx"].category, "工作文档")
            self.assertEqual(by_name["深度学习课程读书笔记.docx"].category, "学习与资料")
            self.assertEqual(by_name["2026部门预算与报销明细.xlsx"].category, "财务与票据")
            self.assertEqual(by_name["智能助手前端工程_源码"].category, "开发与项目")
            self.assertEqual(by_name["机器学习课程资料"].category, "学习与资料")
            self.assertEqual(by_name["临时截图与未整理杂项"].category, "临时与安装包")

    def test_llm_first_agent_with_tool_calling_mock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = Path(tmp) / "demo_desktop"
            demo_dir.mkdir()
            build_synthetic_pdf(
                demo_dir / "未命名文档123.pdf",
                title="保密协议",
                author="法务",
                lines=["甲方与乙方签署年度技术保密协议"],
            )
            cfg = LLMConfig(provider="openai", openai_api_key="sk-test-fake", openai_model="gpt-4o-mini")

            call_counter = {"n": 0}

            def fake_run_openai(self, system_prompt, user_prompt, tools_schema, tool_executor, max_tool_rounds):
                call_counter["n"] += 1
                # Simulate Agent invoking inspect_item_deeply tool first!
                payload = json.loads(user_prompt.split("：\n", 1)[1])
                iid = payload[0]["item_id"]
                tool_res = json.loads(tool_executor("inspect_item_deeply", {"item_id": iid}))
                assert "保密协议" in tool_res["full_excerpt"]
                return {
                    "items": [
                        {
                            "item_id": iid,
                            "content_type": "技术保密协议 (PDF)",
                            "category": "工作文档",
                            "suggested_zone": "工作文档/合同与法务",
                            "confidence": 0.96,
                            "summary": "包含甲乙方保密义务的正式技术保密协议 PDF。",
                            "reason": "调用深度解析工具后确认正文包含‘甲方与乙方签署年度技术保密协议’。",
                            "tags": ["保密协议", "法务", "PDF"],
                        }
                    ],
                    "organization_advice": ["建议将法务合同统一归入工作文档/合同与法务目录。"],
                }

            with patch.object(UnifiedLLMClient, "_run_openai", new=fake_run_openai):
                report = run_desktop_agent(scan_mode="custom_dir", target_dir=demo_dir, llm_config=cfg)

            self.assertEqual(call_counter["n"], 1)
            self.assertEqual(report.engine_mode, "llm_agent")
            self.assertEqual(report.llm_provider, "openai")
            cls = list(report.classifications.values())[0]
            self.assertEqual(cls.content_type, "技术保密协议 (PDF)")
            self.assertEqual(cls.category, "工作文档")
            self.assertTrue(any(s.action == "inspect_item_deeply" for s in report.agent_trace))

    def test_qwen_dashscope_config_resolution(self) -> None:
        from desktop_agent.config import load_llm_config

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "LLM_PROVIDER=qwen\nDASHSCOPE_API_KEY=sk-qwen-test\nQWEN_MODEL=qwen-plus\n",
                encoding="utf-8",
            )
            cfg = load_llm_config(env_path)
            provider, key, base_url, model = cfg.resolve_active_provider()
            self.assertEqual(provider, "qwen")
            self.assertEqual(key, "sk-qwen-test")
            self.assertEqual(base_url, "https://dashscope.aliyuncs.com/compatible-mode/v1")
            self.assertEqual(model, "qwen-plus")
            client = UnifiedLLMClient(cfg)
            self.assertTrue(client.is_available)


class _InMemorySocket:
    """Minimal socket adapter for driving BaseHTTPRequestHandler cleanly without OS port binding."""

    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        return None


def _dispatch_http(handler_cls, method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    payload_bytes = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [
        f"{method} {path} HTTP/1.1",
        "Host: localhost",
        f"Content-Length: {len(payload_bytes)}",
    ]
    if body is not None:
        headers.append("Content-Type: application/json")
    raw_req = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + payload_bytes
    sock = _InMemorySocket(raw_req)
    handler_cls(sock, ("127.0.0.1", 0), None)
    raw_resp = sock._wfile.getvalue().decode("utf-8")
    head, resp_body = raw_resp.split("\r\n\r\n", 1)
    status_code = int(head.splitlines()[0].split()[1])
    return status_code, resp_body


class TestWebServerAndExporter(unittest.TestCase):
    def test_server_api_readonly_and_html_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = Path(tmp) / "demo_desktop"
            create_demo_desktop(demo_dir)

            state = ServerState(
                default_demo_dir=demo_dir,
                tx_dir=Path(tmp) / "tx_logs",
                cache_dir=Path(tmp) / "cache",
            )
            handler_cls = make_handler(state)

            with patch("desktop_agent.server.load_llm_config", return_value=LLMConfig(provider="local")):
                # 1. Check status & index HTML
                code, html_index = _dispatch_http(handler_cls, "GET", "/")
                self.assertEqual(code, 200)
                self.assertIn("DesktopLens Agent", html_index)

                code, status_raw = _dispatch_http(handler_cls, "GET", "/api/status")
                self.assertEqual(code, 200)
                status = json.loads(status_raw)
                self.assertTrue(status["read_only"])
                self.assertTrue(status["demo_exists"])

                # 2. Trigger scan on demo_desktop
                code, scan_raw = _dispatch_http(handler_cls, "POST", "/api/scan", {"mode": "demo"})
                self.assertEqual(code, 202)
                job_id = json.loads(scan_raw)["job_id"]

                job_data = None
                for _ in range(40):
                    code, job_raw = _dispatch_http(handler_cls, "GET", f"/api/jobs/{job_id}")
                    self.assertEqual(code, 200)
                    job_data = json.loads(job_raw)
                    if job_data["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.05)

                self.assertIsNotNone(job_data)
                self.assertEqual(job_data["status"], "completed")
                self.assertEqual(job_data["report"]["total_items"], 18)

                # 2b. Verify folder was already pre-analyzed and cached during scan
                mixed_folder_path = str(demo_dir / "打印版")
                self.assertIn(str(Path(mixed_folder_path).resolve()).lower(), job_data["report"]["folder_reports"])
                code, folder_raw = _dispatch_http(handler_cls, "POST", "/api/folder/open", {"path": mixed_folder_path})
                self.assertEqual(code, 200)
                folder_payload = json.loads(folder_raw)
                self.assertTrue(folder_payload["cached"])
                folder_rep = folder_payload["report"]
                self.assertEqual(folder_rep["total_items"], 3)
                sub_cats = {
                    it["name"]: folder_rep["classifications"][it["id"]]["category"]
                    for it in folder_rep["items"]
                }
                self.assertEqual(sub_cats["房屋租赁合同.pdf"], "工作文档")
                self.assertEqual(sub_cats["出差发票报销.pdf"], "财务与票据")
                self.assertEqual(sub_cats["计量经济学复习讲义.pdf"], "学习与资料")

                # 3. Export standalone HTML
                code, html = _dispatch_http(handler_cls, "GET", "/api/export-html")
                self.assertEqual(code, 200)
                self.assertIn("window.__STANDALONE_REPORT__ =", html)
                self.assertIn("DesktopLens Agent", html)
                self.assertIn("技术开发外包协议_2026终版.pdf", html)

                # 4. Ensure delete endpoints are strictly absent (HTTP 404)
                for forbidden in ("/api/move", "/api/delete", "/api/rename"):
                    code, err_raw = _dispatch_http(handler_cls, "POST", forbidden, {})
                    self.assertEqual(code, 404)
                    self.assertIn("不提供删除", err_raw)

    def test_standalone_html_escapes_script_tags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            demo_dir = Path(tmp) / "demo"
            demo_dir.mkdir()
            (demo_dir / "note.txt").write_text("hello </script> world", encoding="utf-8")
            rep = run_desktop_agent(
                scan_mode="custom_dir",
                target_dir=demo_dir,
                llm_config=LLMConfig(provider="local"),
            )
            html = export_standalone_html(rep)
            self.assertNotIn("hello </script> world", html)
            self.assertIn("<\\/script>", html)

    def test_windows_column_clustering_and_layout(self) -> None:
        from desktop_agent.models import DesktopItem
        from desktop_agent.scanner import _assign_positions, _cluster_coords

        centers = _cluster_coords([24, 26, 25, 124, 126, 224], tolerance=20)
        self.assertEqual(len(centers), 3)

        items = [
            DesktopItem(id=f"id_{i}", name=f"item_{i}", display_name=f"item_{i}", path=f"C:/demo/{i}")
            for i in range(12)
        ]
        _assign_positions(items, {}, ui_slots={}, rows_per_col=10)
        # First 10 items fill column 0 (rows 0..9), next 2 fill column 1 (rows 0..1)
        self.assertEqual((items[0].position.col, items[0].position.row), (0, 0))
        self.assertEqual((items[9].position.col, items[9].position.row), (0, 9))
        self.assertEqual((items[10].position.col, items[10].position.row), (1, 0))
        self.assertEqual((items[11].position.col, items[11].position.row), (1, 1))


class TestV2SafeOrganizer(unittest.TestCase):
    def test_v2_plan_safety_locks_and_conflict_resolution(self) -> None:
        from desktop_agent.models import DesktopItem
        from desktop_agent.organizer import build_organization_plan

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            demo_dir = tmp_path / "demo_desktop"
            create_demo_desktop(demo_dir)
            # Create a duplicate filename at root and inside 打印版 to test collision resolution
            build_synthetic_pdf(
                demo_dir / "房屋租赁合同.pdf",
                title="房屋租赁合同副本",
                author="行政",
                lines=["甲方乙方租赁合同条款"],
            )

            report = run_desktop_agent(scan_mode="custom_dir", target_dir=demo_dir, llm_config=LLMConfig(provider="local"))
            # Add virtual locked items (system_shell & public_desktop)
            report.items.append(
                DesktopItem(
                    id="item_recycle",
                    name="回收站",
                    display_name="回收站",
                    path="shell://回收站",
                    source="user_desktop",
                    kind="system_shell",
                )
            )
            report.items.append(
                DesktopItem(
                    id="item_pub",
                    name="SharedApp.lnk",
                    display_name="SharedApp",
                    path=str(demo_dir / "SharedApp.lnk"),
                    source="public_desktop",
                    kind="software_shortcut",
                )
            )

            # Default archive root should be the desktop itself (in-place partition folders)
            default_plan = build_organization_plan(report)
            self.assertEqual(Path(default_plan.archive_root), demo_dir.resolve())

            archive_root = tmp_path / "archive_out"
            # Attempting to place archive_root inside an existing desktop subfolder must fail
            with self.assertRaises(ValueError):
                build_organization_plan(report, archive_root=str(demo_dir / "打印版"))

            # Attempting to split a code folder must be intercepted to move_folder
            code_item = next(it for it in report.items if it.name == "智能助手前端工程_源码")
            plan = build_organization_plan(
                report,
                archive_root=str(archive_root),
                action_overrides={code_item.id: "split_folder"},
            )
            self.assertTrue(plan.zero_delete_guarantee)
            self.assertEqual(plan.summary["deletes"], 0)
            self.assertTrue(any("已拦截对代码工程" in w for w in plan.warnings))

            op_by_id = {op.item_id: op for op in plan.operations}
            self.assertTrue(op_by_id["item_recycle"].locked)
            self.assertEqual(op_by_id["item_recycle"].action, "keep")
            self.assertTrue(op_by_id["item_pub"].locked)
            self.assertEqual(op_by_id["item_pub"].action, "keep")
            self.assertEqual(op_by_id[code_item.id].action, "move_folder")

            # Verify collision resolution between root 房屋租赁合同.pdf and 打印版/房屋租赁合同.pdf
            split_op = next(op for op in plan.operations if op.name == "打印版")
            root_dup_op = next(op for op in plan.operations if op.name == "房屋租赁合同.pdf")
            self.assertEqual(split_op.action, "split_folder")
            all_dsts = [op.dst_path for op in plan.operations if op.dst_path and op.action != "split_folder"]
            all_dsts.extend(c["dst_path"] for c in split_op.child_ops)
            self.assertEqual(len(all_dsts), len(set(p.lower() for p in all_dsts)))
            self.assertTrue(root_dup_op.conflict_resolved or any(c["conflict_resolved"] for c in split_op.child_ops))

    def test_v2_execute_conservation_and_full_rollback(self) -> None:
        from desktop_agent.organizer import build_organization_plan, execute_organization_plan, rollback_transaction

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            demo_dir = tmp_path / "demo_desktop"
            create_demo_desktop(demo_dir)
            before_snap = _snapshot_tree_hashes(demo_dir)

            report = run_desktop_agent(scan_mode="custom_dir", target_dir=demo_dir, llm_config=LLMConfig(provider="local"))
            tx_dir = tmp_path / "tx_logs"

            # Execute using default in-place Desktop partition folders (no external archive root)
            plan = build_organization_plan(report)
            self.assertEqual(Path(plan.archive_root), demo_dir.resolve())
            tx = execute_organization_plan(plan, tx_dir=tx_dir)

            self.assertTrue(tx.conservation_ok)
            self.assertEqual(tx.status, "completed")
            self.assertEqual(tx.conservation_report["deleted"], 0)
            self.assertEqual(
                tx.conservation_report["committed"] + tx.conservation_report["kept"] + tx.conservation_report["skipped"],
                tx.conservation_report["total_before"],
            )
            # Each category created a big partition folder directly on the desktop
            self.assertTrue((demo_dir / "【待确认清理区】" / "NodeJS_v24_Setup_Installer.exe").exists())
            self.assertTrue((demo_dir / "【学习与资料】" / "机器学习课程资料").is_dir())
            self.assertTrue((demo_dir / "【工作文档】" / "房屋租赁合同.pdf").exists())
            self.assertTrue((demo_dir / "【财务与票据】" / "出差发票报销.pdf").exists())
            # Shortcut stayed in place
            self.assertTrue((demo_dir / "Visual Studio Code.lnk").exists())
            # Markdown guide file generated on desktop
            guide_md = demo_dir / "桌面整理说明.md"
            self.assertTrue(guide_md.exists())
            guide_text = guide_md.read_text(encoding="utf-8")
            self.assertIn("桌面整理说明", guide_text)
            self.assertIn("【工作文档】", guide_text)
            self.assertIn("房屋租赁合同.pdf", guide_text)
            # Mixed-category folders split: files moved and empty dirs backed up inside 【待确认清理区】
            self.assertFalse((demo_dir / "打印版").exists())
            self.assertEqual(len(tx.empty_dirs_moved), 2)
            self.assertTrue(all(Path(d["backup"]).exists() for d in tx.empty_dirs_moved))

            # Re-scanning after organizing should lock partition folders and 桌面整理说明.md
            rescan_rep = run_desktop_agent(scan_mode="custom_dir", target_dir=demo_dir, llm_config=LLMConfig(provider="local"))
            rescan_plan = build_organization_plan(rescan_rep)
            rescan_ops = {op.name: op for op in rescan_plan.operations}
            self.assertTrue(rescan_ops["桌面整理说明.md"].locked)
            self.assertTrue(rescan_ops["【工作文档】"].locked)

            # Rollback and verify 100% byte-for-byte identity with pre-execution snapshot
            tx_rb = rollback_transaction(tx.tx_id, tx_dir=tx_dir)
            self.assertEqual(tx_rb.status, "rolled_back")
            self.assertFalse(guide_md.exists())
            self.assertFalse((demo_dir / "【工作文档】").exists())
            after_rb_snap = _snapshot_tree_hashes(demo_dir)
            self.assertEqual(before_snap, after_rb_snap)

    def test_v2_rollback_interrupted_running_transaction(self) -> None:
        from desktop_agent.models import TransactionEntry, TransactionRecord
        from desktop_agent.organizer import rollback_transaction

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            desktop = tmp_path / "desk"
            desktop.mkdir()
            f_moved = desktop / "a.txt"
            f_pending = desktop / "b.txt"
            f_pending.write_text("stay", encoding="utf-8")
            dst_dir = tmp_path / "arch" / "【工作文档】"
            dst_dir.mkdir(parents=True)
            moved_dst = dst_dir / "a.txt"
            moved_dst.write_text("moved_content", encoding="utf-8")

            tx_dir = tmp_path / "tx_logs"
            tx_dir.mkdir()
            tx = TransactionRecord(
                tx_id="tx_interrupted_01",
                plan_id="plan_1",
                created_at="2026-11-27 18:24:36",
                archive_root=str(tmp_path / "arch"),
                status="running",
                entries=[
                    TransactionEntry(
                        op_id="op1",
                        action="move",
                        display_name="a.txt",
                        src_path=str(f_moved),
                        dst_path=str(moved_dst),
                        status="committed",
                    ),
                    TransactionEntry(
                        op_id="op2",
                        action="move",
                        display_name="b.txt",
                        src_path=str(f_pending),
                        dst_path=str(dst_dir / "b.txt"),
                        status="pending",
                    ),
                ],
            )
            (tx_dir / "tx_interrupted_01.json").write_text(tx.model_dump_json(), encoding="utf-8")

            rb = rollback_transaction("tx_interrupted_01", tx_dir=tx_dir)
            self.assertEqual(rb.status, "rolled_back")
            self.assertTrue(f_moved.exists())
            self.assertEqual(f_moved.read_text(encoding="utf-8"), "moved_content")
            self.assertTrue(f_pending.exists())
            self.assertFalse(moved_dst.exists())
            self.assertEqual(rb.entries[1].status, "skipped")

    def test_v2_server_plan_execute_rollback_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            demo_dir = tmp_path / "demo_desktop"
            create_demo_desktop(demo_dir)
            before_snap = _snapshot_tree_hashes(demo_dir)

            cache_dir = tmp_path / "cache"
            tx_dir = tmp_path / "tx_logs"
            state = ServerState(default_demo_dir=demo_dir, tx_dir=tx_dir, cache_dir=cache_dir)
            handler_cls = make_handler(state)

            with patch("desktop_agent.server.load_llm_config", return_value=LLMConfig(provider="local")):
                code, scan_raw = _dispatch_http(handler_cls, "POST", "/api/scan", {"mode": "demo"})
                self.assertEqual(code, 202)
                job_id = json.loads(scan_raw)["job_id"]
                for _ in range(40):
                    _, jr = _dispatch_http(handler_cls, "GET", f"/api/jobs/{job_id}")
                    if json.loads(jr)["status"] == "completed":
                        break
                    time.sleep(0.05)

                archive_root = str(tmp_path / "api_archive")
                code, plan_raw = _dispatch_http(handler_cls, "POST", "/api/plan/build", {"archive_root": archive_root})
                self.assertEqual(code, 200)
                plan_id = json.loads(plan_raw)["plan"]["plan_id"]

                # Simulate server restart: fresh ServerState reloads latest report & plan from cache_dir
                restarted_state = ServerState(default_demo_dir=demo_dir, tx_dir=tx_dir, cache_dir=cache_dir)
                restarted_handler = make_handler(restarted_state)
                code, rep_raw = _dispatch_http(restarted_handler, "GET", "/api/result/latest")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(rep_raw)["report"]["total_items"], 18)
                code, p2_raw = _dispatch_http(restarted_handler, "GET", "/api/plan/latest")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(p2_raw)["plan"]["plan_id"], plan_id)

                # Reject unconfirmed execution
                code, _ = _dispatch_http(handler_cls, "POST", "/api/plan/execute", {"plan_id": plan_id, "confirmed": False})
                self.assertEqual(code, 400)

                # Confirm and execute
                code, exec_raw = _dispatch_http(handler_cls, "POST", "/api/plan/execute", {"plan_id": plan_id, "confirmed": True})
                self.assertEqual(code, 200)
                tx = json.loads(exec_raw)["transaction"]
                self.assertTrue(tx["conservation_ok"])

                # List transactions
                code, txs_raw = _dispatch_http(handler_cls, "GET", "/api/transactions")
                self.assertEqual(code, 200)
                self.assertEqual(len(json.loads(txs_raw)["transactions"]), 1)

                # Rollback via API
                code, rb_raw = _dispatch_http(handler_cls, "POST", "/api/transactions/rollback", {"tx_id": tx["tx_id"]})
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(rb_raw)["transaction"]["status"], "rolled_back")
                self.assertEqual(before_snap, _snapshot_tree_hashes(demo_dir))

    def test_v2_recover_from_transaction_script(self) -> None:
        from desktop_agent.organizer import build_organization_plan, execute_organization_plan
        from recover_from_tx import recover_report_and_plan_from_tx

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            demo_dir = tmp_path / "demo_desktop"
            create_demo_desktop(demo_dir)
            before_snap = _snapshot_tree_hashes(demo_dir)

            report = run_desktop_agent(scan_mode="custom_dir", target_dir=demo_dir, llm_config=LLMConfig(provider="local"))
            ext_archive = tmp_path / "old_ext_archive"
            tx_dir = tmp_path / "tx_logs"
            cache_dir = tmp_path / "cache"

            # Simulate an old-style external archive organization first
            old_plan = build_organization_plan(report, archive_root=str(ext_archive))
            old_tx = execute_organization_plan(old_plan, tx_dir=tx_dir)

            # Recover: rolls back old_tx, restores 100% of files, rebuilds report + new in-place Desktop partition plan
            tx_after, rec_report, new_plan = recover_report_and_plan_from_tx(
                old_tx.tx_id,
                tx_dir=tx_dir,
                cache_dir=cache_dir,
                scan_live_desktop=False,
                perform_rollback_if_needed=True,
            )
            self.assertEqual(tx_after.status, "rolled_back")
            self.assertEqual(before_snap, _snapshot_tree_hashes(demo_dir))
            self.assertEqual(rec_report.total_items, 18)
            self.assertEqual(Path(new_plan.archive_root), demo_dir.resolve())
            self.assertTrue((cache_dir / "latest_report.json").exists())
            self.assertTrue((cache_dir / "latest_plan.json").exists())

            # Verify split folder '打印版' was recovered with its 3 inner items & new 【...】 targets
            split_op = next(op for op in new_plan.operations if op.name == "打印版")
            self.assertEqual(split_op.action, "split_folder")
            self.assertEqual(len(split_op.child_ops), 3)
            self.assertTrue(any("【工作文档】" in c["dst_path"] for c in split_op.child_ops))
            self.assertTrue(any("【财务与票据】" in c["dst_path"] for c in split_op.child_ops))
            self.assertTrue(any("【学习与资料】" in c["dst_path"] for c in split_op.child_ops))

            # Verify ServerState automatically loads recovered report & plan
            restarted = ServerState(default_demo_dir=demo_dir, tx_dir=tx_dir, cache_dir=cache_dir)
            self.assertIsNotNone(restarted.latest_report)
            self.assertIsNotNone(restarted.latest_plan)
            self.assertEqual(restarted.latest_plan.plan_id, new_plan.plan_id)

    def test_statistical_code_formats_and_unknown_extension_safety(self) -> None:
        from desktop_agent.agent import _enforce_code_classification_guardrail
        from desktop_agent.models import ItemClassification
        from desktop_agent.organizer import build_organization_plan

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "desktop"
            root.mkdir()
            (root / "金柯 2026213043 作业4.do").write_text("* 作业4 时间序列模型\nreg y x\n", encoding="utf-8")
            (root / "api_server.py").write_text("# FastAPI API server endpoint\napp = object()\n", encoding="utf-8")
            (root / "mystery_script.py").write_text("x = 1 + 2\n", encoding="utf-8")
            (root / "hw_series.dta").write_bytes(b"\x00stata_binary\xff\xfe\x01\x02")
            (root / "q1_acf.gph").write_bytes(b"\x00gph_graph\xff\xfe")
            (root / "消费.sav").write_bytes(b"$FL2@(#) SPSS DATA FILE\x00\x01\xff")
            (root / "工科.spv").write_bytes(b"PK\x03\x04spss_output_zip\x00\xff")
            (root / "mystery_format.xyz").write_bytes(b"\x01\x02\x03unknown")
            (root / "Miniconda3-Setup.exe").write_bytes(b"MZ" + b"\x00" * 64)

            mixed_dir = root / "金融计量"
            mixed_dir.mkdir()
            (mixed_dir / "李曼可+hw2.do").write_text("tsset date\n", encoding="utf-8")
            (mixed_dir / "sp500.dta").write_bytes(b"\x00dta_data\xff")
            (mixed_dir / "课程实验报告.docx").write_text("stub", encoding="utf-8")

            report = run_desktop_agent(
                scan_mode="custom_dir",
                target_dir=root,
                llm_config=LLMConfig(provider="local"),
                extract_icons=False,
            )
            by_name = {it.name: it for it in report.items}
            cls_by_name = {name: report.classifications[it.id] for name, it in by_name.items()}

            # Recognizable code files go to their functional partitions
            self.assertEqual(by_name["金柯 2026213043 作业4.do"].kind, "text_code")
            self.assertEqual(cls_by_name["金柯 2026213043 作业4.do"].category, "学习与资料")
            self.assertEqual(cls_by_name["api_server.py"].category, "开发与项目")

            # Unrecognizable code/stat files fall back to 【代码文件】 (never 【待确认清理区】)
            for code_name in (
                "mystery_script.py",
                "hw_series.dta",
                "q1_acf.gph",
                "消费.sav",
                "工科.spv",
            ):
                self.assertEqual(by_name[code_name].kind, "text_code", code_name)
                self.assertEqual(cls_by_name[code_name].category, "代码文件", code_name)

            # Binary stat formats must not leak binary bytes into text_excerpt
            for bin_stat in ("hw_series.dta", "q1_acf.gph", "消费.sav", "工科.spv"):
                self.assertEqual(by_name[bin_stat].inspection.text_excerpt, "", bin_stat)

            # Unknown extensions must NOT auto-classify as cleanup quarantine
            self.assertEqual(by_name["mystery_format.xyz"].kind, "other")
            self.assertNotEqual(cls_by_name["mystery_format.xyz"].category, "临时与安装包")
            self.assertLess(cls_by_name["mystery_format.xyz"].confidence, 0.70)

            plan = build_organization_plan(report, archive_root=str(root))
            op_by_name = {Path(op.src_path).name: op for op in plan.operations}
            self.assertEqual(op_by_name["金柯 2026213043 作业4.do"].action, "move")
            self.assertIn("【学习与资料】", op_by_name["金柯 2026213043 作业4.do"].dst_path or "")
            self.assertEqual(op_by_name["api_server.py"].action, "move")
            self.assertIn("【开发与项目】", op_by_name["api_server.py"].dst_path or "")

            for code_display in (
                "mystery_script.py",
                "hw_series.dta",
                "q1_acf.gph",
                "消费.sav",
                "工科.spv",
            ):
                op = op_by_name[code_display]
                self.assertEqual(op.action, "move", code_display)
                self.assertIn("【代码文件】", op.dst_path or "", code_display)
                self.assertNotIn("【待确认清理区】", op.dst_path or "", code_display)

            xyz_op = op_by_name["mystery_format.xyz"]
            self.assertEqual(xyz_op.action, "keep")
            self.assertFalse(xyz_op.selected)
            self.assertEqual(xyz_op.risk_level, "review")

            exe_op = op_by_name["Miniconda3-Setup.exe"]
            self.assertEqual(exe_op.action, "quarantine")
            self.assertIn("【待确认清理区】", exe_op.dst_path or "")

            # Split children inside mixed coursework folder split cleanly by purpose
            mixed_op = op_by_name["金融计量"]
            self.assertEqual(mixed_op.action, "split_folder")
            child_by_name = {c["name"]: c for c in mixed_op.child_ops}
            self.assertIn("【学习与资料】", child_by_name["李曼可+hw2.do"]["dst_path"])
            self.assertIn("【代码文件】", child_by_name["sp500.dta"]["dst_path"])

            # Guardrail preserves valid functional LLM category and overrides cleanup misclassifications
            study_cls = ItemClassification(
                item_id=by_name["金柯 2026213043 作业4.do"].id,
                content_type="Stata 课程作业代码",
                category="学习与资料",
                suggested_zone="学习与资料/课程作业",
                confidence=0.92,
                summary="homework",
                reason="homework filename",
                evidence_source="mock-llm",
            )
            self.assertEqual(
                _enforce_code_classification_guardrail(by_name["金柯 2026213043 作业4.do"], study_cls).category,
                "学习与资料",
            )
            wrong_cls = ItemClassification(
                item_id=by_name["hw_series.dta"].id,
                content_type="未知文件",
                category="临时与安装包",
                suggested_zone="临时归档/待清理",
                confidence=0.80,
                summary="misclassified",
                reason="mock llm mistake",
                evidence_source="mock-llm",
            )
            self.assertEqual(
                _enforce_code_classification_guardrail(by_name["hw_series.dta"], wrong_cls).category,
                "代码文件",
            )

    def test_fix_cleanup_code_files_migration_and_rollback(self) -> None:
        from fix_cleanup_code_files import extract_code_files_from_cleanup_zone
        from desktop_agent.organizer import rollback_transaction

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            desktop = tmp_path / "Desktop"
            tx_dir = tmp_path / "transactions"
            cleanup = desktop / "【待确认清理区】"
            cleanup.mkdir(parents=True)

            # Recognizable coursework .do goes to 【学习与资料】; unknown binary stat files go to 【代码文件】
            (cleanup / "金柯 hw1.do").write_text("reg y x\n", encoding="utf-8")
            (cleanup / "sp500.dta").write_bytes(b"\x00dta\xff")
            (cleanup / "q1_acf.gph").write_bytes(b"\x00gph\xff")
            (cleanup / "消费.sav").write_bytes(b"\x00sav\xff")
            (cleanup / "工科.spv").write_bytes(b"\x00spv\xff")
            (cleanup / "Git-Setup.exe").write_bytes(b"MZ" + b"\x00" * 16)
            (cleanup / "SuFeWifi.zip").write_bytes(b"PK\x03\x04")

            dry = extract_code_files_from_cleanup_zone(desktop_dir=desktop, tx_dir=tx_dir, dry_run=True)
            self.assertEqual(dry["status"], "dry_run")
            self.assertEqual(dry["moved_count"], 5)
            self.assertTrue((cleanup / "金柯 hw1.do").exists())

            res = extract_code_files_from_cleanup_zone(desktop_dir=desktop, tx_dir=tx_dir, dry_run=False)
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["moved_count"], 5)

            study_dir = desktop / "【学习与资料】"
            code_dir = desktop / "【代码文件】"
            self.assertTrue((study_dir / "金柯 hw1.do").exists())
            for name in ("sp500.dta", "q1_acf.gph", "消费.sav", "工科.spv"):
                self.assertTrue((code_dir / name).exists(), name)
                self.assertFalse((cleanup / name).exists(), name)

            # Installers & archives stay inside 【待确认清理区】
            self.assertTrue((cleanup / "Git-Setup.exe").exists())
            self.assertTrue((cleanup / "SuFeWifi.zip").exists())
            self.assertTrue((desktop / "桌面整理说明.md").exists())

            # Also verify recheck_code_dir migrates recognizable .do placed earlier into 【代码文件】
            (code_dir / "李曼可+Lecture4.do").write_text("summarize y\n", encoding="utf-8")
            recheck = extract_code_files_from_cleanup_zone(desktop_dir=desktop, tx_dir=tx_dir, dry_run=False)
            self.assertEqual(recheck["status"], "completed")
            self.assertEqual(recheck["moved_count"], 1)
            self.assertTrue((study_dir / "李曼可+Lecture4.do").exists())
            self.assertTrue((code_dir / "sp500.dta").exists())

            # Rollback reverses migrations cleanly
            rb2 = rollback_transaction(str(recheck["tx_id"]), tx_dir=tx_dir)
            self.assertEqual(rb2.status, "rolled_back")
            self.assertTrue((code_dir / "李曼可+Lecture4.do").exists())
            rb1 = rollback_transaction(str(res["tx_id"]), tx_dir=tx_dir)
            self.assertEqual(rb1.status, "rolled_back")
            for name in ("金柯 hw1.do", "sp500.dta", "q1_acf.gph", "消费.sav", "工科.spv"):
                self.assertTrue((cleanup / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
