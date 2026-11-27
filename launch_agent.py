"""Smart Desktop launcher for DesktopLens Agent (handles existing instance, port fallback, and fast browser open)."""

from __future__ import annotations

import json
import socket
import sys
import traceback
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from desktop_agent.server import APP_BUILD, run_server  # noqa: E402


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def _is_current_desktoplens(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/status", timeout=0.8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("read_only")) and data.get("app_build") == APP_BUILD
    except Exception:
        return False


def _choose_port(host: str, preferred: int = 8765) -> tuple[int, bool]:
    """Return (port, already_running_same_build)."""
    if _is_port_open(host, preferred):
        if _is_current_desktoplens(host, preferred):
            return preferred, True
        for candidate in range(preferred + 1, preferred + 20):
            if _is_port_open(host, candidate):
                if _is_current_desktoplens(host, candidate):
                    return candidate, True
            else:
                return candidate, False
        return 0, False
    return preferred, False


def main() -> None:
    host = "127.0.0.1"
    try:
        port, already_running = _choose_port(host, 8765)
        url = f"http://{host}:{port}"

        if already_running:
            print(f"DesktopLens Agent 已在运行，正在打开浏览器: {url}")
            webbrowser.open(url)
            return

        print("正在启动 DesktopLens Agent (v2 安全整理版)...")
        print("提示: 浏览器打开后点击「开始识别」即可扫描；支持 Dry-Run 预览、守恒校验与一键还原。")
        run_server(host=host, port=port, open_browser=True, preload_demo=False)
    except Exception:
        print("\n[错误] DesktopLens Agent 运行异常：")
        traceback.print_exc()
        try:
            input("\n按回车键退出...")
        except EOFError:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()
