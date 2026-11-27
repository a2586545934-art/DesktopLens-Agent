"""Core Pydantic data models for scanned desktop items and agent classification."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


ItemKind = Literal[
    "software_shortcut",
    "web_shortcut",
    "executable",
    "folder",
    "pdf",
    "word",
    "spreadsheet",
    "presentation",
    "image",
    "archive",
    "text_code",
    "media",
    "system_shell",
    "uwp_app",
    "other",
]


class DesktopPosition(BaseModel):
    """Grid and pixel position on the simulated desktop."""

    col: int = 0
    row: int = 0
    x: int | None = None
    y: int | None = None
    from_windows_layout: bool = False


class InspectionResult(BaseModel):
    """Deep inspection payload produced by shortcut/document/folder inspectors."""

    inspector_name: str
    success: bool = True
    title: str | None = None
    author: str | None = None
    target_path: str | None = None
    target_args: str | None = None
    target_url: str | None = None
    app_company: str | None = None
    app_product: str | None = None
    app_description: str | None = None
    page_count: int | None = None
    word_count: int | None = None
    folder_stats: dict[str, Any] = Field(default_factory=dict)
    text_excerpt: str = ""
    clues: list[str] = Field(default_factory=list)
    error: str | None = None


class DesktopItem(BaseModel):
    """Represents a single item discovered on a Windows Desktop or target directory."""

    id: str
    name: str
    display_name: str
    path: str
    source: Literal["user_desktop", "public_desktop", "custom_dir"] = "custom_dir"
    extension: str = ""
    is_dir: bool = False
    is_hidden: bool = False
    kind: ItemKind = "other"
    size_bytes: int = 0
    modified_at: str = ""
    created_at: str = ""
    icon_data_uri: str | None = None
    position: DesktopPosition = Field(default_factory=DesktopPosition)
    inspection: InspectionResult | None = None


class ItemClassification(BaseModel):
    """Agent classification output for a single desktop item."""

    item_id: str
    content_type: str = Field(
        description="Specific recognized content type, e.g. '合同协议 (PDF)' or '开发工具 (IDE)'"
    )
    category: str = Field(
        description="Suggested macro organization category, e.g. '工作文档' or '软件与常用工具'"
    )
    suggested_zone: str = Field(
        description="Suggested virtual folder or desktop area, e.g. '工作文档/合同与法务'"
    )
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)
    summary: str = Field(description="1-2 sentence summary of what this item is")
    reason: str = Field(description="Reasoning citing concrete clues from filename/content/metadata")
    tags: list[str] = Field(default_factory=list)
    evidence_source: str = Field(default="本地深度解析")


class CategorySummary(BaseModel):
    """Summary group for suggested desktop organization zones."""

    category: str
    color: str
    description: str
    item_ids: list[str] = Field(default_factory=list)
    count: int = 0


class AgentTraceStep(BaseModel):
    """A single transparent trace entry showing what the Agent did."""

    step_index: int
    phase: str
    action: str
    detail: str
    timestamp: str


class DesktopAnalysisReport(BaseModel):
    """Complete read-only analysis report returned to the UI and exporter."""

    report_id: str
    generated_at: str
    read_only: bool = True
    scan_mode: str
    scanned_paths: list[str]
    current_folder_path: str | None = None
    rows_per_col: int = 8
    wallpaper_data_uri: str | None = None
    engine_mode: str
    llm_provider: str | None = None
    llm_model: str | None = None
    fallback_reason: str | None = None
    total_items: int
    items: list[DesktopItem]
    classifications: dict[str, ItemClassification]
    categories: list[CategorySummary]
    folder_reports: dict[str, Any] = Field(default_factory=dict)
    organization_advice: list[str] = Field(default_factory=list)
    agent_trace: list[AgentTraceStep] = Field(default_factory=list)


PlanAction = Literal["keep", "move", "move_folder", "split_folder", "quarantine"]
RiskLevel = Literal["safe", "review", "locked"]


class PlanOperation(BaseModel):
    """A single planned desktop organization action generated during Dry-Run."""

    op_id: str
    item_id: str
    display_name: str
    name: str
    kind: ItemKind
    is_dir: bool = False
    action: PlanAction = "keep"
    selected: bool = True
    locked: bool = False
    lock_reason: str | None = None
    risk_level: RiskLevel = "safe"
    category: str
    content_type: str
    src_path: str
    dst_path: str | None = None
    conflict_resolved: bool = False
    reason: str = ""
    size_bytes: int = 0
    child_ops: list[dict[str, Any]] = Field(default_factory=list)


class OrganizationPlan(BaseModel):
    """Validated Dry-Run organization plan (AI proposes; validator sanitizes; user confirms)."""

    plan_id: str
    report_id: str
    created_at: str
    archive_root: str
    zero_delete_guarantee: bool = True
    operations: list[PlanOperation] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class ManifestEntry(BaseModel):
    """Immutable pre/post-execution file fingerprint for conservation verification."""

    path: str
    is_dir: bool = False
    size_bytes: int = 0
    mtime_ns: int = 0
    sha256: str | None = None


class TransactionEntry(BaseModel):
    """Single atomic WAL step recorded before and after moving an item."""

    op_id: str
    action: str
    display_name: str
    category: str = ""
    content_type: str = ""
    src_path: str
    dst_path: str
    status: Literal["pending", "committed", "kept", "skipped", "failed", "rolled_back"] = "pending"
    size_bytes: int = 0
    sha256: str | None = None
    error: str | None = None


class TransactionRecord(BaseModel):
    """Persistent Write-Ahead Log enabling conservation verification and 1-click full rollback."""

    tx_id: str
    plan_id: str
    created_at: str
    finished_at: str = ""
    archive_root: str
    status: Literal["running", "completed", "partial", "rolled_back", "failed"] = "running"
    entries: list[TransactionEntry] = Field(default_factory=list)
    empty_dirs_moved: list[dict[str, str]] = Field(default_factory=list)
    created_partition_dirs: list[str] = Field(default_factory=list)
    guide_md_path: str | None = None
    manifest_before: list[ManifestEntry] = Field(default_factory=list)
    manifest_after: list[ManifestEntry] = Field(default_factory=list)
    conservation_ok: bool = False
    conservation_report: dict[str, Any] = Field(default_factory=dict)
    rollback_note: str | None = None
