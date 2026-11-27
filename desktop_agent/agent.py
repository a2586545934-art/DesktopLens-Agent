"""LLM-first Desktop Organization Agent with deep content inspection and local fallback."""

from __future__ import annotations

import json
import re
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from desktop_agent.config import LLMConfig, load_llm_config
from desktop_agent.file_types import (
    EBOOK_OTHER_EXTENSIONS,
    NON_CLEANUP_CODE_EXTENSIONS,
    STAT_CODE_LABELS,
    TEMP_CLEANUP_OTHER_EXTENSIONS,
)
from desktop_agent.inspectors import inspect_desktop_item
from desktop_agent.inspectors.folder_inspector import SKIP_HEAVY_DIRS, inspect_folder
from desktop_agent.llm_client import LLMClientError, UnifiedLLMClient
from desktop_agent.models import (
    AgentTraceStep,
    CategorySummary,
    DesktopAnalysisReport,
    DesktopItem,
    InspectionResult,
    ItemClassification,
)
from desktop_agent.scanner import scan_desktop_rich

CATEGORY_TAXONOMY: dict[str, dict[str, str]] = {
    "软件与常用工具": {
        "color": "#3B82F6",
        "description": "浏览器、即时通讯、办公软件与高频效率工具快捷方式",
    },
    "代码文件": {
        "color": "#0EA5E9",
        "description": "兜底存放暂时无法明确识别具体用途的编程源码、Stata (.dta/.gph)、SPSS (.sav/.spv) 等代码与统计分析文件",
    },
    "开发与项目": {
        "color": "#8B5CF6",
        "description": "IDE 编辑器、运维工具、源码工程与技术项目文件夹",
    },
    "工作文档": {
        "color": "#06B6D4",
        "description": "合同协议、工作周报、方案规划、演示文稿与业务表格",
    },
    "学习与资料": {
        "color": "#F59E0B",
        "description": "学术论文、课程讲义、读书笔记与技术教程资料",
    },
    "财务与票据": {
        "color": "#10B981",
        "description": "发票报销、预算明细、采购账单与税务档案",
    },
    "媒体与设计": {
        "color": "#EC4899",
        "description": "设计工具、图像素材、截屏图片与音视频文件",
    },
    "生活与娱乐": {
        "color": "#6366F1",
        "description": "游戏平台、影音播放与个人兴趣娱乐应用",
    },
    "临时与安装包": {
        "color": "#F97316",
        "description": "软件安装包、压缩归档包与桌面临时待整理杂物",
    },
}

ProgressCallback = Callable[[str, int], None]

AGENT_SYSTEM_PROMPT = """你是一个专业的 Windows 桌面内容识别与整理规划 Agent（第一版仅只读分析，不做任何文件修改）。
你会收到扫描到的桌面项目列表，以及通过本地内容解析工具提取到的真实线索（快捷方式目标、PE软件信息、PDF正文、Word正文、文件夹子目录与文件分布等）。

你的任务：
1. 根据文件名、类型和提取出的真实内容线索，精准识别每个项目的「具体内容类型 (content_type)」与「建议分类 (category)」。
2. 如对某个项目线索不够充分，可调用工具 `inspect_item_deeply` 获取更多文本内容或更深层目录细节；如已有足够信息则直接输出最终 JSON。
3. `category` 必须严格从以下 9 个标准分类中选择其一：
   - 软件与常用工具
   - 代码文件（兜底独立分区：当单独的代码源码、Stata .dta/.gph、SPSS .sav/.spv 或脚本**无法识别出明确具体用途**时放入桌面【代码文件】文件夹）
   - 开发与项目（IDE 软件快捷方式、Git 代码工程目录、源码压缩包，以及能识别为工程/API/部署等开发用途的代码）
   - 工作文档
   - 学习与资料
   - 财务与票据
   - 媒体与设计
   - 生活与娱乐
   - 临时与安装包
   注意：对 .do/.dta/.gph/.sav/.spv/.r/.ipynb/.py/.sql 等代码或统计分析文件：能从文件名、代码注释或所属目录识别出明确用途的，优先归入原对应分类（如作业/讲义/论文代码归入「学习与资料」，软件工程开发归入「开发与项目」，财务/汇报脚本归入「财务与票据」或「工作文档」）；仅确实无法识别具体用途的才归入「代码文件」（单独【代码文件】文件夹），**严禁**归入「临时与安装包」待清理区；只有安装包(.exe/.msi)、压缩包(.zip/.rar)、临时文件(.tmp)与零散截图才归入「临时与安装包」。
4. 为每个项目给出：
   - `item_id`: 必须与输入一致
   - `content_type`: 精确到场景的中文内容类型，例如 "合同协议 (PDF)"、"产品周报 (Word)"、"代码编辑器 (IDE)"、"代码工程文件夹"、"差旅报销发票 (PDF)"、"课程学习资料文件夹"、"软件安装包 (.exe)"
   - `category`: 上述 9 个标准分类之一
   - `suggested_zone`: 建议归纳目标路径或桌面位置，例如 "工作文档/合同协议"、"保留在桌面常用软件区"、"开发与项目/源码仓库"、"临时归档/安装包清理区"
   - `confidence`: 0.50 到 0.99 之间的小数
   - `summary`: 1-2 句简洁内容摘要
   - `reason`: 结合具体提取到的内容或元数据说明判断依据
   - `tags`: 2-4 个简短中文标签
5. 额外给出 `organization_advice`（3-5 条具体、可执行的桌面分区与整理建议，提醒第一版仅提供只读规划预览）。

请严格返回 JSON 对象，格式如下：
{
  "items": [
    {
      "item_id": "...",
      "content_type": "...",
      "category": "...",
      "suggested_zone": "...",
      "confidence": 0.92,
      "summary": "...",
      "reason": "...",
      "tags": ["...", "..."]
    }
  ],
  "organization_advice": ["...", "..."]
}"""

AGENT_TOOLS_SCHEMA = [
    {
        "name": "inspect_item_deeply",
        "description": "当某桌面文件（如PDF、Word或文件夹）现有摘要线索不足时，按 item_id 深度读取更多正文片段或更深层目录清单。",
        "parameters": {
            "type": "object",
            "properties": {
                "item_id": {
                    "type": "string",
                    "description": "要深度检查的桌面项目 item_id",
                }
            },
            "required": ["item_id"],
        },
    }
]


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _enforce_code_classification_guardrail(item: DesktopItem, cls: ItemClassification) -> ItemClassification:
    """Route code/stat files to functional partitions when known, and fall back to 【代码文件】 (never cleanup quarantine)."""
    if item.is_dir:
        return cls
    ext = (item.extension or Path(item.name).suffix).lower()
    if ext in NON_CLEANUP_CODE_EXTENSIONS:
        if cls.category == "临时与安装包" or cls.category not in CATEGORY_TAXONOMY or (
            cls.category == "工作文档" and cls.confidence < 0.72
        ):
            guarded = _classify_item_locally(item, engine_label=cls.evidence_source)
            if guarded.category == "临时与安装包":
                guarded.category = "代码文件"
            guarded.reason = f"{guarded.reason}（已由代码文件安全护栏重新分流，原建议：{cls.category}）"
            return guarded
        return cls
    if item.kind == "other" and cls.category == "临时与安装包" and ext not in TEMP_CLEANUP_OTHER_EXTENSIONS:
        cls.category = "工作文档"
        cls.confidence = min(cls.confidence, 0.60)
        cls.suggested_zone = "其他待确认/保留原位"
        cls.reason = "特殊/未识别扩展名文件，安全策略禁止自动归入待清理区。"
    return cls


