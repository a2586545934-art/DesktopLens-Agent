"""Strict read-only local HTTP web server for DesktopLens Agent."""

from __future__ import annotations

import json
import threading
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from desktop_agent.agent import analyze_folder_contents, run_desktop_agent
from desktop_agent.config import PROJECT_ROOT, load_llm_config, save_llm_config
from desktop_agent.exporter import export_standalone_html
from desktop_agent.models import DesktopAnalysisReport, OrganizationPlan
from desktop_agent.organizer import (
    DEFAULT_TX_DIR,
    build_organization_plan,
    default_archive_root,
    execute_organization_plan,
    list_transactions,
    rollback_transaction,
)

WEB_DIR = Path(__file__).resolve().parent / "web"
DEMO_DESKTOP_DIR = PROJECT_ROOT / "demo_desktop"
DEFAULT_CACHE_DIR = PROJECT_ROOT / ".cache"
APP_BUILD = "20261127-v2.6"


class ServerState:
    """Thread-safe state container holding scan jobs, persisted latest report/plan, and WAL dir."""

    def __init__(
        self,
        default_demo_dir: Path | None = None,
        tx_dir: Path | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.lock = threading.Lock()
        self.demo_dir = default_demo_dir or DEMO_DESKTOP_DIR
        self.tx_dir = tx_dir or DEFAULT_TX_DIR
        self.cache_dir = cache_dir if cache_dir is not None else DEFAULT_CACHE_DIR
        self.latest_report: DesktopAnalysisReport | None = None
        self.latest_plan: OrganizationPlan | None = None
        self.folder_cache: dict[str, dict[str, Any]] = {}
        self.jobs: dict[str, dict[str, Any]] = {}
        self._load_persisted_state()

    def _load_persisted_state(self) -> None:
        if not self.cache_dir or not self.cache_dir.exists():
            return
        rep_file = self.cache_dir / "latest_report.json"
        if rep_file.exists():
            try:
                self.latest_report = DesktopAnalysisReport.model_validate_json(rep_file.read_text(encoding="utf-8"))
                if self.latest_report.folder_reports:
                    self.folder_cache.update(self.latest_report.folder_reports)
            except Exception:
                self.latest_report = None
        plan_file = self.cache_dir / "latest_plan.json"
        if plan_file.exists():
            try:
                self.latest_plan = OrganizationPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
            except Exception:
                self.latest_plan = None

    def _save_persisted_report(self) -> None:
        if not self.cache_dir or not self.latest_report:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / "latest_report.json").write_text(
                self.latest_report.model_dump_json(), encoding="utf-8"
            )
        except Exception:
            pass

    def _save_persisted_plan(self) -> None:
        if not self.cache_dir:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            plan_file = self.cache_dir / "latest_plan.json"
            if self.latest_plan:
                plan_file.write_text(self.latest_plan.model_dump_json(), encoding="utf-8")
            elif plan_file.exists():
                plan_file.write_text("", encoding="utf-8")
        except Exception:
            pass

    def start_scan_job(self, mode: str, custom_path: str = "", extract_icons: bool = False) -> str:
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        with self.lock:
            self.jobs[job_id] = {
                "job_id": job_id,
                "status": "running",
                "progress": 2,
                "message": "任务已创建，准备扫描...",
                "report": None,
                "error": None,
            }

        def on_progress(msg: str, pct: int) -> None:
            with self.lock:
                if job_id in self.jobs:
                    self.jobs[job_id]["message"] = msg
                    self.jobs[job_id]["progress"] = pct

        def worker() -> None:
            try:
                if mode == "windows_desktop":
                    scan_mode = "windows_desktop"
                    target_dir = None
                elif mode == "custom_dir":
                    scan_mode = "custom_dir"
                    target_dir = Path(custom_path)
                else:
                    scan_mode = "custom_dir"
                    target_dir = self.demo_dir

                report = run_desktop_agent(
                    scan_mode=scan_mode,  # type: ignore[arg-type]
                    target_dir=target_dir,
                    llm_config=load_llm_config(),
                    extract_icons=extract_icons,
                    on_progress=on_progress,
                )
                with self.lock:
                    self.latest_report = report
                    self.latest_plan = None
                    self.folder_cache.clear()
                    if report.folder_reports:
                        self.folder_cache.update(report.folder_reports)
                    self._save_persisted_report()
                    self._save_persisted_plan()
                    self.jobs[job_id]["status"] = "completed"
                    self.jobs[job_id]["progress"] = 100
                    self.jobs[job_id]["message"] = "桌面内容识别与模拟规划完成"
                    self.jobs[job_id]["report"] = report.model_dump()
            except Exception as exc:
                with self.lock:
                    self.jobs[job_id]["status"] = "failed"
                    self.jobs[job_id]["error"] = str(exc)
                    self.jobs[job_id]["message"] = f"失败: {exc}"

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        return job_id


