"""CLI entrypoint for DesktopLens Agent (Web UI + CLI scan/HTML export)."""

from __future__ import annotations

import argparse
from pathlib import Path

from desktop_agent.agent import run_desktop_agent
from desktop_agent.config import LLMConfig
from desktop_agent.exporter import export_standalone_html
from desktop_agent.server import DEMO_DESKTOP_DIR, run_server


def main() -> None:
    parser = argparse.ArgumentParser(
        description="DesktopLens Agent — 只读识别桌面软件、文件夹、PDF 与 Word 内容类型，生成可视化模拟桌面"
    )
    sub = parser.add_subparsers(dest="command", required=False)

    serve_p = sub.add_parser("serve", help="启动本地 Web 服务与可视化模拟桌面界面")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8765)
    serve_p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    serve_p.add_argument("--preload-demo", action="store_true", help="启动时预加载演示桌面分析")

    scan_p = sub.add_parser("scan", help="命令行执行一次只读扫描并导出模拟桌面 HTML 报告")
    scan_p.add_argument(
        "--mode",
        choices=["demo", "windows", "custom"],
        default="demo",
        help="扫描模式: demo (项目测试桌面), windows (本机用户+公共桌面), custom (指定目录)",
    )
    scan_p.add_argument("--path", default="", help="当 mode=custom 时指定目标目录")
    scan_p.add_argument("--extract-icons", action="store_true", help="提取 Windows 真实图标")
    scan_p.add_argument("--local", action="store_true", help="强制使用本地内容解析（跳过外部 API）")
    scan_p.add_argument("--html-out", default="desktop_report.html", help="导出的独立 HTML 文件路径")

    args = parser.parse_args()

    if args.command == "scan":
        llm_cfg = LLMConfig(provider="local") if args.local else None
        if args.mode == "windows":
            report = run_desktop_agent(
                scan_mode="windows_desktop",
                llm_config=llm_cfg,
                extract_icons=args.extract_icons,
            )
        elif args.mode == "custom":
            if not args.path:
                raise SystemExit("--mode custom 需要配合 --path 使用")
            report = run_desktop_agent(
                scan_mode="custom_dir",
                target_dir=Path(args.path),
                llm_config=llm_cfg,
                extract_icons=args.extract_icons,
            )
        else:
            report = run_desktop_agent(
                scan_mode="custom_dir",
                target_dir=DEMO_DESKTOP_DIR,
                llm_config=llm_cfg,
                extract_icons=args.extract_icons,
            )

        out_path = Path(args.html_out)
        out_path.write_text(export_standalone_html(report), encoding="utf-8")
        print(f"扫描完成（只读模式），共识别 {report.total_items} 个项目，引擎: {report.engine_mode}")
        for cat in report.categories:
            print(f"  - {cat.category}: {cat.count} 项")
        print(f"已导出独立可视化模拟桌面 HTML: {out_path.resolve()}")
        return

    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 8765)
    no_browser = getattr(args, "no_browser", False)
    preload_demo = getattr(args, "preload_demo", False)
    run_server(host=host, port=port, open_browser=not no_browser, preload_demo=preload_demo)


if __name__ == "__main__":
    main()