def _classify_item_locally(item: DesktopItem, engine_label: str = "本地内容解析引擎") -> ItemClassification:
    """Multi-signal local fallback classifier grounded in extracted content, metadata, and filenames."""
    ins = item.inspection
    text_pool = " ".join(
        filter(
            None,
            [
                item.name,
                item.display_name,
                ins.title if ins else "",
                ins.target_path if ins else "",
                ins.target_url if ins else "",
                ins.app_product if ins else "",
                ins.app_description if ins else "",
                ins.app_company if ins else "",
                " ".join(ins.clues) if ins else "",
                ins.text_excerpt[:1500] if ins else "",
            ],
        )
    ).lower()

    ext = item.extension.lower()

    # 0. Windows System Shell & UWP desktop entries
    if item.kind == "system_shell":
        return ItemClassification(
            item_id=item.id,
            content_type="Windows 系统核心图标",
            category="软件与常用工具",
            suggested_zone="保留在桌面左上角",
            confidence=0.98,
            summary=f"{item.display_name} 为 Windows 系统默认桌面功能入口。",
            reason="系统核心图标，建议保留在桌面首列顶部。",
            tags=["系统图标", "固有入口"],
            evidence_source=engine_label,
        )

    if item.kind == "uwp_app":
        return ItemClassification(
            item_id=item.id,
            content_type="Windows 商店应用 (UWP)",
            category="软件与常用工具",
            suggested_zone="桌面软件区",
            confidence=0.90,
            summary=f"{item.display_name} 为桌面上的微软商店/系统应用入口。",
            reason="通过 Windows 桌面视图识别为 UWP 应用快捷入口。",
            tags=["应用软件", "UWP"],
            evidence_source=engine_label,
        )

    # 1. Software shortcuts / web shortcuts / executables
    if item.kind in {"software_shortcut", "web_shortcut", "executable"}:
        if ext in {".exe", ".msi"} and any(
            k in text_pool for k in ("setup", "install", "installer", "安装包", "驱动", "update", "v1", "v2")
        ):
            return ItemClassification(
                item_id=item.id,
                content_type="软件安装程序 / 更新包",
                category="临时与安装包",
                suggested_zone="临时归档/安装包待清理",
                confidence=0.90,
                summary=f"{item.display_name} 为桌面上的可执行安装程序。",
                reason="文件类型为可执行文件且名称/属性包含安装特征，建议安装完成后移出桌面。",
                tags=["安装包", "可执行程序", "待清理"],
                evidence_source=engine_label,
            )

        if any(
            k in text_pool
            for k in ("vscode", "visual studio code", "code.exe", "cursor", "pycharm", "idea", "git", "docker", "postman", "powershell", "terminal", "navicat", "dbeaver", "antigravity")
        ):
            return ItemClassification(
                item_id=item.id,
                content_type="开发工具 / IDE 与编程辅助软件",
                category="开发与项目",
                suggested_zone="桌面左侧/开发工具区",
                confidence=0.93,
                summary=f"{(ins.title if ins and ins.title else item.display_name)} 是编程开发类软件快捷方式。",
                reason=f"解析快捷方式目标/软件信息匹配开发工具特征（{ins.target_path or item.display_name}）。",
                tags=["开发工具", "IDE", "软件快捷方式"],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("photoshop", "figma", "premiere", "blender", "jianying", "capcut", "illustrator", "cad")):
            return ItemClassification(
                item_id=item.id,
                content_type="创意设计与音视频制作软件",
                category="媒体与设计",
                suggested_zone="桌面软件区/设计创作",
                confidence=0.90,
                summary=f"{item.display_name} 为视觉设计或多媒体创作软件。",
                reason="软件名称或目标路径匹配设计创作软件特征。",
                tags=["设计软件", "多媒体", "软件"],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("steam", "epic", "wegame", "battlenet", "cloudmusic", "spotify", "qqmusic", "potplayer", "vlc", "genshin", "yuanshen")):
            return ItemClassification(
                item_id=item.id,
                content_type="游戏与影音娱乐软件",
                category="生活与娱乐",
                suggested_zone="娱乐与个人应用/快捷方式",
                confidence=0.90,
                summary=f"{item.display_name} 为游戏平台或影音娱乐应用。",
                reason="快捷方式目标或 URL 协议匹配游戏/影音软件。",
                tags=["娱乐", "游戏/影音", "软件"],
                evidence_source=engine_label,
            )

        if item.kind == "web_shortcut":
            return ItemClassification(
                item_id=item.id,
                content_type="网页快捷方式 (.url)",
                category="软件与常用工具",
                suggested_zone="浏览器书签或桌面快捷区",
                confidence=0.84,
                summary=f"指向外部网页 {ins.target_url if ins and ins.target_url else ''} 的桌面快捷方式。",
                reason="解析 .url 文件提取到网页链接目标。",
                tags=["网页快捷方式", "在线工具"],
                evidence_source=engine_label,
            )

        return ItemClassification(
            item_id=item.id,
            content_type="常用桌面应用软件",
            category="软件与常用工具",
            suggested_zone="桌面左侧/高频软件区",
            confidence=0.87,
            summary=f"{(ins.title if ins and ins.title else item.display_name)} 为日常办公、浏览或通讯软件。",
            reason=f"解析快捷方式或可执行元数据确认属于常用桌面软件（{', '.join(ins.clues[:2]) if ins else item.name}）。",
            tags=["常用软件", "快捷方式"],
            evidence_source=engine_label,
        )

    # 2. Folders
    if item.kind == "folder":
        stats = ins.folder_stats if ins else {}
        markers = " ".join(stats.get("markers", [])).lower()
        top_exts = stats.get("top_extensions", {})

        if stats.get("is_mixed_docs") and not any(k in item.name.lower() for k in ("课程", "源码", "code", "project")):
            return ItemClassification(
                item_id=item.id,
                content_type="混合文档文件夹（含多种 PDF/文档）",
                category="工作文档",
                suggested_zone="建议点开按内部文件类型拆分归档",
                confidence=0.88,
                summary=f"内含 {stats.get('total_files', 0)} 个文件，混合了多种类型 PDF/办公文档，建议双击打开查看内部每份文件的分类。",
                reason="目录抽样发现包含多份不同类型的 PDF 或办公文档。",
                tags=["混合文档", "建议点开查看", "文件夹"],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("发票", "报销", "财务", "预算", "账单", "税", "invoice", "receipt")):
            return ItemClassification(
                item_id=item.id,
                content_type="财务与报销资料文件夹",
                category="财务与票据",
                suggested_zone="财务与票据/日常报销归档",
                confidence=0.91,
                summary=f"包含 {stats.get('total_files', 0)} 个文件的财务/票据相关文件夹。",
                reason="文件夹名称或内部抽样文档包含发票、报销或预算关键词。",
                tags=["文件夹", "财务票据", "归档"],
                evidence_source=engine_label,
            )

        if ".git" in markers or "项目" in markers or any(k in text_pool for k in ("源码", "code", "project", "repo", "src", "package.json", "pyproject.toml")) or any(
            e in top_exts for e in (".py", ".js", ".ts", ".java", ".cpp", ".go", ".rs")
        ):
            return ItemClassification(
                item_id=item.id,
                content_type="代码工程与开发项目文件夹",
                category="开发与项目",
                suggested_zone="开发与项目/Workspace目录",
                confidence=0.92,
                summary=f"内含 {stats.get('total_files', 0)} 个文件的软件/代码工程目录，不建议直接堆积在桌面。",
                reason=f"目录扫描发现代码文件或工程标记（{', '.join(stats.get('markers', [])[:2]) or '代码文件分布'}）。",
                tags=["代码项目", "文件夹", "建议移入Workspace"],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("课程", "学习", "论文", "讲义", "笔记", "教材", "考研", "机器学习", "course", "study", "lecture")):
            return ItemClassification(
                item_id=item.id,
                content_type="课程学习与研究资料文件夹",
                category="学习与资料",
                suggested_zone="学习与资料/课程与文献",
                confidence=0.90,
                summary=f"收集了 {stats.get('total_files', 0)} 个学习讲义、论文或笔记的文件夹。",
                reason="文件夹名称及内部文件分布指向课程学习或学术研究资料。",
                tags=["学习资料", "文件夹", "知识库"],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("合同", "客户", "项目资料", "汇报", "方案", "文档", "归档", "work", "doc")):
            return ItemClassification(
                item_id=item.id,
                content_type="工作文档与业务资料文件夹",
                category="工作文档",
                suggested_zone="工作文档/业务归档",
                confidence=0.88,
                summary=f"包含 {stats.get('total_files', 0)} 个工作文档或业务文件的文件夹。",
                reason="文件夹名称与内部文档类型分布匹配办公业务归档。",
                tags=["工作文档", "文件夹"],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("临时", "杂项", "截图", "桌面清理", "temp", "tmp", "未整理", "下载")):
            return ItemClassification(
                item_id=item.id,
                content_type="桌面临时文件与待整理杂项文件夹",
                category="临时与安装包",
                suggested_zone="临时归档/待清理目录",
                confidence=0.89,
                summary=f"用于临时暂存文件与截图的文件夹（含 {stats.get('total_files', 0)} 个文件）。",
                reason="文件夹名称与内部混合文件类型显示为临时暂存区。",
                tags=["临时文件", "待整理", "文件夹"],
                evidence_source=engine_label,
            )

        img_count = sum(top_exts.get(e, 0) for e in (".png", ".jpg", ".jpeg", ".psd", ".svg", ".webp"))
        if img_count >= 2 and img_count >= stats.get("total_files", 0) * 0.5:
            return ItemClassification(
                item_id=item.id,
                content_type="图片与设计素材文件夹",
                category="媒体与设计",
                suggested_zone="媒体与设计/素材库",
                confidence=0.86,
                summary=f"主要包含图片/视觉素材的文件夹（{stats.get('total_files', 0)} 个文件）。",
                reason="目录内高比例文件为图像或设计素材格式。",
                tags=["素材库", "图片", "文件夹"],
                evidence_source=engine_label,
            )

        return ItemClassification(
            item_id=item.id,
            content_type="通用资料文件夹",
            category="工作文档",
            suggested_zone="工作文档/综合文件夹",
            confidence=0.76,
            summary=f"包含 {stats.get('total_files', 0)} 个文件、{stats.get('total_dirs', 0)} 个子目录的桌面文件夹。",
            reason="基于目录结构与文件扩展名分布进行综合归类。",
            tags=["文件夹", "综合资料"],
            evidence_source=engine_label,
        )

    # 3. PDF & Word & Spreadsheets & Presentations & Code / Statistical Artifacts
    if item.kind in {"pdf", "word", "spreadsheet", "presentation", "text_code"}:
        ext = (item.extension or Path(item.name).suffix).lower()
        is_code_file = item.kind == "text_code" and ext in NON_CLEANUP_CODE_EXTENSIONS
        stat_meta = STAT_CODE_LABELS.get(ext) if is_code_file else None
        fmt_label = {
            "pdf": "PDF",
            "word": "Word",
            "spreadsheet": "表格",
            "presentation": "PPT",
            "text_code": stat_meta[0] if stat_meta else (f"代码 ({ext})" if is_code_file else "文本/代码"),
        }[item.kind]

        if any(k in text_pool for k in ("发票", "报销", "差旅", "税号", "金额", "价税合计", "预算", "账单", "收据", "invoice", "expense", "budget")):
            return ItemClassification(
                item_id=item.id,
                content_type=f"财务票据 / 财务分析 ({fmt_label})",
                category="财务与票据",
                suggested_zone="财务与票据/报销与预算",
                confidence=0.92,
                summary=f"识别为财务报销、发票或预算分析类 {fmt_label}。",
                reason="文件名或正文提取到发票、报销、预算或金额等明确财务关键词。",
                tags=["财务", "票据/预算", ext or fmt_label],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("合同", "协议", "甲方", "乙方", "违约责任", "保密条款", "签署", "contract", "agreement", "nda")):
            return ItemClassification(
                item_id=item.id,
                content_type=f"合同与法务协议 ({fmt_label})",
                category="工作文档",
                suggested_zone="工作文档/合同与法务",
                confidence=0.94,
                summary=f"包含甲乙方权利义务或签约条款的正式协议 {fmt_label} 文档。",
                reason="提取文本包含合同/协议/甲乙方/条款等法律商务特征。",
                tags=["合同协议", "商务法务", fmt_label],
                evidence_source=engine_label,
            )

        is_hw_code = bool(re.search(r"(?:^|[^a-z0-9])hw\d+(?:[^a-z0-9]|$)", text_pool))
        if is_hw_code or any(
            k in text_pool
            for k in (
                "abstract", "introduction", "references", "arxiv", "transformer", "attention",
                "论文", "实验", "神经网络", "摘要", "参考文献", "笔记", "讲义", "习题", "课程",
                "作业", "lecture", "homework", "复试", "时间序列", "金融计量", "计量经济",
            )
        ):
            ctype = (
                f"{stat_meta[0]} · 课程/学习脚本"
                if stat_meta
                else (f"课程作业 / 学术代码 ({ext})" if is_code_file else f"学术论文 / 学习笔记 ({fmt_label})")
            )
            return ItemClassification(
                item_id=item.id,
                content_type=ctype,
                category="学习与资料",
                suggested_zone="学习与资料/课程作业与笔记" if is_code_file else "学习与资料/论文与笔记",
                confidence=0.91,
                summary=f"识别为课程作业、讲义实验或学术研究用途的 {fmt_label}。",
                reason="文件名或源码/正文包含作业、讲义、论文或学术实验关键词，按用途归入【学习与资料】。",
                tags=["论文/学习", "课程代码" if is_code_file else "知识沉淀", ext or fmt_label],
                evidence_source=engine_label,
            )

        if any(k in text_pool for k in ("周报", "月报", "总结", "汇报", "需求", "prd", "方案", "计划", "会议纪要", "okr", "kpi", "项目进度")):
            return ItemClassification(
                item_id=item.id,
                content_type=f"工作汇报 / 业务脚本 ({fmt_label})",
                category="工作文档",
                suggested_zone="工作文档/汇报与方案",
                confidence=0.91,
                summary=f"工作进度汇报、产品需求或业务办公用途的 {fmt_label}。",
                reason="文件名或正文段落体现周报、方案规划或会议纪要特征。",
                tags=["工作汇报", "方案文档", ext or fmt_label],
                evidence_source=engine_label,
            )

        if (
            item.kind == "text_code"
            and ext not in STAT_CODE_LABELS
            and any(
                k in text_pool
                for k in (
                    "api", "架构", "接口", "readme", "部署", "server", "backend", "frontend",
                    "fastapi", "flask", "django", "react", "vue", "docker", "kubernetes",
                    "cli", "sdk", "agent", "爬虫", "服务台", "config",
                )
            )
        ):
            return ItemClassification(
                item_id=item.id,
                content_type=f"软件开发与工程脚本 ({ext or '文本'})",
                category="开发与项目",
                suggested_zone="开发与项目/工程源码与配置",
                confidence=0.89,
                summary=f"可明确识别为软件工程、接口服务或部署配置用途的代码文件 {item.display_name}。",
                reason="文件名及源码内容体现明确的 API/服务/配置工程特征，归入【开发与项目】。",
                tags=["工程开发", "代码/配置", ext or "code"],
                evidence_source=engine_label,
            )

        if is_code_file:
            if stat_meta:
                ctype, zone, conf, tags = stat_meta
                return ItemClassification(
                    item_id=item.id,
                    content_type=ctype,
                    category="代码文件",
                    suggested_zone=zone,
                    confidence=conf,
                    summary=f"{item.display_name} 为统计分析或编程代码相关文件（{ext}），暂未识别到明确的课程/项目归属。",
                    reason=f"文件扩展名 {ext} 属于代码/统计文件但缺乏足够用途上下文，已安全兜底归入独立【代码文件】分区。",
                    tags=list(tags),
                    evidence_source=engine_label,
                )
            return ItemClassification(
                item_id=item.id,
                content_type=f"未归类代码与脚本 ({ext or '源码'})",
                category="代码文件",
                suggested_zone="代码文件/待识别源码与脚本",
                confidence=0.86,
                summary=f"{item.display_name} 为程序源码或配置脚本，暂未识别出所属课程或业务项目。",
                reason=f"扩展名 {ext} 属于代码文件但缺少明确的业务/学习上下文，已兜底归入独立【代码文件】分区。",
                tags=["代码文件", "待确认用途"],
                evidence_source=engine_label,
            )

        if ext == ".txt" and ("新建 文本文档" in item.name or item.size_bytes == 0):
            return ItemClassification(
                item_id=item.id,
                content_type="新建/空白临时文本 (.txt)",
                category="临时与安装包",
                suggested_zone="临时归档/空白临时文本",
                confidence=0.82,
                summary=f"桌面临时或空白记事本文件 {item.display_name}。",
                reason="文件为空白文本或默认新建未命名文本。",
                tags=["临时文件", "文本"],
                evidence_source=engine_label,
            )

        return ItemClassification(
            item_id=item.id,
            content_type=f"通用办公文档 ({fmt_label})",
            category="工作文档",
            suggested_zone="工作文档/待细分文档",
            confidence=0.78,
            summary=f"{item.display_name} 为桌面上的 {fmt_label} 格式文档。",
            reason="依据文档格式及提取到的文本摘要归类为工作文档。",
            tags=[fmt_label, "办公文档"],
            evidence_source=engine_label,
        )

    # 4. Images / Archives / Media / Other
    if item.kind == "image":
        if any(k in text_pool for k in ("截图", "screenshot", "wxid", "wechat", "snip", "屏幕")):
            return ItemClassification(
                item_id=item.id,
                content_type="桌面临时屏幕截图",
                category="临时与安装包",
                suggested_zone="临时归档/截图归类",
                confidence=0.88,
                summary="桌面临时保存的屏幕截图文件，建议定期归档或清理。",
                reason="图像文件命名模式符合系统截屏或即时通讯截图特征。",
                tags=["截图", "临时文件", "图片"],
                evidence_source=engine_label,
            )
        return ItemClassification(
            item_id=item.id,
            content_type="图片与视觉素材",
            category="媒体与设计",
            suggested_zone="媒体与设计/图片素材",
            confidence=0.85,
            summary=f"图片文件 {item.display_name}。",
            reason="扩展名及图片尺寸信息表明属于视觉图像资源。",
            tags=["图片", "素材"],
            evidence_source=engine_label,
        )

    if item.kind == "archive":
        return ItemClassification(
            item_id=item.id,
            content_type="压缩归档包",
            category="临时与安装包",
            suggested_zone="临时归档/压缩包整理",
            confidence=0.89,
            summary=f"压缩归档文件 {item.display_name}，建议解压归位后清理原压缩包。",
            reason="文件格式为压缩包，通常属于中转分发或待归档资源。",
            tags=["压缩包", "待整理"],
            evidence_source=engine_label,
        )

    if item.kind == "media":
        return ItemClassification(
            item_id=item.id,
            content_type="音视频媒体文件",
            category="媒体与设计",
            suggested_zone="媒体与设计/音视频库",
            confidence=0.85,
            summary=f"多媒体音视频文件 {item.display_name}。",
            reason="文件扩展名属于音频或视频媒体类型。",
            tags=["音视频", "媒体"],
            evidence_source=engine_label,
        )

    other_ext = (item.extension or Path(item.name).suffix).lower()
    if other_ext in TEMP_CLEANUP_OTHER_EXTENSIONS:
        return ItemClassification(
            item_id=item.id,
            content_type=f"临时缓存或安装镜像 ({other_ext})",
            category="临时与安装包",
            suggested_zone="临时归档/待确认清理",
            confidence=0.88,
            summary=f"桌面临时缓存或安装包文件 {item.display_name}。",
            reason=f"扩展名 {other_ext} 属于临时下载缓存或安装镜像格式。",
            tags=["临时/安装包", other_ext],
            evidence_source=engine_label,
        )

    if other_ext in EBOOK_OTHER_EXTENSIONS:
        return ItemClassification(
            item_id=item.id,
            content_type=f"电子书 / 学术文献 ({other_ext})",
            category="学习与资料",
            suggested_zone="学习与资料/电子书与文献",
            confidence=0.88,
            summary=f"学术文献或电子书文件 {item.display_name}。",
            reason=f"扩展名 {other_ext} 属于专业文献或电子书阅读格式。",
            tags=["学习资料", "电子书", other_ext],
            evidence_source=engine_label,
        )

    return ItemClassification(
        item_id=item.id,
        content_type=f"未识别特殊格式文件 ({other_ext or '无后缀'})",
        category="工作文档",
        suggested_zone="其他待确认/保留原位",
        confidence=0.60,
        summary=f"特殊扩展名桌面文件 {item.display_name}。",
        reason="扩展名未命中高置信度预设类别；安全策略禁止自动放入待清理区，默认保留原位待人工确认。",
        tags=["特殊格式", "待确认"],
        evidence_source=engine_label,
    )