def make_handler(state: ServerState):
    """Create HTTP request handler bound to ServerState."""

    class DesktopAgentHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # Keep console clean

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, code: int, content_type: str, data: bytes, extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                data = (WEB_DIR / "index.html").read_bytes()
                self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", data, {"Cache-Control": "no-store"})
                return

            if path == "/styles.css":
                data = (WEB_DIR / "styles.css").read_bytes()
                self._send_bytes(HTTPStatus.OK, "text/css; charset=utf-8", data, {"Cache-Control": "no-store"})
                return

            if path == "/app.js":
                data = (WEB_DIR / "app.js").read_bytes()
                self._send_bytes(HTTPStatus.OK, "application/javascript; charset=utf-8", data, {"Cache-Control": "no-store"})
                return

            if path == "/api/status":
                cfg = load_llm_config()
                with state.lock:
                    rep = state.latest_report
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "version": "2.0.0",
                        "app_build": APP_BUILD,
                        "read_only": True,
                        "zero_delete": True,
                        "demo_dir": str(state.demo_dir),
                        "demo_exists": state.demo_dir.exists(),
                        "default_archive_root": default_archive_root(rep) if rep else "",
                        "llm": cfg.public_summary(),
                    },
                )
                return

            if path == "/api/result/latest":
                with state.lock:
                    rep = state.latest_report.model_dump() if state.latest_report else None
                self._send_json(HTTPStatus.OK, {"report": rep})
                return

            if path == "/api/plan/latest":
                with state.lock:
                    plan = state.latest_plan.model_dump() if state.latest_plan else None
                self._send_json(HTTPStatus.OK, {"plan": plan})
                return

            if path == "/api/transactions":
                txs = [t.model_dump() for t in list_transactions(state.tx_dir)]
                self._send_json(HTTPStatus.OK, {"transactions": txs})
                return

            if path.startswith("/api/jobs/"):
                job_id = path.removeprefix("/api/jobs/").strip()
                with state.lock:
                    job = state.jobs.get(job_id)
                if not job:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "任务不存在"})
                    return
                self._send_json(HTTPStatus.OK, job)
                return

            if path == "/api/export-html":
                with state.lock:
                    report = state.latest_report
                    cached_folders = dict(state.folder_cache)
                if not report:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "暂无可导出的扫描报告"})
                    return
                html_str = export_standalone_html(report, folder_reports=cached_folders)
                self._send_bytes(
                    HTTPStatus.OK,
                    "text/html; charset=utf-8",
                    html_str.encode("utf-8"),
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="desktop_simulation_{report.report_id}.html"'
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知路径: {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/scan":
                try:
                    body = self._read_json_body()
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的 JSON 请求体"})
                    return
                mode = str(body.get("mode", "demo"))
                custom_path = str(body.get("custom_path", ""))
                extract_icons = bool(body.get("extract_icons", False))
                if mode not in {"demo", "windows_desktop", "custom_dir"}:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"不支持的扫描模式: {mode}"})
                    return
                if mode == "custom_dir" and (not custom_path or not Path(custom_path).is_dir()):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"目录不存在或不可用: {custom_path}"})
                    return
                job_id = state.start_scan_job(mode=mode, custom_path=custom_path, extract_icons=extract_icons)
                self._send_json(HTTPStatus.ACCEPTED, {"job_id": job_id, "read_only": True})
                return

            if path == "/api/folder/open":
                try:
                    body = self._read_json_body()
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的 JSON 请求体"})
                    return
                raw_folder = str(body.get("path", "")).strip()
                if not raw_folder:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "缺少文件夹路径"})
                    return
                target = Path(raw_folder).resolve()
                if not target.exists() or not target.is_dir():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"文件夹不存在: {raw_folder}"})
                    return

                cache_key = str(target).lower()
                with state.lock:
                    cached = state.folder_cache.get(cache_key)
                    use_icons = bool(
                        body.get(
                            "extract_icons",
                            bool(state.latest_report and state.latest_report.scan_mode == "windows_desktop"),
                        )
                    )
                if cached is not None:
                    self._send_json(HTTPStatus.OK, {"report": cached, "cached": True})
                    return

                folder_report = analyze_folder_contents(
                    folder_path=target,
                    llm_config=load_llm_config(),
                    extract_icons=use_icons,
                )
                dumped = folder_report.model_dump()
                with state.lock:
                    state.folder_cache[cache_key] = dumped
                self._send_json(HTTPStatus.OK, {"report": dumped, "cached": False})
                return

            if path == "/api/plan/build":
                try:
                    body = self._read_json_body()
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的 JSON 请求体"})
                    return
                with state.lock:
                    rep = state.latest_report
                if not rep:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "请先扫描识别桌面后再生成整理方案"})
                    return
                try:
                    plan = build_organization_plan(
                        rep,
                        archive_root=body.get("archive_root"),
                        action_overrides=body.get("action_overrides") or {},
                        category_overrides=body.get("category_overrides") or {},
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                with state.lock:
                    state.latest_plan = plan
                    state._save_persisted_plan()
                self._send_json(HTTPStatus.OK, {"plan": plan.model_dump()})
                return

            if path == "/api/plan/execute":
                try:
                    body = self._read_json_body()
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的 JSON 请求体"})
                    return
                if not body.get("confirmed"):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "必须经过用户显式二次确认 (confirmed=true) 才可执行"})
                    return
                with state.lock:
                    plan = state.latest_plan
                if not plan or str(body.get("plan_id", "")) != plan.plan_id:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "整理方案不存在或已过期，请重新生成预览方案"})
                    return
                raw_selected = body.get("selected_op_ids")
                selected_ids = set(str(x) for x in raw_selected) if isinstance(raw_selected, list) else None
                try:
                    tx = execute_organization_plan(plan, selected_op_ids=selected_ids, tx_dir=state.tx_dir)
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                with state.lock:
                    state.folder_cache.clear()
                self._send_json(HTTPStatus.OK, {"transaction": tx.model_dump()})
                return

            if path == "/api/transactions/rollback":
                try:
                    body = self._read_json_body()
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的 JSON 请求体"})
                    return
                tx_id = str(body.get("tx_id", "")).strip()
                if not tx_id:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "缺少 tx_id"})
                    return
                try:
                    tx = rollback_transaction(tx_id, tx_dir=state.tx_dir)
                except FileNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    return
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                with state.lock:
                    state.folder_cache.clear()
                self._send_json(HTTPStatus.OK, {"transaction": tx.model_dump()})
                return

            if path == "/api/config":
                try:
                    body = self._read_json_body()
                except json.JSONDecodeError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "无效的 JSON 请求体"})
                    return
                cfg = save_llm_config({k: str(v) for k, v in body.items()})
                self._send_json(HTTPStatus.OK, {"ok": True, "llm": cfg.public_summary()})
                return

            # Zero deletion endpoints ever exposed
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "安全策略：系统不提供删除文件接口"})

    return DesktopAgentHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    demo_dir: Path | None = None,
    tx_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> tuple[ThreadingHTTPServer, ServerState]:
    """Instantiate ThreadingHTTPServer and its ServerState."""
    state = ServerState(default_demo_dir=demo_dir, tx_dir=tx_dir, cache_dir=cache_dir)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    return server, state


def run_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True, preload_demo: bool = False) -> None:
    """Start the local web server and optionally open the browser."""
    server, state = create_server(host=host, port=port)
    if preload_demo and state.demo_dir.exists():
        state.latest_report = run_desktop_agent(scan_mode="custom_dir", target_dir=state.demo_dir)

    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"DesktopLens Agent (v2 安全自动整理版) 已启动: {url}")
    print("安全承诺: 零永久删除 · Dry-Run 预览 · 守恒校验 · WAL 事务支持一键还原。")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭 DesktopLens Agent...")
    finally:
        server.server_close()
