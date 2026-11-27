"""Strict read-only Windows Desktop & directory scanner with optional real icon & layout extraction."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Literal

from desktop_agent.inspectors import detect_item_kind
from desktop_agent.models import DesktopItem, DesktopPosition

HIDDEN_SYSTEM_FILES = {"desktop.ini", "thumbs.db", ".ds_store"}


def _format_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _make_item_id(path: Path, source: str) -> str:
    digest = hashlib.sha1(f"{source}:{str(path).lower()}".encode("utf-8")).hexdigest()[:12]
    return f"item_{digest}"


def resolve_windows_desktop_paths() -> list[tuple[Literal["user_desktop", "public_desktop"], Path]]:
    """Resolve current user's Desktop and Public Desktop directories on Windows (read-only)."""
    results: list[tuple[Literal["user_desktop", "public_desktop"], Path]] = []
    seen: set[str] = set()

    user_desktop: Path | None = None
    public_desktop: Path | None = None

    if sys.platform == "win32":
        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "Desktop")
                expanded = Path(os.path.expandvars(str(val)))
                if expanded.exists():
                    user_desktop = expanded
        except OSError:
            pass

        try:
            import winreg  # type: ignore

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "Common Desktop")
                expanded = Path(os.path.expandvars(str(val)))
                if expanded.exists():
                    public_desktop = expanded
        except OSError:
            pass

    if user_desktop is None:
        candidate = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"
        if candidate.exists():
            user_desktop = candidate

    if public_desktop is None:
        pub_env = os.environ.get("PUBLIC", "")
        if pub_env:
            candidate = Path(pub_env) / "Desktop"
            if candidate.exists():
                public_desktop = candidate

    if user_desktop is not None:
        norm = str(user_desktop.resolve()).lower()
        seen.add(norm)
        results.append(("user_desktop", user_desktop))

    if public_desktop is not None:
        norm = str(public_desktop.resolve()).lower()
        if norm not in seen:
            results.append(("public_desktop", public_desktop))

    return results


def read_windows_desktop_positions() -> dict[str, tuple[int, int]]:
    """Best-effort read of Windows Explorer desktop icon coordinates from Registry Bags."""
    positions: dict[str, tuple[int, int]] = {}
    if sys.platform != "win32":
        return positions

    try:
        import winreg  # type: ignore

        reg_path = r"Software\Microsoft\Windows\Shell\Bags\1\Desktop"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, idx)
                    idx += 1
                except OSError:
                    break
                if not name.startswith("ItemPos") or not isinstance(val, (bytes, bytearray)) or len(val) < 24:
                    continue
                # Parse ItemPos binary entries (best-effort heuristic over UTF-16LE filenames + x,y coordinates)
                pos = 16
                while pos + 16 < len(val):
                    # Windows stores 4-byte x, 4-byte y, then pidl size + pidl bytes
                    x, y = struct.unpack_from("<ii", val, pos)
                    pidl_len = struct.unpack_from("<H", val, pos + 8)[0] if pos + 10 <= len(val) else 0
                    if pidl_len <= 2 or pos + 10 + pidl_len > len(val):
                        break
                    chunk = val[pos + 10 : pos + 10 + pidl_len]
                    # Extract UTF-16LE readable filename inside PIDL chunk
                    decoded = chunk.decode("utf-16-le", errors="ignore")
                    for part in decoded.split("\x00"):
                        clean = part.strip()
                        if 2 <= len(clean) <= 120 and ("." in clean or len(clean) >= 3) and all(c.isprintable() for c in clean):
                            if -200 <= x <= 10000 and -200 <= y <= 10000:
                                positions[clean.lower()] = (x, y)
                    pos += 10 + pidl_len + 2
                if positions:
                    break
    except OSError:
        pass
    return positions