def _serialize_item_for_llm(item: DesktopItem) -> dict[str, Any]:
    ins = item.inspection
    return {
        "item_id": item.id,
        "name": item.name,
        "display_name": item.display_name,
        "kind": item.kind,
        "extension": item.extension,
        "source": item.source,
        "size_bytes": item.size_bytes,
        "modified_at": item.modified_at,
        "inspection": {
            "inspector": ins.inspector_name if ins else "none",
            "title": ins.title if ins else None,
            "author": ins.author if ins else None,
            "target_path": ins.target_path if ins else None,
            "target_url": ins.target_url if ins else None,
            "app_product": ins.app_product if ins else None,
            "app_company": ins.app_company if ins else None,
            "page_count": ins.page_count if ins else None,
            "folder_stats": ins.folder_stats if ins else None,
            "clues": ins.clues[:6] if ins else [],
            "text_excerpt": (ins.text_excerpt[:900] if ins and ins.text_excerpt else ""),
        },
    }


def _build_category_summaries(
    items: list[DesktopItem],
    classifications: dict[str, ItemClassification],
) -> list[CategorySummary]:
    grouped: dict[str, list[str]] = {cat: [] for cat in CATEGORY_TAXONOMY}
    for item in items:
        cls = classifications.get(item.id)
        if not cls:
            continue
        cat = cls.category if cls.category in CATEGORY_TAXONOMY else "临时与安装包"
        grouped[cat].append(item.id)

    summaries: list[CategorySummary] = []
    for cat, meta in CATEGORY_TAXONOMY.items():
        ids = grouped.get(cat, [])
        if not ids:
            continue
        summaries.append(
            CategorySummary(
                category=cat,
                color=meta["color"],
                description=meta["description"],
                item_ids=ids,
                count=len(ids),
            )
        )
    summaries.sort(key=lambda s: s.count, reverse=True)
    return summaries


