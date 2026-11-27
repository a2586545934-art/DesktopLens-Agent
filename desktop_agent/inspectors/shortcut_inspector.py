"""Deep inspectors for Windows shortcuts (.lnk, .url, .appref-ms) and PE executables (.exe)."""

from __future__ import annotations

import configparser
import os
import struct
from pathlib import Path

from desktop_agent.models import InspectionResult


# Known software signature hints to enrich metadata before Agent reasoning
SOFTWARE_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("code.exe", "visual studio code", "vscode", "cursor", "pycharm", "idea64", "webstorm", "goland", "clion", "devenv", "sublime_text", "windsurf", "trae", "antigravity"), "开发工具 / 代码编辑器 / IDE"),
    (("git", "github", "sourcetree", "fork.exe", "postman", "apifox", "docker", "wsl", "powershell", "wt.exe", "windows terminal", "mobaxterm", "xshell", "finalshell", "navicat", "dbeaver", "datagrip"), "开发运维 / 终端与数据库工具"),
    (("chrome", "msedge", "firefox", "brave", "opera", "360chrome", "qqbrowser", "quark", "arc.exe"), "网页浏览器"),
    (("wechat", "weixin", "qq.exe", "tim.exe", "dingtalk", "feishu", "lark", "slack", "teams", "zoom", "tencent meeting", "wemeet", "discord", "telegram"), "即时通讯与协同办公软件"),
    (("winword", "excel", "powerpnt", "wps", "et.exe", "wpp.exe", "notion", "obsidian", "typora", "xmind", "feishu", "onenote", "evernote", "youdaonote", "siyuan"), "办公与笔记软件"),
    (("photoshop", "illustrator", "figma", "sketch", "premiere", "afterfx", "davinci", "jianying", "capcut", "blender", "cinema 4d", "autocad", "cad"), "视觉设计与音视频创作软件"),
    (("steam", "epicgames", "wegame", "battlenet", "riot", "genshin", "yuanshen", "valorant", "league", "minecraft", "ea desktop", "ubisoft"), "游戏平台与游戏客户端"),
    (("spotify", "cloudmusic", "qqmusic", "potplayer", "vlc", "foobar", "bilibili", "iqiyi", "youku"), "影音娱乐软件"),
    (("clash", "v2ray", "shadowsocks", "wireguard", "openvpn", "tailscale", "zerotier", "fiddler", "charles", "wireshark"), "网络工具与代理调试软件"),
    (("7z", "winrar", "bandizip", "everything", "utools", "listary", "snipaste", "pixpin", "obs", "bandicam", "ccleaner", "geek", "dism++", "rufus"), "系统效率与实用工具"),
    (("setup", "installer", "install", "uninstall", "uninst", "update"), "软件安装程序 / 更新器"),
    (("chatgpt", "claude", "gemini", "ollama", "lm studio", "cherry studio", "chatbox", "jan.exe"), "AI 助手与本地模型工具"),
]


