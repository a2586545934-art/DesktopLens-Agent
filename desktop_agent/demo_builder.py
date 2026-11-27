"""Deterministic generator for realistic synthetic desktop fixtures inside the workspace."""

from __future__ import annotations

import struct
import zipfile
import zlib
from pathlib import Path


def build_synthetic_lnk(
    target_path: str,
    description: str = "",
    working_dir: str = "",
    arguments: str = "",
    icon_location: str = "",
) -> bytes:
    """Create a valid MS-SHLLINK (.lnk) binary file containing LinkInfo + Unicode StringData."""
    flags = 0x02 | 0x80  # HasLinkInfo | IsUnicode
    if description:
        flags |= 0x04
    if working_dir:
        flags |= 0x10
    if arguments:
        flags |= 0x20
    if icon_location:
        flags |= 0x40

    clsid = bytes.fromhex("0114020000000000C000000000000046")
    header = bytearray(76)
    struct.pack_into("<I", header, 0, 0x4C)
    header[4:20] = clsid
    struct.pack_into("<I", header, 20, flags)

    # Build LinkInfo (VolumeIDAndLocalBasePath = 0x01)
    base_bytes = target_path.encode("latin-1", errors="replace") + b"\x00"
    suffix_bytes = b"\x00"
    u_base_bytes = target_path.encode("utf-16-le") + b"\x00\x00"
    u_suffix_bytes = b"\x00\x00"

    link_info_hdr_size = 36
    volume_id_offset = 0
    local_base_offset = link_info_hdr_size
    common_net_offset = 0
    common_suffix_offset = local_base_offset + len(base_bytes)
    u_base_offset = common_suffix_offset + len(suffix_bytes)
    u_suffix_offset = u_base_offset + len(u_base_bytes)
    link_info_size = u_suffix_offset + len(u_suffix_bytes)

    link_info = struct.pack(
        "<IIIIIIIII",
        link_info_size,
        link_info_hdr_size,
        0x01,  # VolumeIDAndLocalBasePath
        volume_id_offset,
        local_base_offset,
        common_net_offset,
        common_suffix_offset,
        u_base_offset,
        u_suffix_offset,
    ) + base_bytes + suffix_bytes + u_base_bytes + u_suffix_bytes

    def pack_str(s: str) -> bytes:
        return struct.pack("<H", len(s)) + s.encode("utf-16-le")

    str_data = bytearray()
    for val in (description, working_dir, arguments, icon_location):
        if val:
            str_data.extend(pack_str(val))

    terminal = struct.pack("<I", 0)
    return bytes(header) + link_info + bytes(str_data) + terminal


def build_synthetic_docx(dest: Path, title: str, author: str, paragraphs: list[str]) -> None:
    """Create a valid Office Open XML .docx file with core metadata and document paragraphs."""
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{_xml_esc(title)}</dc:title>"
        f"<dc:creator>{_xml_esc(author)}</dc:creator>"
        "</cp:coreProperties>"
    )
    p_xml = "".join(
        f"<w:p><w:r><w:t>{_xml_esc(p)}</w:t></w:r></w:p>" for p in paragraphs
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{p_xml}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("docProps/core.xml", core_xml)
        zf.writestr("word/document.xml", doc_xml)


def build_synthetic_pdf(dest: Path, title: str, author: str, lines: list[str]) -> None:
    """Create a valid PDF with compressed content stream and ToUnicode CMap supporting CJK + English."""
    full_text = "\n".join(lines)
    unique_chars = list(dict.fromkeys(ch for ch in full_text if ch not in "\r\n"))
    char_to_gid = {ch: idx + 1 for idx, ch in enumerate(unique_chars)}

    bf_lines = [
        f"<{gid:04X}> <{ord(ch):04X}>"
        for ch, gid in char_to_gid.items()
        if ord(ch) <= 0xFFFF
    ]
    cmap_text = (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\n"
        "begincmap\n"
        "/CMapType 2 def\n"
        f"{len(bf_lines)} beginbfchar\n"
        + "\n".join(bf_lines)
        + "\nendbfchar\n"
        "endcmap\n"
        "end\n"
        "end\n"
    ).encode("latin-1")

    content_ops: list[str] = ["BT", "/F1 12 Tf", "50 760 Td"]
    for idx, line in enumerate(lines):
        hex_gids = "".join(f"{char_to_gid.get(ch, 1):04X}" for ch in line if ch in char_to_gid)
        if idx > 0:
            content_ops.append("0 -18 Td")
        content_ops.append(f"<{hex_gids}> Tj")
    content_ops.append("ET")
    content_stream = zlib.compress("\n".join(content_ops).encode("latin-1"))
    compressed_cmap = zlib.compress(cmap_text)

    title_hex = ("FEFF" + title.encode("utf-16-be").hex().upper())
    author_hex = ("FEFF" + author.encode("utf-16-be").hex().upper())

    objs: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type0 /BaseFont /SimSun /Encoding /Identity-H /ToUnicode 6 0 R >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(content_stream)} /Filter /FlateDecode >>\nstream\n".encode("latin-1")
        + content_stream
        + b"\nendstream\nendobj\n",
        f"6 0 obj\n<< /Length {len(compressed_cmap)} /Filter /FlateDecode >>\nstream\n".encode("latin-1")
        + compressed_cmap
        + b"\nendstream\nendobj\n",
        f"7 0 obj\n<< /Title <{title_hex}> /Author <{author_hex}> >>\nendobj\n".encode("latin-1"),
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 7 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    dest.write_bytes(bytes(pdf))