def _build_default_advice(
    items: list[DesktopItem],
    categories: list[CategorySummary],
) -> list[str]:
    advice: list[str] = []
    total = len(items)
    if total == 0:
        return ["当前扫描目录为空，无需整理。"]

    cat_map = {c.category: c.count for c in categories}
    if cat_map.get("临时与安装包", 0) > 0:
        advice.append(
            f"检测到 {cat_map['临时与安装包']} 个安装包/压缩包或临时截图，建议优先安装后删除安装包并将截图移入图片归档目录。"
        )
    if cat_map.get("工作文档", 0) + cat_map.get("财务与票据", 0) > 0:
        doc_total = cat_map.get("工作文档", 0) + cat_map.get("财务与票据", 0)
        advice.append(
            f"桌面上散落了 {doc_total} 项工作文档与财务票据，建议在文档盘建立「工作文档」与「财务票据」分级目录，桌面仅保留本周活跃文件。"
        )
    if cat_map.get("开发与项目", 0) > 0:
        advice.append(
            "代码工程文件夹建议统一迁入非桌面 Workspace 目录（如 D:\\Projects），桌面仅保留 IDE 与常用工具快捷方式。"
        )
    if cat_map.get("软件与常用工具", 0) > 0:
        advice.append(
            "建议采用「桌面左侧固定高频软件、右侧/分区盒子收纳近期项目文档」的双区视觉布局。"
        )
    advice.append("当前为第一版只读可视化模拟模式：所有分类与分区建议均不修改真实桌面上的任何文件。")
    return advice