def extract_windows_icon_data_uri(path: Path) -> str | None:
    """Extract the Windows Shell icon for a file/shortcut/folder as a base64 PNG data URI (read-only)."""
    if sys.platform != "win32":
        return None
    try:
        from PIL import Image  # type: ignore

        class SHFILEINFOW(ctypes.Structure):
            _fields_ = [
                ("hIcon", ctypes.c_void_p),
                ("iIcon", ctypes.c_int),
                ("dwAttributes", ctypes.c_uint),
                ("szDisplayName", ctypes.c_wchar * 260),
                ("szTypeName", ctypes.c_wchar * 80),
            ]

        class BITMAP(ctypes.Structure):
            _fields_ = [
                ("bmType", ctypes.c_long),
                ("bmWidth", ctypes.c_long),
                ("bmHeight", ctypes.c_long),
                ("bmWidthBytes", ctypes.c_long),
                ("bmPlanes", ctypes.c_ushort),
                ("bmBitsPixel", ctypes.c_ushort),
                ("bmBits", ctypes.c_void_p),
            ]

        class ICONINFO(ctypes.Structure):
            _fields_ = [
                ("fIcon", ctypes.c_int),
                ("xHotspot", ctypes.c_uint),
                ("yHotspot", ctypes.c_uint),
                ("hbmMask", ctypes.c_void_p),
                ("hbmColor", ctypes.c_void_p),
            ]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32),
                ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        shell32 = ctypes.windll.shell32
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32

        shfi = SHFILEINFOW()
        flags = 0x000000100 | 0x000000000  # SHGFI_ICON | SHGFI_LARGEICON
        res = shell32.SHGetFileInfoW(str(path), 0, ctypes.byref(shfi), ctypes.sizeof(shfi), flags)
        if not res or not shfi.hIcon:
            return None

        hicon = shfi.hIcon
        icon_info = ICONINFO()
        if not user32.GetIconInfo(hicon, ctypes.byref(icon_info)):
            user32.DestroyIcon(hicon)
            return None

        try:
            hbm = icon_info.hbmColor or icon_info.hbmMask
            if not hbm:
                return None

            bmp = BITMAP()
            gdi32.GetObjectW(hbm, ctypes.sizeof(bmp), ctypes.byref(bmp))
            width = bmp.bmWidth
            height = bmp.bmHeight
            if width <= 0 or height <= 0 or width > 256 or height > 256:
                return None

            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.biWidth = width
            bmi.biHeight = -height  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0  # BI_RGB

            buf = ctypes.create_string_buffer(width * height * 4)
            hdc = user32.GetDC(0)
            try:
                lines = gdi32.GetDIBits(hdc, hbm, 0, height, buf, ctypes.byref(bmi), 0)
            finally:
                user32.ReleaseDC(0, hdc)

            if not lines:
                return None

            img = Image.frombuffer("RGBA", (width, height), buf.raw, "raw", "BGRA", 0, 1)
            buf_io = io.BytesIO()
            img.save(buf_io, format="PNG")
            b64 = base64.b64encode(buf_io.getvalue()).decode("ascii")
            return f"data:image/png;base64,{b64}"
        finally:
            if icon_info.hbmColor:
                gdi32.DeleteObject(icon_info.hbmColor)
            if icon_info.hbmMask:
                gdi32.DeleteObject(icon_info.hbmMask)
            user32.DestroyIcon(hicon)
    except Exception:
        return None


def _cluster_coords(values: list[int], tolerance: int = 28) -> list[int]:
    """Cluster nearby pixel coordinates into ordered slot centers (DPI-independent)."""
    if not values:
        return []
    sorted_vals = sorted(values)
    clusters: list[list[int]] = [[sorted_vals[0]]]
    for v in sorted_vals[1:]:
        if v - clusters[-1][-1] <= tolerance:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [round(sum(c) / len(c)) for c in clusters]


def _nearest_cluster_idx(val: int, centers: list[int]) -> int:
    if not centers:
        return 0
    return min(range(len(centers)), key=lambda i: abs(centers[i] - val))


def read_live_windows_desktop_layout() -> tuple[dict[str, tuple[int, int, int, int]], list[tuple[str, int, int, int, int]], int]:
    """
    Read live Windows Desktop icon positions and WorkArea via read-only UIAutomation.

    Returns:
      - name_to_slot: {lowercase_name: (col, row, x, y)}
      - all_ui_items: [(display_name, col, row, x, y), ...]
      - rows_per_col: detected rows per desktop column (default 9)
    """
    if sys.platform != "win32":
        return {}, [], 9

    ps_script = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms
$root = [System.Windows.Automation.AutomationElement]::RootElement
$work = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
$list = $null
foreach ($top in $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)) {
    $cls = $top.Current.ClassName
    if ($cls -eq 'Progman' -or $cls -eq 'WorkerW') {
        $def = $top.FindFirst([System.Windows.Automation.TreeScope]::Children, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ClassNameProperty, 'SHELLDLL_DefView')))
        if ($def) {
            $list = $def.FindFirst([System.Windows.Automation.TreeScope]::Children, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::List)))
            if ($list) { break }
        }
    }
}
$items = @()
if ($list) {
    foreach ($it in $list.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)) {
        $r = $it.Current.BoundingRectangle
        if ($r.Width -gt 0 -and $r.Height -gt 0) {
            $items += [PSCustomObject]@{
                name = $it.Current.Name
                x = [int]$r.Left
                y = [int]$r.Top
                w = [int]$r.Width
                h = [int]$r.Height
            }
        }
    }
}
[PSCustomObject]@{
    work_h = [int]$work.Height
    work_w = [int]$work.Width
    items = $items
} | ConvertTo-Json -Compress -Depth 4
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}, [], 9
        payload = json.loads(proc.stdout.strip())
    except Exception:
        return {}, [], 9

    raw_items = payload.get("items") or []
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    if not raw_items:
        return {}, [], 9

    xs = [int(it["x"]) for it in raw_items]
    ys = [int(it["y"]) for it in raw_items]
    col_centers = _cluster_coords(xs, tolerance=30)
    row_centers = _cluster_coords(ys, tolerance=30)

    # Estimate rows_per_col from screen working height and median row spacing
    work_h = int(payload.get("work_h") or 1040)
    if len(row_centers) >= 2:
        diffs = [row_centers[i + 1] - row_centers[i] for i in range(len(row_centers) - 1) if row_centers[i + 1] - row_centers[i] >= 50]
        row_step = min(diffs) if diffs else int(raw_items[0].get("h") or 98)
    else:
        row_step = max(84, int(raw_items[0].get("h") or 98))

    rows_by_screen = max(7, min(14, (work_h - 16) // max(70, row_step)))
    rows_per_col = max(rows_by_screen, len(row_centers))

    name_to_slot: dict[str, tuple[int, int, int, int]] = {}
    all_ui_items: list[tuple[str, int, int, int, int]] = []
    for it in raw_items:
        nm = str(it.get("name") or "").strip()
        if not nm:
            continue
        x = int(it["x"])
        y = int(it["y"])
        col = _nearest_cluster_idx(x, col_centers)
        row = _nearest_cluster_idx(y, row_centers)
        all_ui_items.append((nm, col, row, x, y))
        name_to_slot[nm.lower()] = (col, row, x, y)

    return name_to_slot, all_ui_items, rows_per_col


def read_windows_wallpaper_data_uri() -> str | None:
    """Read current user's Windows desktop wallpaper as a lightweight base64 JPEG URI (read-only)."""
    if sys.platform != "win32":
        return None
    candidates: list[Path] = []
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as key:
            val, _ = winreg.QueryValueEx(key, "WallPaper")
            if val:
                candidates.append(Path(os.path.expandvars(str(val))))
    except OSError:
        pass

    appdata = os.environ.get("APPDATA", "")
    if appdata:
        candidates.append(Path(appdata) / r"Microsoft\Windows\Themes\TranscodedWallpaper")

    for wp in candidates:
        try:
            if not wp.exists() or not wp.is_file():
                continue
            from PIL import Image  # type: ignore

            with Image.open(wp) as img:
                rgb = img.convert("RGB")
                rgb.thumbnail((1600, 1000))
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=80, optimize=True)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{b64}"
        except Exception:
            continue
    return None


def _assign_positions(
    items: list[DesktopItem],
    win_positions: dict[str, tuple[int, int]],
    ui_slots: dict[str, tuple[int, int, int, int]] | None = None,
    rows_per_col: int = 9,
) -> None:
    """Assign Windows-like column-first desktop grid coordinates, honoring real layout when present."""
    used_slots: set[tuple[int, int]] = set()
    ui_slots = ui_slots or {}

    # 1. Primary: live UIAutomation desktop coordinates (exact column & row)
    if ui_slots:
        for item in items:
            if item.position.from_windows_layout:
                used_slots.add((item.position.col, item.position.row))
                continue
            candidates = [
                item.display_name.lower(),
                item.name.lower(),
                Path(item.name).stem.lower(),
            ]
            matched = next((ui_slots[k] for k in candidates if k in ui_slots), None)
            if matched:
                col, row, x, y = matched
                while (col, row) in used_slots:
                    row += 1
                    if row >= rows_per_col:
                        row = 0
                        col += 1
                used_slots.add((col, row))
                item.position = DesktopPosition(
                    col=col,
                    row=row,
                    x=x,
                    y=y,
                    from_windows_layout=True,
                )

    # 2. Secondary: Registry ItemPos fallback
    if win_positions:
        xs = [xy[0] for xy in win_positions.values()]
        ys = [xy[1] for xy in win_positions.values()]
        min_x = min(xs) if xs else 0
        min_y = min(ys) if ys else 0
        cell_w, cell_h = 96, 98
        for item in items:
            if item.position.from_windows_layout:
                continue
            xy = win_positions.get(item.name.lower()) or win_positions.get(item.display_name.lower())
            if xy:
                col = max(0, round((xy[0] - min_x) / cell_w))
                row = max(0, round((xy[1] - min_y) / cell_h))
                while (col, row) in used_slots:
                    row += 1
                    if row >= rows_per_col:
                        row = 0
                        col += 1
                used_slots.add((col, row))
                item.position = DesktopPosition(
                    col=col,
                    row=row,
                    x=xy[0],
                    y=xy[1],
                    from_windows_layout=True,
                )

    # 3. Fill remaining items column-first (top-to-bottom, left-to-right like Windows Desktop)
    cur_col, cur_row = 0, 0
    for item in items:
        if item.position.from_windows_layout:
            continue
        while (cur_col, cur_row) in used_slots:
            cur_row += 1
            if cur_row >= rows_per_col:
                cur_row = 0
                cur_col += 1
        used_slots.add((cur_col, cur_row))
        item.position = DesktopPosition(col=cur_col, row=cur_row, from_windows_layout=False)

    items.sort(key=lambda it: (it.position.col, it.position.row, it.display_name.lower()))


SYSTEM_SHELL_NAMES = {
    "回收站",
    "recycle bin",
    "此电脑",
    "this pc",
    "网络",
    "network",
    "控制面板",
    "control panel",
}


def scan_desktop_rich(
    scan_mode: Literal["custom_dir", "windows_desktop"] = "custom_dir",
    target_dir: str | Path | None = None,
    extract_icons: bool = False,
    include_hidden: bool = False,
    max_entries: int | None = None,
) -> tuple[list[str], list[DesktopItem], int, str | None]:
    """
    Scan desktop entries strictly read-only, also returning (rows_per_col, wallpaper_data_uri).
    """
    sources: list[tuple[Literal["user_desktop", "public_desktop", "custom_dir"], Path]] = []
    ui_slots: dict[str, tuple[int, int, int, int]] = {}
    all_ui_items: list[tuple[str, int, int, int, int]] = []
    rows_per_col = 9
    wallpaper_uri: str | None = None

    if scan_mode == "windows_desktop":
        sources = resolve_windows_desktop_paths()
        win_positions = read_windows_desktop_positions()
        ui_slots, all_ui_items, rows_per_col = read_live_windows_desktop_layout()
        wallpaper_uri = read_windows_wallpaper_data_uri()
    else:
        if target_dir is None:
            raise ValueError("custom_dir 模式必须指定 target_dir")
        p = Path(target_dir).resolve()
        if not p.exists() or not p.is_dir():
            raise FileNotFoundError(f"目标目录不存在或不是文件夹: {p}")
        sources = [("custom_dir", p)]
        win_positions = {}

    scanned_paths: list[str] = [str(p) for _, p in sources]
    items: list[DesktopItem] = []
    matched_ui_names: set[str] = set()
    ext_icon_cache: dict[str, str | None] = {}

    for source_tag, root_dir in sources:
        raw_entries: list[Path] = []
        try:
            with os.scandir(root_dir) as it:
                for de in it:
                    raw_entries.append(Path(de.path))
                    if max_entries is not None and len(raw_entries) >= max_entries * 2:
                        break
            entries = sorted(raw_entries, key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError:
            continue

        for entry in entries:
            if max_entries is not None and len(items) >= max_entries:
                break
            lname = entry.name.lower()
            if lname in HIDDEN_SYSTEM_FILES:
                continue

            is_hidden = False if sys.platform == "win32" else entry.name.startswith(".")
            if sys.platform == "win32":
                try:
                    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(entry))
                    if attrs != -1 and (attrs & 0x02):  # FILE_ATTRIBUTE_HIDDEN
                        is_hidden = True
                except Exception:
                    pass

            if is_hidden and not include_hidden:
                continue

            is_dir = entry.is_dir()
            kind = detect_item_kind(entry, is_dir)
            ext = "" if is_dir else entry.suffix.lower()
            display_name = entry.name if is_dir else (entry.stem if ext in {".lnk", ".url", ".appref-ms"} else entry.name)

            matched_ui_names.add(display_name.lower())
            matched_ui_names.add(entry.name.lower())

            size_bytes = 0
            modified_at = ""
            created_at = ""
            try:
                st = entry.stat()
                size_bytes = 0 if is_dir else st.st_size
                modified_at = _format_ts(st.st_mtime)
                created_at = _format_ts(st.st_ctime)
            except OSError:
                pass

            icon_uri: str | None = None
            if extract_icons:
                # Shortcuts, executables, icons, and folders can have unique icons; data files share extension icon
                if is_dir or ext in {".lnk", ".url", ".exe", ".ico", ".appref-ms", ""}:
                    if is_dir and "__folder__" in ext_icon_cache:
                        icon_uri = ext_icon_cache["__folder__"]
                    else:
                        icon_uri = extract_windows_icon_data_uri(entry)
                        if is_dir:
                            ext_icon_cache["__folder__"] = icon_uri
                else:
                    if ext not in ext_icon_cache:
                        ext_icon_cache[ext] = extract_windows_icon_data_uri(entry)
                    icon_uri = ext_icon_cache[ext]

            items.append(
                DesktopItem(
                    id=_make_item_id(entry, source_tag),
                    name=entry.name,
                    display_name=display_name,
                    path=str(entry),
                    source=source_tag,
                    extension=ext,
                    is_dir=is_dir,
                    is_hidden=is_hidden,
                    kind=kind,
                    size_bytes=size_bytes,
                    modified_at=modified_at,
                    created_at=created_at,
                    icon_data_uri=icon_uri,
                )
            )

    # Add virtual Shell / UWP items observed on live Windows Desktop (e.g. 回收站, 联想应用商店)
    if scan_mode == "windows_desktop" and all_ui_items:
        for ui_name, col, row, x, y in all_ui_items:
            if ui_name.lower() in matched_ui_names:
                continue
            v_kind: Literal["system_shell", "uwp_app"] = (
                "system_shell" if ui_name.lower() in SYSTEM_SHELL_NAMES else "uwp_app"
            )
            items.append(
                DesktopItem(
                    id=_make_item_id(Path(f"shell://{ui_name}"), "user_desktop"),
                    name=ui_name,
                    display_name=ui_name,
                    path=f"shell://{ui_name}",
                    source="user_desktop",
                    extension="",
                    is_dir=False,
                    is_hidden=False,
                    kind=v_kind,
                    position=DesktopPosition(
                        col=col,
                        row=row,
                        x=x,
                        y=y,
                        from_windows_layout=True,
                    ),
                )
            )

    _assign_positions(items, win_positions, ui_slots=ui_slots, rows_per_col=rows_per_col)
    return scanned_paths, items, rows_per_col, wallpaper_uri


def scan_desktop(
    scan_mode: Literal["custom_dir", "windows_desktop"] = "custom_dir",
    target_dir: str | Path | None = None,
    extract_icons: bool = False,
    include_hidden: bool = False,
) -> tuple[list[str], list[DesktopItem]]:
    """Backward-compatible wrapper returning (scanned_paths, items)."""
    scanned_paths, items, _, _ = scan_desktop_rich(
        scan_mode=scan_mode,
        target_dir=target_dir,
        extract_icons=extract_icons,
        include_hidden=include_hidden,
    )
    return scanned_paths, items