def _read_cstr(data: bytes, offset: int, encoding: str = "mbcs") -> str:
    if offset < 0 or offset >= len(data):
        return ""
    end = data.find(b"\x00", offset)
    if end == -1:
        end = len(data)
    raw = data[offset:end]
    for enc in (encoding, "utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc, errors="ignore").strip()
        except LookupError:
            continue
    return ""


def _read_wstr(data: bytes, offset: int) -> str:
    if offset < 0 or offset + 1 >= len(data):
        return ""
    pos = offset
    while pos + 1 < len(data):
        if data[pos : pos + 2] == b"\x00\x00":
            break
        pos += 2
    return data[offset:pos].decode("utf-16-le", errors="ignore").strip()


def parse_lnk_bytes(data: bytes) -> dict[str, str]:
    """Parse Microsoft MS-SHLLINK (.lnk) binary structure in pure Python."""
    result: dict[str, str] = {}
    if len(data) < 76:
        return result

    header_size = struct.unpack_from("<I", data, 0)[0]
    if header_size != 0x4C:
        return result

    flags = struct.unpack_from("<I", data, 20)[0]
    has_id_list = bool(flags & 0x01)
    has_link_info = bool(flags & 0x02)
    has_name = bool(flags & 0x04)
    has_rel_path = bool(flags & 0x08)
    has_working_dir = bool(flags & 0x10)
    has_arguments = bool(flags & 0x20)
    has_icon_loc = bool(flags & 0x40)
    is_unicode = bool(flags & 0x80)

    pos = 76

    # 1. LinkTargetIDList
    if has_id_list and pos + 2 <= len(data):
        id_list_size = struct.unpack_from("<H", data, pos)[0]
        pos += 2 + id_list_size

    # 2. LinkInfo
    if has_link_info and pos + 4 <= len(data):
        link_info_size = struct.unpack_from("<I", data, pos)[0]
        if link_info_size >= 28 and pos + link_info_size <= len(data):
            info_hdr_size = struct.unpack_from("<I", data, pos + 4)[0]
            info_flags = struct.unpack_from("<I", data, pos + 8)[0]
            local_base_off = struct.unpack_from("<I", data, pos + 16)[0]
            common_suffix_off = struct.unpack_from("<I", data, pos + 24)[0]

            base_path = ""
            common_suffix = ""
            if info_flags & 0x01:
                if info_hdr_size >= 36 and pos + 36 <= len(data):
                    u_base_off = struct.unpack_from("<I", data, pos + 28)[0]
                    u_suffix_off = struct.unpack_from("<I", data, pos + 32)[0]
                    if u_base_off:
                        base_path = _read_wstr(data, pos + u_base_off)
                    if u_suffix_off:
                        common_suffix = _read_wstr(data, pos + u_suffix_off)
                if not base_path and local_base_off:
                    base_path = _read_cstr(data, pos + local_base_off)
                if not common_suffix and common_suffix_off:
                    common_suffix = _read_cstr(data, pos + common_suffix_off)

            full_target = base_path
            if common_suffix:
                if full_target and not full_target.endswith(("\\", "/")) and not common_suffix.startswith(("\\", "/")):
                    full_target = f"{full_target}\\{common_suffix}"
                else:
                    full_target = f"{full_target}{common_suffix}"
            if full_target:
                result["target_path"] = full_target

        pos += max(4, link_info_size)

    # 3. StringData
    def read_string_data(offset: int) -> tuple[str, int]:
        if offset + 2 > len(data):
            return "", offset
        char_count = struct.unpack_from("<H", data, offset)[0]
        offset += 2
        byte_len = char_count * (2 if is_unicode else 1)
        if offset + byte_len > len(data):
            return "", len(data)
        raw = data[offset : offset + byte_len]
        offset += byte_len
        if is_unicode:
            return raw.decode("utf-16-le", errors="ignore").strip("\x00 "), offset
        return raw.decode("mbcs", errors="ignore").strip("\x00 "), offset

    for flag, key in (
        (has_name, "description"),
        (has_rel_path, "relative_path"),
        (has_working_dir, "working_dir"),
        (has_arguments, "arguments"),
        (has_icon_loc, "icon_location"),
    ):
        if flag and pos < len(data):
            text, pos = read_string_data(pos)
            if text:
                result[key] = text

    # 4. ExtraData blocks (e.g., EnvironmentVariableDataBlock 0xA0000001)
    while pos + 4 <= len(data):
        block_size = struct.unpack_from("<I", data, pos)[0]
        if block_size < 4 or pos + block_size > len(data):
            break
        if block_size >= 8:
            block_sig = struct.unpack_from("<I", data, pos + 4)[0]
            if block_sig == 0xA0000001 and block_size >= 788:
                # EnvironmentVariableDataBlock: 260-byte ANSI + 520-byte Unicode
                env_u = _read_wstr(data, pos + 268)
                env_a = _read_cstr(data, pos + 8)
                env_target = env_u or env_a
                if env_target and "target_path" not in result:
                    result["target_path"] = env_target
                elif env_target:
                    result["env_target"] = env_target
        pos += block_size

    return result


def parse_pe_version_info(path: Path) -> dict[str, str]:
    """Best-effort pure-Python extraction of VS_VERSION_INFO UTF-16 strings from PE executables."""
    info: dict[str, str] = {}
    try:
        file_size = path.stat().st_size
        # Read tail / bounded chunks (max 4 MB) to look for VS_VERSION_INFO UTF-16LE keys safely
        read_limit = min(file_size, 4 * 1024 * 1024)
        with path.open("rb") as f:
            if file_size > read_limit:
                # Version resource is typically near the end (.rsrc section)
                f.seek(file_size - read_limit)
            blob = f.read(read_limit)
    except OSError:
        return info

    marker = "StringFileInfo".encode("utf-16-le")
    idx = blob.find(marker)
    if idx == -1:
        return info

    window = blob[idx : idx + 8192]
    keys = ("CompanyName", "FileDescription", "ProductName", "OriginalFilename", "FileVersion")
    for key in keys:
        key_bytes = key.encode("utf-16-le") + b"\x00\x00"
        k_pos = window.find(key_bytes)
        if k_pos == -1:
            continue
        val_pos = k_pos + len(key_bytes)
        # Skip DWORD alignment padding (up to 4 null bytes)
        while val_pos < min(len(window), k_pos + len(key_bytes) + 6) and window[val_pos : val_pos + 2] == b"\x00\x00":
            val_pos += 2
        val = _read_wstr(window, val_pos)
        if val and len(val) < 200 and all(ch.isprintable() or ch in "\t " for ch in val):
            info[key] = val.strip()

    return info


def _guess_software_domain(text: str) -> str | None:
    lowered = text.lower()
    for tokens, label in SOFTWARE_HINTS:
        if any(tok in lowered for tok in tokens):
            return label
    return None


def inspect_shortcut_or_exe(path: Path) -> InspectionResult:
    """Inspect .lnk, .url, .appref-ms, or .exe/.msi files in strict read-only mode."""
    ext = path.suffix.lower()
    clues: list[str] = []

    try:
        if ext == ".lnk":
            data = path.read_bytes()
            parsed = parse_lnk_bytes(data)
            target_path = parsed.get("target_path") or parsed.get("relative_path") or parsed.get("env_target")
            target_args = parsed.get("arguments")
            desc = parsed.get("description")
            icon_loc = parsed.get("icon_location")
            working_dir = parsed.get("working_dir")

            pe_info: dict[str, str] = {}
            if target_path:
                expanded = os.path.expandvars(target_path)
                target_file = Path(expanded)
                clues.append(f"快捷方式目标: {target_path}")
                if target_file.exists() and target_file.is_file() and target_file.suffix.lower() in {".exe", ".dll"}:
                    pe_info = parse_pe_version_info(target_file)
            if working_dir:
                clues.append(f"工作目录: {working_dir}")
            if target_args:
                clues.append(f"启动参数: {target_args[:120]}")
            if desc:
                clues.append(f"快捷方式描述: {desc}")
            if icon_loc:
                clues.append(f"图标来源: {icon_loc}")

            combined_text = " ".join(
                filter(
                    None,
                    [
                        path.stem,
                        target_path or "",
                        target_args or "",
                        desc or "",
                        pe_info.get("ProductName", ""),
                        pe_info.get("FileDescription", ""),
                        pe_info.get("CompanyName", ""),
                    ],
                )
            )
            domain_hint = _guess_software_domain(combined_text)
            if domain_hint:
                clues.append(f"软件特征匹配: {domain_hint}")
            if pe_info.get("CompanyName"):
                clues.append(f"发行商: {pe_info['CompanyName']}")
            if pe_info.get("ProductName"):
                clues.append(f"产品名: {pe_info['ProductName']}")

            return InspectionResult(
                inspector_name="shortcut_lnk_inspector",
                success=True,
                title=pe_info.get("ProductName") or desc or path.stem,
                target_path=target_path,
                target_args=target_args,
                app_company=pe_info.get("CompanyName"),
                app_product=pe_info.get("ProductName"),
                app_description=pe_info.get("FileDescription") or desc,
                text_excerpt=" | ".join(clues),
                clues=clues,
            )

        if ext == ".url":
            raw_text = path.read_text(encoding="utf-8", errors="ignore")
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(raw_text)
            url = ""
            icon_file = ""
            if parser.has_section("InternetShortcut"):
                url = parser.get("InternetShortcut", "URL", fallback="").strip()
                icon_file = parser.get("InternetShortcut", "IconFile", fallback="").strip()
            if url:
                clues.append(f"目标 URL: {url}")
            if icon_file:
                clues.append(f"图标路径: {icon_file}")
            if url.startswith("steam://"):
                clues.append("软件特征匹配: Steam 游戏快捷方式")
            elif url.startswith(("http://", "https://")):
                clues.append("网页/Web 应用快捷方式")
            domain_hint = _guess_software_domain(f"{path.stem} {url}")
            if domain_hint:
                clues.append(f"软件特征匹配: {domain_hint}")

            return InspectionResult(
                inspector_name="shortcut_url_inspector",
                success=True,
                title=path.stem,
                target_url=url or None,
                target_path=icon_file or None,
                text_excerpt=" | ".join(clues) or raw_text[:300],
                clues=clues,
            )

        if ext == ".appref-ms":
            raw_bytes = path.read_bytes()
            text = raw_bytes.decode("utf-16-le", errors="ignore").strip("\x00 \r\n")
            if not text or "\x00" in text:
                text = raw_bytes.decode("utf-8", errors="ignore").strip()
            clues.append(f"ClickOnce 应用引用: {text[:200]}")
            return InspectionResult(
                inspector_name="appref_inspector",
                success=True,
                title=path.stem,
                target_url=text[:240] if "http" in text else None,
                text_excerpt=text[:400],
                clues=clues,
            )

        if ext in {".exe", ".msi"}:
            pe_info = parse_pe_version_info(path) if ext == ".exe" else {}
            if pe_info.get("ProductName"):
                clues.append(f"产品名: {pe_info['ProductName']}")
            if pe_info.get("FileDescription"):
                clues.append(f"文件说明: {pe_info['FileDescription']}")
            if pe_info.get("CompanyName"):
                clues.append(f"发行商: {pe_info['CompanyName']}")
            domain_hint = _guess_software_domain(
                " ".join([path.name, pe_info.get("ProductName", ""), pe_info.get("FileDescription", "")])
            )
            if domain_hint:
                clues.append(f"特征匹配: {domain_hint}")
            if not clues:
                clues.append(f"可执行文件/安装包 ({ext})")

            return InspectionResult(
                inspector_name="executable_pe_inspector",
                success=True,
                title=pe_info.get("ProductName") or path.stem,
                app_company=pe_info.get("CompanyName"),
                app_product=pe_info.get("ProductName"),
                app_description=pe_info.get("FileDescription"),
                text_excerpt=" | ".join(clues),
                clues=clues,
            )

    except Exception as exc:  # pragma: no cover - defensive boundary
        return InspectionResult(
            inspector_name="shortcut_inspector",
            success=False,
            error=str(exc),
            clues=[f"解析失败: {exc}"],
        )

    return InspectionResult(
        inspector_name="shortcut_inspector",
        success=True,
        title=path.stem,
        clues=clues,
    )