def run_desktop_agent(
    scan_mode: Literal["custom_dir", "windows_desktop"] = "custom_dir",
    target_dir: str | Path | None = None,
    llm_config: LLMConfig | None = None,
    extract_icons: bool = False,
    on_progress: ProgressCallback | None = None,
) -> DesktopAnalysisReport:
    """
    Execute the complete read-only Desktop Organization Agent pipeline:
    1. Scan desktop targets (strictly read-only).
    2. Inspect shortcuts, folders, PDFs, Word docs, spreadsheets, etc.
    3. Classify via LLM-first Agent loop (with tool-calling) or fallback to local heuristic classifier.
    4. Aggregate category zones and produce simulated desktop report.
    """
    trace: list[AgentTraceStep] = []

    def emit(phase: str, action: str, detail: str, pct: int) -> None:
        trace.append(
            AgentTraceStep(
                step_index=len(trace) + 1,
                phase=phase,
                action=action,
                detail=detail,
                timestamp=_now_str(),
            )
        )
        if on_progress:
            on_progress(f"[{phase}] {detail}", pct)

    emit("扫描阶段", "scan_desktop", f"启动只读桌面扫描 (模式={scan_mode})", 10)
    scanned_paths, items, rows_per_col, wallpaper_data_uri = scan_desktop_rich(
        scan_mode=scan_mode,
        target_dir=target_dir,
        extract_icons=extract_icons,
    )
    emit(
        "扫描阶段",
        "scan_complete",
        f"共发现 {len(items)} 个桌面项目，扫描路径: {', '.join(scanned_paths)}",
        25,
    )

    # Step 2: Deep content inspection across every top-level desktop item
    total_items = len(items)
    for idx, item in enumerate(items):
        if on_progress and total_items > 0:
            pct = 15 + int((idx / total_items) * 20)
            on_progress(f"[内容解析阶段] 正在识别 ({idx + 1}/{total_items}): {item.display_name}", pct)
        try:
            item.inspection = inspect_desktop_item(item)
        except Exception as exc:
            item.inspection = InspectionResult(
                inspector_name="fallback_metadata",
                success=False,
                title=item.display_name,
                error=str(exc),
                clues=[f"解析跳过: {exc}"],
            )
        if total_items > 0 and (idx == 0 or (idx + 1) % max(1, total_items // 5) == 0 or idx + 1 == total_items):
            pct_done = 15 + int(((idx + 1) / total_items) * 20)
            emit(
                "内容解析阶段",
                f"inspect_{item.kind}",
                f"已解析 ({idx + 1}/{total_items}): {item.display_name} -> {item.inspection.inspector_name}",
                pct_done,
            )

    # Step 2b: Eagerly pre-scan & inspect all desktop folders (up to depth 3) so clicking opens instantly
    max_folder_depth = 3
    max_items_per_folder = 80
    max_total_inner_items = 800
    pre_scanned_folders: list[tuple[str, Path, str, list[DesktopItem], bool]] = []
    seen_folder_keys: set[str] = set()
    folder_queue: deque[tuple[Path, str, int]] = deque()
    for it in items:
        if it.is_dir:
            folder_queue.append((Path(it.path), it.display_name, 1))

    total_inner_collected = 0
    while folder_queue and total_inner_collected < max_total_inner_items:
        f_path, f_name, depth = folder_queue.popleft()
        if f_path.name.lower() in SKIP_HEAVY_DIRS:
            continue
        try:
            resolved_f = f_path.resolve()
        except OSError:
            continue
        f_key = str(resolved_f).lower()
        if f_key in seen_folder_keys or not resolved_f.exists() or not resolved_f.is_dir():
            continue
        seen_folder_keys.add(f_key)

        if on_progress:
            pct = 35 + min(22, int((len(pre_scanned_folders) / max(1, len(pre_scanned_folders) + len(folder_queue))) * 22))
            on_progress(f"[文件夹预识别] 正在扫描文件夹「{f_name}」内部文件...", pct)

        try:
            _, sub_items, _, _ = scan_desktop_rich(
                scan_mode="custom_dir",
                target_dir=resolved_f,
                extract_icons=extract_icons,
                max_entries=max_items_per_folder + 1,
            )
        except Exception:
            continue

        truncated_sub = len(sub_items) > max_items_per_folder
        sub_items = sub_items[:max_items_per_folder]

        for sub in sub_items:
            try:
                sub.inspection = inspect_desktop_item(sub)
            except Exception as exc:
                sub.inspection = InspectionResult(
                    inspector_name="fallback_metadata",
                    success=False,
                    title=sub.display_name,
                    error=str(exc),
                    clues=[f"解析跳过: {exc}"],
                )
            if sub.is_dir and depth < max_folder_depth and sub.name.lower() not in SKIP_HEAVY_DIRS:
                folder_queue.append((Path(sub.path), sub.display_name, depth + 1))

        total_inner_collected += len(sub_items)
        pre_scanned_folders.append((f_key, resolved_f, f_name, sub_items, truncated_sub))

    if pre_scanned_folders:
        emit(
            "文件夹预识别",
            "preanalyze_folders",
            f"已预扫描 {len(pre_scanned_folders)} 个文件夹，共提取 {total_inner_collected} 个内部文件特征",
            58,
        )

    # Step 3: LLM-first Agentic reasoning & categorization
    cfg = llm_config or load_llm_config()
    llm = UnifiedLLMClient(cfg)
    item_by_id = {item.id: item for item in items}

    classifications: dict[str, ItemClassification] = {}
    llm_advice: list[str] = []
    engine_mode = "local_fallback"
    active_provider: str | None = None
    active_model: str | None = None
    fallback_reason: str | None = None

    def tool_executor(tool_name: str, args: dict[str, Any]) -> str:
        if tool_name != "inspect_item_deeply":
            return json.dumps({"error": f"未知工具: {tool_name}"}, ensure_ascii=False)
        target_id = str(args.get("item_id", ""))
        target_item = item_by_id.get(target_id)
        if not target_item:
            return json.dumps({"error": f"未找到 item_id={target_id}"}, ensure_ascii=False)

        emit("Agent 工具调用", "inspect_item_deeply", f"大模型主动请求深度核查: {target_item.display_name}", 75)
        if target_item.kind == "folder":
            deep = inspect_folder(Path(target_item.path), max_depth=4, max_entries=500)
        else:
            deep = target_item.inspection or inspect_desktop_item(target_item)
        return json.dumps(
            {
                "item_id": target_item.id,
                "name": target_item.name,
                "clues": deep.clues,
                "folder_stats": deep.folder_stats,
                "full_excerpt": deep.text_excerpt,
            },
            ensure_ascii=False,
        )

    if items and llm.is_available:
        active_provider = llm.provider
        active_model = llm.model
        emit(
            "大模型推理阶段",
            "llm_agent_invoke",
            f"调用 {llm.provider} ({llm.model}) 执行 Agent 语义识别与分类规划...",
            68,
        )
        try:
            batch_size = 20
            for start in range(0, len(items), batch_size):
                batch = items[start : start + batch_size]
                payload = [_serialize_item_for_llm(it) for it in batch]
                user_prompt = (
                    "请分析以下桌面项目（共 "
                    f"{len(batch)} 项），识别每项的内容类型和建议分类，返回严格 JSON：\n"
                    + json.dumps(payload, ensure_ascii=False, indent=2)
                )
                result_json = llm.run_agent_json_task(
                    system_prompt=AGENT_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    tools_schema=AGENT_TOOLS_SCHEMA,
                    tool_executor=tool_executor,
                    max_tool_rounds=2,
                )
                for raw_item in result_json.get("items", []):
                    try:
                        iid = str(raw_item.get("item_id", ""))
                        if iid not in item_by_id:
                            continue
                        cat = str(raw_item.get("category", "工作文档")).strip()
                        if cat not in CATEGORY_TAXONOMY:
                            cat = "工作文档"
                        cls = ItemClassification(
                            item_id=iid,
                            content_type=str(raw_item.get("content_type") or "桌面项目"),
                            category=cat,
                            suggested_zone=str(raw_item.get("suggested_zone") or f"{cat}/推荐区"),
                            confidence=float(raw_item.get("confidence", 0.88)),
                            summary=str(raw_item.get("summary") or ""),
                            reason=str(raw_item.get("reason") or ""),
                            tags=[str(t) for t in (raw_item.get("tags") or [])[:5]],
                            evidence_source=f"大模型推理 ({llm.provider}/{llm.model}) + 内容解析",
                        )
                        classifications[iid] = _enforce_code_classification_guardrail(item_by_id[iid], cls)
                    except Exception:
                        continue
                for adv in result_json.get("organization_advice", []) or []:
                    adv_str = str(adv).strip()
                    if adv_str and adv_str not in llm_advice:
                        llm_advice.append(adv_str)

            engine_mode = "llm_agent"
            emit(
                "大模型推理阶段",
                "llm_agent_done",
                f"大模型成功完成 {len(classifications)}/{len(items)} 项内容识别与分类。",
                90,
            )
        except Exception as exc:
            fallback_reason = str(exc)
            engine_mode = "local_fallback"
            emit(
                "大模型降级阶段",
                "llm_fallback",
                f"大模型调用失败，已自动降级为本地深度规则引擎: {fallback_reason}",
                85,
            )
    elif items:
        if cfg.provider == "local":
            fallback_reason = "当前配置为纯本地模式 (LLM_PROVIDER=local)"
        else:
            fallback_reason = "未配置 OpenAI / DeepSeek / Gemini API Key，使用本地内容解析兜底分类"
        emit("本地识别阶段", "local_classifier", fallback_reason, 80)

    # Fill any unclassified items (when in fallback mode or partial LLM response)
    for item in items:
        if item.id not in classifications:
            classifications[item.id] = _classify_item_locally(item)

    # Step 3b: Classify all pre-scanned folder children (batched LLM for documents/subfolders + instant local for media)
    inner_classifications: dict[str, ItemClassification] = {}
    inner_llm_pool: list[DesktopItem] = []
    seen_inner_ids: set[str] = set()
    for _, _, _, sub_items, _ in pre_scanned_folders:
        for sub in sub_items:
            if sub.id not in seen_inner_ids and sub.kind not in {"image", "media", "archive"}:
                seen_inner_ids.add(sub.id)
                inner_llm_pool.append(sub)

    inner_item_by_id = {it.id: it for it in inner_llm_pool}
    inner_engine_mode = "local_fallback"
    if inner_llm_pool and llm.is_available and fallback_reason is None:
        try:
            batch_size = 25
            total_batches = max(1, (len(inner_llm_pool) + batch_size - 1) // batch_size)
            for b_idx, start in enumerate(range(0, len(inner_llm_pool), batch_size)):
                batch = inner_llm_pool[start : start + batch_size]
                if on_progress:
                    pct = 90 + int(((b_idx + 1) / total_batches) * 8)
                    on_progress(f"[大模型推理阶段] 正在批量识别文件夹内部文档 ({b_idx + 1}/{total_batches})...", pct)
                payload = [_serialize_item_for_llm(it) for it in batch]
                user_prompt = (
                    f"以下项目来自桌面各个文件夹内部（共 {len(batch)} 项），"
                    "同一个文件夹内可能混有不同用途的 PDF/文档，请分别精准识别每项内容类型与建议分类，返回严格 JSON：\n"
                    + json.dumps(payload, ensure_ascii=False, indent=2)
                )
                result_json = llm.run_agent_json_task(
                    system_prompt=AGENT_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    tools_schema=None,
                    tool_executor=None,
                    max_tool_rounds=0,
                )
                for raw_item in result_json.get("items", []):
                    iid = str(raw_item.get("item_id", ""))
                    if iid not in inner_item_by_id:
                        continue
                    cat = str(raw_item.get("category", "工作文档")).strip()
                    if cat not in CATEGORY_TAXONOMY:
                        cat = "工作文档"
                    inner_cls = ItemClassification(
                        item_id=iid,
                        content_type=str(raw_item.get("content_type") or "文件"),
                        category=cat,
                        suggested_zone=str(raw_item.get("suggested_zone") or f"{cat}/推荐区"),
                        confidence=float(raw_item.get("confidence", 0.88)),
                        summary=str(raw_item.get("summary") or ""),
                        reason=str(raw_item.get("reason") or ""),
                        tags=[str(t) for t in (raw_item.get("tags") or [])[:5]],
                        evidence_source=f"大模型推理 ({llm.provider}/{llm.model})",
                    )
                    inner_classifications[iid] = _enforce_code_classification_guardrail(inner_item_by_id[iid], inner_cls)
            inner_engine_mode = "llm_agent"
            emit(
                "文件夹预识别",
                "llm_inner_done",
                f"已完成所有文件夹内部 {len(inner_classifications)} 个文档的大模型分类",
                98,
            )
        except Exception as exc:
            emit(
                "文件夹预识别",
                "llm_inner_fallback",
                f"文件夹内部批量推理降级至本地解析: {exc}",
                96,
            )

    # Build complete DesktopAnalysisReport dict for every pre-scanned folder
    folder_reports: dict[str, Any] = {}
    for f_key, resolved_f, f_name, sub_items, truncated_sub in pre_scanned_folders:
        sub_cls_map: dict[str, ItemClassification] = {}
        for sub in sub_items:
            sub_cls_map[sub.id] = inner_classifications.get(sub.id) or _classify_item_locally(sub)

        sub_cats = _build_category_summaries(sub_items, sub_cls_map)
        sub_advice = [
            f"文件夹「{f_name}」内部共识别 {len(sub_items)} 项，涵盖 {len(sub_cats)} 类"
            + ("（目录较大已截取前80项）" if truncated_sub else "")
            + "。"
        ]
        if len(sub_cats) >= 2:
            sub_advice.append("同一文件夹内混有多种类型文件，建议按上方识别结果拆分归档。")

        sub_report = DesktopAnalysisReport(
            report_id=f"dir_{uuid.uuid4().hex[:10]}",
            generated_at=_now_str(),
            read_only=True,
            scan_mode="folder_drilldown",
            scanned_paths=[str(resolved_f)],
            current_folder_path=str(resolved_f),
            rows_per_col=8,
            engine_mode=inner_engine_mode if any(sub.id in inner_classifications for sub in sub_items) else (
                "fast_media_local" if sub_items and all(s.kind in {"image", "media", "archive"} for s in sub_items) else "local_fallback"
            ),
            llm_provider=active_provider if any(sub.id in inner_classifications for sub in sub_items) else None,
            llm_model=active_model if any(sub.id in inner_classifications for sub in sub_items) else None,
            fallback_reason=fallback_reason,
            total_items=len(sub_items),
            items=sub_items,
            classifications=sub_cls_map,
            categories=sub_cats,
            organization_advice=sub_advice,
            agent_trace=[
                AgentTraceStep(
                    step_index=1,
                    phase="文件夹预识别",
                    action="preanalyze_folder",
                    detail=f"已在初始扫描阶段提前识别文件夹 {resolved_f} 内部 {len(sub_items)} 个项目",
                    timestamp=_now_str(),
                )
            ],
        )
        folder_reports[f_key] = sub_report.model_dump()

    # Enrich top-level folder summaries with exact pre-analyzed inner category breakdown
    for item in items:
        if item.is_dir:
            f_key = str(Path(item.path).resolve()).lower()
            sub_rep = folder_reports.get(f_key)
            if sub_rep and sub_rep.get("total_items", 0) > 0:
                sub_cats = sub_rep.get("categories", [])
                breakdown = "、".join(f"{c['category']}({c['count']})" for c in sub_cats[:4])
                if len(sub_cats) >= 2:
                    classifications[item.id].content_type = f"混合文件夹（含 {len(sub_cats)} 类）"
                    classifications[item.id].summary = (
                        f"已全部预识别内含 {sub_rep['total_items']} 项：{breakdown}。双击可直接查看每项文件分类。"
                    )
                elif sub_cats:
                    classifications[item.id].summary = (
                        f"已预识别内含 {sub_rep['total_items']} 项（{breakdown}）。双击可直接浏览内部文件。"
                    )

    categories = _build_category_summaries(items, classifications)
    advice = llm_advice if llm_advice else _build_default_advice(items, categories)

    emit("汇总阶段", "build_report", f"已全部识别完成（含 {len(folder_reports)} 个文件夹内部），共 {len(categories)} 个建议分区", 100)

    return DesktopAnalysisReport(
        report_id=f"rep_{uuid.uuid4().hex[:10]}",
        generated_at=_now_str(),
        read_only=True,
        scan_mode=scan_mode,
        scanned_paths=scanned_paths,
        current_folder_path=str(Path(target_dir).resolve()) if scan_mode == "custom_dir" and target_dir else None,
        rows_per_col=rows_per_col,
        wallpaper_data_uri=wallpaper_data_uri,
        engine_mode=engine_mode,
        llm_provider=active_provider,
        llm_model=active_model,
        fallback_reason=fallback_reason,
        total_items=len(items),
        items=items,
        classifications=classifications,
        categories=categories,
        folder_reports=folder_reports,
        organization_advice=advice,
        agent_trace=trace,
    )


def analyze_folder_contents(
    folder_path: str | Path,
    llm_config: LLMConfig | None = None,
    extract_icons: bool = False,
    max_items: int = 80,
) -> DesktopAnalysisReport:
    """Inspect and classify files directly inside an opened folder (bounded & fast on media folders)."""
    target = Path(folder_path).resolve()
    if not target.exists() or not target.is_dir():
        raise FileNotFoundError(f"文件夹不存在: {target}")

    scanned_paths, items, _, _ = scan_desktop_rich(
        scan_mode="custom_dir",
        target_dir=target,
        extract_icons=extract_icons,
        max_entries=max_items + 1,
    )
    truncated = len(items) > max_items
    items = items[:max_items]

    for item in items:
        try:
            item.inspection = inspect_desktop_item(item)
        except Exception as exc:
            from desktop_agent.models import InspectionResult

            item.inspection = InspectionResult(
                inspector_name="fallback_metadata",
                success=False,
                title=item.display_name,
                error=str(exc),
                clues=[f"解析跳过: {exc}"],
            )

    cfg = llm_config or load_llm_config()
    llm = UnifiedLLMClient(cfg)
    classifications: dict[str, ItemClassification] = {}
    engine_mode = "local_fallback"
    active_provider: str | None = None
    active_model: str | None = None
    fallback_reason: str | None = None

    # Pre-classify homogeneous image/media/archive files fast; send documents/folders/unknowns to LLM
    llm_candidates = [it for it in items if it.kind not in {"image", "media", "archive"}]
    item_by_id = {item.id: item for item in llm_candidates}

    if llm_candidates and llm.is_available:
        active_provider = llm.provider
        active_model = llm.model
        try:
            for start in range(0, len(llm_candidates), 20):
                batch = llm_candidates[start : start + 20]
                payload = [_serialize_item_for_llm(it) for it in batch]
                user_prompt = (
                    f"以下项目来自桌面文件夹「{target.name}」内部（共 {len(batch)} 项），"
                    "同一个文件夹内可能混有不同用途的 PDF/文档，请分别精准识别每项内容类型与建议分类，返回严格 JSON：\n"
                    + json.dumps(payload, ensure_ascii=False, indent=2)
                )
                result_json = llm.run_agent_json_task(
                    system_prompt=AGENT_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    tools_schema=None,
                    tool_executor=None,
                    max_tool_rounds=0,
                )
                for raw_item in result_json.get("items", []):
                    iid = str(raw_item.get("item_id", ""))
                    if iid not in item_by_id:
                        continue
                    cat = str(raw_item.get("category", "工作文档")).strip()
                    if cat not in CATEGORY_TAXONOMY:
                        cat = "工作文档"
                    sub_cls = ItemClassification(
                        item_id=iid,
                        content_type=str(raw_item.get("content_type") or "文件"),
                        category=cat,
                        suggested_zone=str(raw_item.get("suggested_zone") or f"{cat}/推荐区"),
                        confidence=float(raw_item.get("confidence", 0.88)),
                        summary=str(raw_item.get("summary") or ""),
                        reason=str(raw_item.get("reason") or ""),
                        tags=[str(t) for t in (raw_item.get("tags") or [])[:5]],
                        evidence_source=f"大模型推理 ({llm.provider}/{llm.model})",
                    )
                    classifications[iid] = _enforce_code_classification_guardrail(item_by_id[iid], sub_cls)
            engine_mode = "llm_agent"
        except Exception as exc:
            fallback_reason = str(exc)
            engine_mode = "local_fallback"
    elif items and not llm_candidates:
        engine_mode = "fast_media_local"
    elif items:
        fallback_reason = "使用本地深度解析识别文件夹内每项文件"

    for item in items:
        if item.id not in classifications:
            classifications[item.id] = _classify_item_locally(item)

    categories = _build_category_summaries(items, classifications)
    advice = [f"文件夹「{target.name}」内部包含 {len(categories)} 类文件（展示 {len(items)} 项{'，目录较大已截取前80项' if truncated else ''}）。"]
    if len(categories) >= 2:
        advice.append("检测到同一文件夹内混放了不同类别的文档，建议按上方各文件识别出的分类拆开整理。")

    return DesktopAnalysisReport(
        report_id=f"dir_{uuid.uuid4().hex[:10]}",
        generated_at=_now_str(),
        read_only=True,
        scan_mode="folder_drilldown",
        scanned_paths=scanned_paths,
        current_folder_path=str(target),
        rows_per_col=8,
        engine_mode=engine_mode,
        llm_provider=active_provider,
        llm_model=active_model,
        fallback_reason=fallback_reason,
        total_items=len(items),
        items=items,
        classifications=classifications,
        categories=categories,
        organization_advice=advice,
        agent_trace=[
            AgentTraceStep(
                step_index=1,
                phase="文件夹展开",
                action="open_folder",
                detail=f"只读展开文件夹 {target}，逐项识别内部 {len(items)} 个子项目",
                timestamp=_now_str(),
            )
        ],
    )