def _xml_esc(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def create_demo_desktop(target_dir: Path) -> Path:
    """Populate a realistic multi-type simulated desktop directory for safe offline testing."""
    target_dir.mkdir(parents=True, exist_ok=True)

    # 1. Software shortcuts (.lnk & .url)
    (target_dir / "Visual Studio Code.lnk").write_bytes(
        build_synthetic_lnk(
            target_path=r"C:\Users\Demo\AppData\Local\Programs\Microsoft VS Code\Code.exe",
            description="Visual Studio Code 代码编辑器",
            working_dir=r"D:\Projects",
        )
    )
    (target_dir / "微信 WeChat.lnk").write_bytes(
        build_synthetic_lnk(
            target_path=r"C:\Program Files\Tencent\WeChat\WeChat.exe",
            description="WeChat 即时通讯桌面客户端",
        )
    )
    (target_dir / "Google Chrome.lnk").write_bytes(
        build_synthetic_lnk(
            target_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            description="Chrome 网页浏览器",
        )
    )
    (target_dir / "Figma 设计工具.lnk").write_bytes(
        build_synthetic_lnk(
            target_path=r"C:\Users\Demo\AppData\Local\Figma\Figma.exe",
            description="Figma UI 协作设计软件",
        )
    )
    (target_dir / "Steam.url").write_text(
        "[InternetShortcut]\nURL=steam://open/main\nIconIndex=0\n",
        encoding="utf-8",
    )

    # 2. Installer executable stub
    (target_dir / "NodeJS_v24_Setup_Installer.exe").write_bytes(b"MZ" + b"\x00" * 128)

    # 3. PDF documents
    build_synthetic_pdf(
        target_dir / "技术开发外包协议_2026终版.pdf",
        title="软件系统技术开发外包协议",
        author="法务部",
        lines=[
            "软件系统技术开发外包协议",
            "甲方：星辰科技有限公司   乙方：云帆软件工作室",
            "第一条 项目内容与交付标准：乙方负责开发智能桌面整理系统。",
            "第二条 保密条款与违约责任：双方应对商业秘密严格保密。",
        ],
    )
    build_synthetic_pdf(
        target_dir / "Attention_Is_All_You_Need_中文精读.pdf",
        title="Transformer 论文笔记与结构解析",
        author="Research Note",
        lines=[
            "Abstract: Transformer architecture based solely on attention mechanisms.",
            "Introduction: 论文精读笔记与实验对比分析，包含多头注意力机制详解。",
            "References: Vaswani et al. arXiv 2017.",
        ],
    )
    build_synthetic_pdf(
        target_dir / "11月差旅报销电子发票汇总.pdf",
        title="差旅费报销电子发票",
        author="财务中心",
        lines=[
            "增值税电子普通发票 - 差旅报销单",
            "纳税人识别号：91310000MA1234567X",
            "价税合计金额：人民币 2,480.00 元",
        ],
    )

    # 4. Word (.docx) documents
    build_synthetic_docx(
        target_dir / "2026Q4产品研发周报_第12周.docx",
        title="2026年Q4产品研发周报",
        author="产品研发部",
        paragraphs=[
            "2026 Q4 第12周产品研发周报",
            "一、本周项目进度：完成桌面Agent内容识别引擎与可视化界面联调。",
            "二、下周工作计划：推进测试验收与版本发布。",
        ],
    )
    build_synthetic_docx(
        target_dir / "深度学习课程读书笔记.docx",
        title="深度学习核心概念学习笔记",
        author="学习记录",
        paragraphs=[
            "深度学习课程笔记与习题整理",
            "章节一：反向传播算法与梯度下降优化器总结。",
            "章节二：卷积神经网络与注意力机制讲义摘要。",
        ],
    )

    # 5. Spreadsheet (.xlsx)
    import openpyxl  # type: ignore

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "部门预算明细"
    ws.append(["科目", "预算金额(元)", "报销状态", "备注"])
    ws.append(["云服务器采购", 12000, "已审批", "年度基础设施费用"])
    ws.append(["差旅交通费", 3500, "待报销", "11月出差票据"])
    wb.save(target_dir / "2026部门预算与报销明细.xlsx")

    # 6. Folders with distinct semantics
    proj_dir = target_dir / "智能助手前端工程_源码"
    proj_dir.mkdir(exist_ok=True)
    (proj_dir / "src").mkdir(exist_ok=True)
    (proj_dir / "package.json").write_text('{"name": "desktop-ui", "version": "1.0.0"}', encoding="utf-8")
    (proj_dir / "README.md").write_text("# Desktop UI Project\n前端源码仓库，包含组件与构建脚本。", encoding="utf-8")
    (proj_dir / "src" / "index.ts").write_text("export const version = '1.0.0';\n", encoding="utf-8")

    study_dir = target_dir / "机器学习课程资料"
    study_dir.mkdir(exist_ok=True)
    (study_dir / "第1章_线性回归讲义.txt").write_text("机器学习课程讲义：梯度下降与损失函数推导", encoding="utf-8")
    build_synthetic_pdf(
        study_dir / "期末复习题库与论文阅读.pdf",
        title="机器学习课程复习题",
        author="教研组",
        lines=["机器学习期末复习题与实验指导书"],
    )

    temp_dir = target_dir / "临时截图与未整理杂项"
    temp_dir.mkdir(exist_ok=True)
    (temp_dir / "会议白板记录.txt").write_text("临时备忘录：待清理桌面旧资料", encoding="utf-8")
    (temp_dir / "旧版安装包.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    # Mixed-PDF folder ("打印版" with contract PDF + invoice PDF + study PDF)
    mixed_dir = target_dir / "打印版"
    mixed_dir.mkdir(exist_ok=True)
    build_synthetic_pdf(
        mixed_dir / "房屋租赁合同.pdf",
        title="房屋租赁协议",
        author="行政部",
        lines=["甲方与乙方签署房屋租赁合同及违约责任条款"],
    )
    build_synthetic_pdf(
        mixed_dir / "出差发票报销.pdf",
        title="差旅电子发票",
        author="财务",
        lines=["增值税电子发票 价税合计金额 1200 元 差旅报销"],
    )
    build_synthetic_pdf(
        mixed_dir / "计量经济学复习讲义.pdf",
        title="时间序列与计量经济学讲义",
        author="课程资料",
        lines=["金融计量课程讲义与回归模型论文摘要"],
    )

    # 7. Image screenshot & Archive
    from PIL import Image  # type: ignore

    img = Image.new("RGB", (64, 64), color=(37, 99, 235))
    img.save(target_dir / "屏幕截图_2026-11-20.png")

    with zipfile.ZipFile(target_dir / "设计素材备份包.zip", "w") as zf:
        zf.writestr("icons/logo.svg", "<svg></svg>")
        zf.writestr("readme.txt", "临时打包文件")

    return target_dir
