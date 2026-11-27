/* DesktopLens Agent v2 — Simulated Desktop + Safe Dry-Run Plan + Conservation & Rollback UI */

(function () {
  "use strict";

  const CATEGORY_COLORS = {
    "软件与常用工具": "#3B82F6",
    "代码文件": "#0EA5E9",
    "开发与项目": "#8B5CF6",
    "工作文档": "#06B6D4",
    "学习与资料": "#F59E0B",
    "财务与票据": "#10B981",
    "媒体与设计": "#EC4899",
    "生活与娱乐": "#6366F1",
    "临时与安装包": "#F97316",
  };

  const CATEGORY_OPTIONS = Object.keys(CATEGORY_COLORS);
  const ACTION_LABELS = {
    keep: "保留原位",
    move: "安全移入分类",
    move_folder: "整目录迁入",
    split_folder: "拆分内部文件",
    quarantine: "移入待确认区",
  };
  const ACTION_BADGES = {
    keep: "保留",
    move: "归档",
    move_folder: "整移",
    split_folder: "拆分",
    quarantine: "暂存",
  };

  const THEMES = ["theme-graphite", "theme-ink", "theme-daylight"];
  let themeIndex = 0;
  let useRealWallpaper = true;

  let rootReport = null;
  let currentPlan = null;
  let latestTx = null;
  let transactions = [];
  let actionOverrides = {};
  let categoryOverrides = {};
  let navigationStack = [];
  let selectedItemId = null;
  let activeCategory = "ALL";
  let searchQuery = "";
  let defaultArchiveRoot = "";
  const isStandalone = Boolean(window.__STANDALONE_REPORT__);
  const standaloneFolders = window.__STANDALONE_FOLDERS__ || {};

  // DOM refs
  const scanModeSelect = document.getElementById("scanModeSelect");
  const customPathGroup = document.getElementById("customPathGroup");
  const customPathInput = document.getElementById("customPathInput");
  const btnScan = document.getElementById("btnScan");
  const btnBuildPlan = document.getElementById("btnBuildPlan");
  const btnExportHtml = document.getElementById("btnExportHtml");
  const btnConfig = document.getElementById("btnConfig");
  const engineStatusPill = document.getElementById("engineStatusPill");
  const searchInput = document.getElementById("searchInput");
  const chkShowBadges = document.getElementById("chkShowBadges");
  const statEngine = document.getElementById("statEngine");
  const statCount = document.getElementById("statCount");
  const btnToggleTheme = document.getElementById("btnToggleTheme");

  const progressBanner = document.getElementById("progressBanner");
  const progressText = document.getElementById("progressText");
  const progressFill = document.getElementById("progressFill");
  const fallbackBanner = document.getElementById("fallbackBanner");

  const desktopStage = document.getElementById("desktopStage");
  const folderNav = document.getElementById("folderNav");
  const btnFolderBack = document.getElementById("btnFolderBack");
  const folderBreadcrumbs = document.getElementById("folderBreadcrumbs");
  const folderNavHint = document.getElementById("folderNavHint");
  const desktopEmpty = document.getElementById("desktopEmpty");
  const desktopGrid = document.getElementById("desktopGrid");

  const planTabBadge = document.getElementById("planTabBadge");
  const txTabBadge = document.getElementById("txTabBadge");
  const planArchiveRoot = document.getElementById("planArchiveRoot");
  const btnRefreshPlan = document.getElementById("btnRefreshPlan");
  const btnExecutePlan = document.getElementById("btnExecutePlan");
  const conservationBanner = document.getElementById("conservationBanner");
  const conservationInfo = document.getElementById("conservationInfo");
  const btnQuickRollback = document.getElementById("btnQuickRollback");
  const planEmpty = document.getElementById("planEmpty");
  const planTableWrap = document.getElementById("planTableWrap");
  const planTbody = document.getElementById("planTbody");
  const chkSelectAllOps = document.getElementById("chkSelectAllOps");

  const zonesGrid = document.getElementById("zonesGrid");
  const zonesAdviceInline = document.getElementById("zonesAdviceInline");
  const txList = document.getElementById("txList");
  const btnRefreshTx = document.getElementById("btnRefreshTx");
  const inventoryTbody = document.getElementById("inventoryTbody");
  const tableCountHint = document.getElementById("tableCountHint");

  const drawerEmpty = document.getElementById("drawerEmpty");
  const drawerContent = document.getElementById("drawerContent");
  const categoryFilters = document.getElementById("categoryFilters");
  const taskbarScanInfo = document.getElementById("taskbarScanInfo");
  const toastStack = document.getElementById("toastStack");

  const confirmModal = document.getElementById("confirmExecuteModal");
  const confirmSummary = document.getElementById("confirmSummary");
  const btnCloseConfirm = document.getElementById("btnCloseConfirm");
  const btnCancelConfirm = document.getElementById("btnCancelConfirm");
  const btnConfirmExecute = document.getElementById("btnConfirmExecute");

  const configModal = document.getElementById("configModal");
  const btnCloseConfig = document.getElementById("btnCloseConfig");
  const btnCancelConfig = document.getElementById("btnCancelConfig");
  const configForm = document.getElementById("configForm");
  const configMsg = document.getElementById("configMsg");

  function toast(msg, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    toastStack.appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  function setWorkflowStep(stepNum) {
    document.querySelectorAll(".wf-step").forEach((el) => {
      const n = Number(el.dataset.step);
      el.classList.toggle("active", n === stepNum);
      el.classList.toggle("done", n < stepNum);
    });
  }

  function switchTab(viewName) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === viewName));
    document.getElementById("viewDesktop").classList.toggle("active", viewName === "desktop");
    document.getElementById("viewPlan").classList.toggle("active", viewName === "plan");
    document.getElementById("viewZones").classList.toggle("active", viewName === "zones");
    document.getElementById("viewHistory").classList.toggle("active", viewName === "history");
  }

  function getActiveReport() {
    if (navigationStack.length > 0) {
      return navigationStack[navigationStack.length - 1].report;
    }
    return rootReport;
  }

  function escHtml(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function getCategoryColor(cat) {
    return CATEGORY_COLORS[cat] || "#64748B";
  }

  function getSvgIcon(kind) {
    const shortcutArrow = `<rect x="2" y="29" width="13" height="13" rx="2" fill="#FFFFFF" stroke="#94A3B8" stroke-width="1"/><path d="M5 39l6-6m0 0H6m5 0v5" stroke="#2563EB" stroke-width="2" fill="none" stroke-linecap="round"/>`;
    const icons = {
      folder: `<svg viewBox="0 0 48 48" width="42" height="42"><path fill="#F59E0B" d="M5 12c0-2.2 1.8-4 4-4h10l4 4h16c2.2 0 4 1.8 4 4v21c0 2.2-1.8 4-4 4H9c-2.2 0-4-1.8-4-4V12z"/><path fill="#FDE047" d="M5 16h38v21c0 2.2-1.8 4-4 4H9c-2.2 0-4-1.8-4-4V16z"/></svg>`,
      pdf: `<svg viewBox="0 0 48 48" width="42" height="42"><path fill="#DC2626" d="M10 6h20l10 10v24c0 2.2-1.8 4-4 4H10c-2.2 0-4-1.8-4-4V10c0-2.2 1.8-4 4-4z"/><path fill="#FCA5A5" d="M30 6v10h10z"/><text x="23" y="34" text-anchor="middle" fill="#fff" font-size="11" font-weight="700" font-family="sans-serif">PDF</text></svg>`,
      word: `<svg viewBox="0 0 48 48" width="42" height="42"><path fill="#2563EB" d="M10 6h20l10 10v24c0 2.2-1.8 4-4 4H10c-2.2 0-4-1.8-4-4V10c0-2.2 1.8-4 4-4z"/><path fill="#93C5FD" d="M30 6v10h10z"/><text x="23" y="34" text-anchor="middle" fill="#fff" font-size="12" font-weight="700" font-family="sans-serif">W</text></svg>`,
      spreadsheet: `<svg viewBox="0 0 48 48" width="42" height="42"><path fill="#059669" d="M10 6h20l10 10v24c0 2.2-1.8 4-4 4H10c-2.2 0-4-1.8-4-4V10c0-2.2 1.8-4 4-4z"/><path fill="#6EE7B7" d="M30 6v10h10z"/><text x="23" y="34" text-anchor="middle" fill="#fff" font-size="12" font-weight="700" font-family="sans-serif">X</text></svg>`,
      presentation: `<svg viewBox="0 0 48 48" width="42" height="42"><path fill="#EA580C" d="M10 6h20l10 10v24c0 2.2-1.8 4-4 4H10c-2.2 0-4-1.8-4-4V10c0-2.2 1.8-4 4-4z"/><path fill="#FDBA74" d="M30 6v10h10z"/><text x="23" y="34" text-anchor="middle" fill="#fff" font-size="12" font-weight="700" font-family="sans-serif">P</text></svg>`,
      software_shortcut: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="7" y="6" width="35" height="35" rx="9" fill="#2563EB"/><path fill="#fff" d="M16 16h17v4H16zm0 7h11v4H16z" opacity="0.92"/>${shortcutArrow}</svg>`,
      web_shortcut: `<svg viewBox="0 0 48 48" width="42" height="42"><circle cx="25" cy="23" r="16" fill="#0EA5E9"/><ellipse cx="25" cy="23" rx="7" ry="16" fill="none" stroke="#E0F2FE" stroke-width="2"/><path d="M9 23h32M12 15h26M12 31h26" stroke="#E0F2FE" stroke-width="2" fill="none"/>${shortcutArrow}</svg>`,
      executable: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="7" y="8" width="34" height="32" rx="7" fill="#6366F1"/><path fill="#E0E7FF" d="M14 15h20v4H14zm4 9h12l-6 9z"/></svg>`,
      image: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="6" y="9" width="36" height="30" rx="5" fill="#EC4899"/><circle cx="17" cy="19" r="3.5" fill="#FDE68A"/><path fill="#FDF2F8" d="M10 35l9-10 6 6 5-5 8 9z"/></svg>`,
      archive: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="8" y="8" width="32" height="32" rx="6" fill="#D97706"/><path fill="#FEF3C7" d="M21 8h6v20h-6z"/><rect x="19" y="24" width="10" height="7" rx="2" fill="#FFFBEB"/></svg>`,
      text_code: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="8" y="6" width="32" height="36" rx="5" fill="#475569"/><path stroke="#38BDF8" stroke-width="2.5" fill="none" stroke-linecap="round" d="M18 20l-4 4 4 4M30 20l4 4-4 4M26 18l-4 12"/></svg>`,
      media: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="6" y="9" width="36" height="30" rx="6" fill="#8B5CF6"/><path fill="#fff" d="M20 17l13 7-13 7z"/></svg>`,
      system_shell: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="11" y="13" width="26" height="29" rx="4" fill="#CBD5E1"/><rect x="9" y="9" width="30" height="6" rx="2" fill="#94A3B8"/><path d="M18 22l4 5-4 5m12-10l-4 5 4 5" stroke="#2563EB" stroke-width="2.5" fill="none" stroke-linecap="round"/></svg>`,
      uwp_app: `<svg viewBox="0 0 48 48" width="42" height="42"><rect x="7" y="6" width="35" height="35" rx="9" fill="#10B981"/><path d="M19 16a6 6 0 0 1 12 0" stroke="#fff" stroke-width="2.5" fill="none"/>${shortcutArrow}</svg>`,
    };
    return icons[kind] || `<svg viewBox="0 0 48 48" width="42" height="42"><path fill="#64748B" d="M10 6h20l10 10v24c0 2.2-1.8 4-4 4H10c-2.2 0-4-1.8-4-4V10c0-2.2 1.8-4 4-4z"/></svg>`;
  }

  function renderIconHtml(item) {
    return item.icon_data_uri ? `<img src="${item.icon_data_uri}" alt="" />` : getSvgIcon(item.kind);
  }

  function itemMatchesFilter(item, cls) {
    if (!searchQuery) return true;
    const hay = [item.name, item.display_name, cls?.content_type, cls?.category, cls?.summary].join(" ").toLowerCase();
    return hay.includes(searchQuery);
  }

  function shortenTypeLabel(contentType, kind) {
    if (!contentType) return kind;
    return contentType.replace(/（.*?）/g, "").replace(/\(.*?\)/g, "").trim().slice(0, 10);
  }

  async function openFolder(item) {
    if (!item || !item.is_dir) return;
    const key = item.path.toLowerCase();
    const preloadedMap = rootReport?.folder_reports || {};
    const preloaded = preloadedMap[key] || preloadedMap[item.path] || standaloneFolders[key] || standaloneFolders[item.path];

    if (preloaded) {
      navigationStack.push({ title: item.display_name, path: item.path, report: preloaded });
      activeCategory = "ALL";
      selectedItemId = preloaded.items?.[0]?.id || null;
      renderAll();
      return;
    }

    if (isStandalone) {
      toast("离线导出包中未包含此深层文件夹", "error");
      return;
    }

    progressBanner.classList.remove("hidden");
    progressText.textContent = `正在展开文件夹「${item.display_name}」...`;
    progressFill.style.width = "55%";

    try {
      const resp = await fetch("/api/folder/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: item.path, extract_icons: rootReport?.scan_mode === "windows_desktop" }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "无法打开文件夹");

      if (rootReport) {
        rootReport.folder_reports = rootReport.folder_reports || {};
        rootReport.folder_reports[key] = data.report;
      }
      navigationStack.push({ title: item.display_name, path: item.path, report: data.report });
      activeCategory = "ALL";
      selectedItemId = data.report.items?.[0]?.id || null;
      renderAll();
    } catch (err) {
      toast(`打开文件夹失败: ${err.message}`, "error");
    } finally {
      progressBanner.classList.add("hidden");
    }
  }

  function renderDesktopView() {
    const report = getActiveReport();
    if (!report) return;
    const insideFolder = navigationStack.length > 1;
    folderNav.classList.toggle("hidden", !insideFolder);

    if (insideFolder) {
      const rootIcon = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="12" rx="2"></rect><path d="M8 20h8M12 16v4"></path></svg>`;
      const dirIcon = `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path></svg>`;
      folderBreadcrumbs.innerHTML = navigationStack
        .map((node, idx) => {
          const prefix = idx === 0 ? rootIcon : dirIcon;
          const sep = idx > 0 ? '<span class="crumb-sep">/</span>' : "";
          return `${sep}<button class="crumb-btn" data-idx="${idx}" type="button">${prefix}${escHtml(node.title)}</button>`;
        })
        .join("");

      folderBreadcrumbs.querySelectorAll(".crumb-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          navigationStack = navigationStack.slice(0, Number(btn.dataset.idx) + 1);
          activeCategory = "ALL";
          selectedItemId = null;
          renderAll();
        });
      });
      folderNavHint.textContent = `共 ${report.total_items} 项（已全部预识别）`;
    }

    const wp = rootReport?.wallpaper_data_uri;
    desktopStage.style.backgroundImage = wp && useRealWallpaper && !insideFolder ? `url("${wp}")` : "";

    const { items, classifications } = report;
    desktopEmpty.classList.toggle("hidden", items.length > 0);
    desktopGrid.innerHTML = "";
    desktopGrid.classList.toggle("windows-desktop-grid", !insideFolder);
    desktopGrid.classList.toggle("folder-explorer-grid", insideFolder);
    desktopGrid.classList.toggle("hide-badges", !chkShowBadges.checked);
    desktopGrid.style.setProperty("--rows-per-col", String(Math.max(7, Math.min(12, report.rows_per_col || 9))));

    const planOpMap = new Map((currentPlan?.operations || []).map((o) => [o.item_id, o]));

    for (const item of items) {
      const cls = classifications[item.id] || {};
      if (!itemMatchesFilter(item, cls)) continue;

      const catColor = getCategoryColor(cls.category);
      const dimmed = activeCategory !== "ALL" && cls.category !== activeCategory;
      const tile = document.createElement("div");
      tile.className = `desktop-icon-tile${item.id === selectedItemId ? " selected" : ""}${dimmed ? " dimmed" : ""}`;

      if (!insideFolder && item.position && !searchQuery && item.position.from_windows_layout) {
        tile.style.gridColumn = String(item.position.col + 1);
        tile.style.gridRow = String(item.position.row + 1);
      }

      const planOp = !insideFolder ? planOpMap.get(item.id) : null;
      const planBadge = planOp
        ? `<span class="plan-pill-corner">${ACTION_BADGES[planOp.selected ? planOp.action : "keep"] || ""}</span>`
        : "";

      const shortType = shortenTypeLabel(cls.content_type, item.kind);
      tile.title = item.is_dir
        ? `${item.display_name}\n类型: ${cls.content_type || "文件夹"}\n提示: 双击直接展开已识别内容`
        : `${item.display_name}\n类型: ${cls.content_type || "-"}\n建议分类: ${cls.category || "-"}`;

      tile.innerHTML = `
        ${planBadge}
        ${item.is_dir ? '<span class="folder-open-hint">双击打开</span>' : ""}
        <div class="tile-icon-wrap">${renderIconHtml(item)}</div>
        <div class="tile-name">${escHtml(item.display_name)}</div>
        <div class="win-micro-badge">
          <span class="win-micro-dot" style="background:${catColor}"></span>
          <span>${escHtml(shortType)}</span>
        </div>
      `;

      tile.addEventListener("click", () => selectItem(item.id));
      if (item.is_dir) {
        tile.addEventListener("dblclick", (e) => {
          e.stopPropagation();
          openFolder(item);
        });
      }
      desktopGrid.appendChild(tile);
    }
  }

  function computeLiveSummary(ops) {
    return {
      moves: ops.filter((o) => o.selected && (o.action === "move" || o.action === "move_folder")).length,
      splits: ops.filter((o) => o.selected && o.action === "split_folder").length,
      quarantines: ops.filter((o) => o.selected && o.action === "quarantine").length,
      keeps: ops.filter((o) => !o.selected || o.action === "keep").length,
      conflicts: ops.filter((o) => o.selected && o.conflict_resolved).length,
    };
  }

  function renderPlanView() {
    if (latestTx) {
      conservationBanner.classList.remove("hidden");
      const cr = latestTx.conservation_report || {};
      const committedCount = cr.committed ?? (latestTx.entries || []).filter((e) => e.status === "committed").length;
      const isRolledBack = latestTx.status === "rolled_back";
      const canRb = !isStandalone && !isRolledBack && (committedCount > 0 || (latestTx.empty_dirs_moved || []).length > 0 || Boolean(latestTx.guide_md_path));
      conservationBanner.classList.toggle("warn", isRolledBack || latestTx.status === "running");
      if (isRolledBack) {
        conservationInfo.textContent = `已完成一键还原 (${latestTx.tx_id})：${latestTx.rollback_note || "所有文件已原样恢复至桌面"}`;
        btnQuickRollback.classList.add("hidden");
      } else if (latestTx.status === "running") {
        conservationInfo.textContent = `检测到未完成的整理事务 (${latestTx.tx_id})：已移动 ${committedCount} 项，可点击「一键还原」恢复原状`;
        btnQuickRollback.classList.toggle("hidden", !canRb);
      } else {
        const mdHint = latestTx.guide_md_path ? " · 已生成桌面整理说明.md" : "";
        conservationInfo.textContent = latestTx.conservation_ok
          ? `账目守恒校验通过 (${latestTx.tx_id})：整理前 ${cr.total_before} 项 = 移动 ${cr.committed} + 保留 ${cr.kept} + 跳过 ${cr.skipped}，0 丢失，0 删除${mdHint}`
          : `事务状态: ${latestTx.status}（可还原 ${committedCount} 项）`;
        btnQuickRollback.classList.toggle("hidden", !canRb);
      }
    } else {
      conservationBanner.classList.add("hidden");
    }

    if (!currentPlan) {
      planEmpty.classList.remove("hidden");
      planTableWrap.classList.add("hidden");
      planTabBadge.classList.add("hidden");
      btnExecutePlan.disabled = true;
      return;
    }

    planEmpty.classList.add("hidden");
    planTableWrap.classList.remove("hidden");
    if (!planArchiveRoot.value.trim()) {
      planArchiveRoot.value = currentPlan.archive_root;
    }

    const ops = currentPlan.operations || [];
    const counts = computeLiveSummary(ops);
    const activeCount = counts.moves + counts.splits + counts.quarantines;

    document.getElementById("kpiMoves").textContent = String(counts.moves);
    document.getElementById("kpiSplits").textContent = String(counts.splits);
    document.getElementById("kpiQuarantines").textContent = String(counts.quarantines);
    document.getElementById("kpiKeeps").textContent = String(counts.keeps);
    document.getElementById("kpiConflicts").textContent = String(counts.conflicts);

    planTabBadge.textContent = String(activeCount);
    planTabBadge.classList.toggle("hidden", activeCount === 0);
    btnExecutePlan.disabled = isStandalone || activeCount === 0;

    planTbody.innerHTML = "";
    for (const op of ops) {
      const tr = document.createElement("tr");
      const riskDot = op.locked ? "dot-muted" : op.risk_level === "review" ? "dot-warn" : "dot-safe";
      const riskText = op.locked ? "已锁定" : op.risk_level === "review" ? "待确认" : "安全";
      const riskCls = `risk-badge risk-${op.risk_level}`;

      const actionChoices = op.is_dir
        ? ["keep", "move_folder", "split_folder"]
        : ["keep", "move", "quarantine"];

      const actionSelectHtml = op.locked
        ? `<span class="muted">保留原位</span>`
        : `<select class="op-action-sel" data-id="${op.item_id}">
            ${actionChoices.map((a) => `<option value="${a}" ${op.action === a ? "selected" : ""}>${ACTION_LABELS[a]}</option>`).join("")}
          </select>`;

      const catSelectHtml = op.locked || op.action === "keep"
        ? `<span class="muted">${escHtml(op.category)}</span>`
        : `<select class="op-cat-sel" data-id="${op.item_id}">
            ${CATEGORY_OPTIONS.map((c) => `<option value="${c}" ${op.category === c ? "selected" : ""}>${c}</option>`).join("")}
          </select>`;

      let childPreviewHtml = "";
      if (op.action === "split_folder" && op.child_ops?.length) {
        childPreviewHtml = `
          <details class="split-children-details">
            <summary>查看内部 ${op.child_ops.length} 项拆分去向</summary>
            <ul>
              ${op.child_ops.map((c) => `<li><strong>${escHtml(c.display_name)}</strong> [${escHtml(c.category)}] → <code>${escHtml(c.dst_path)}</code></li>`).join("")}
            </ul>
          </details>`;
      }

      tr.innerHTML = `
        <td><input type="checkbox" class="op-chk" data-op="${op.op_id}" ${op.selected ? "checked" : ""} ${op.locked ? "disabled" : ""} /></td>
        <td><strong>${escHtml(op.display_name)}</strong><div class="muted">${escHtml(op.content_type)}</div></td>
        <td><span class="${riskCls}" title="${escHtml(op.reason)}"><span class="status-dot ${riskDot}"></span>${riskText}</span></td>
        <td>${actionSelectHtml}</td>
        <td>${catSelectHtml}</td>
        <td>
          <div class="dst-preview">${op.selected && op.dst_path ? escHtml(op.dst_path) : "保留在当前桌面"}
            ${op.conflict_resolved ? '<span class="conflict-tag">重名已避让</span>' : ""}
          </div>
          <div class="muted">${escHtml(op.reason)}</div>
          ${childPreviewHtml}
        </td>
      `;

      planTbody.appendChild(tr);
    }

    planTbody.querySelectorAll(".op-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const op = currentPlan.operations.find((o) => o.op_id === chk.dataset.op);
        if (op) {
          op.selected = chk.checked;
          if (op.selected && op.action === "keep") {
            op.action = op.is_dir ? "move_folder" : "move";
            actionOverrides[op.item_id] = op.action;
            rebuildPlan();
            return;
          }
          renderPlanView();
          renderDesktopView();
        }
      });
    });

    planTbody.querySelectorAll(".op-action-sel").forEach((sel) => {
      sel.addEventListener("change", () => {
        actionOverrides[sel.dataset.id] = sel.value;
        rebuildPlan();
      });
    });

    planTbody.querySelectorAll(".op-cat-sel").forEach((sel) => {
      sel.addEventListener("change", () => {
        categoryOverrides[sel.dataset.id] = sel.value;
        rebuildPlan();
      });
    });
  }

  function renderZonesView() {
    const report = getActiveReport();
    if (!report) return;
    const { items, classifications, categories, organization_advice } = report;
    const itemMap = new Map(items.map((it) => [it.id, it]));
    zonesAdviceInline.textContent = (organization_advice || [])[0] || "";
    zonesGrid.innerHTML = "";

    for (const catSummary of categories) {
      if (activeCategory !== "ALL" && catSummary.category !== activeCategory) continue;
      const matchedItems = catSummary.item_ids
        .map((id) => itemMap.get(id))
        .filter((it) => it && itemMatchesFilter(it, classifications[it.id]));
      if (matchedItems.length === 0 && searchQuery) continue;

      const box = document.createElement("div");
      box.className = "zone-box";
      box.innerHTML = `
        <div class="zone-head">
          <div class="zone-title-wrap">
            <span class="zone-swatch" style="background:${catSummary.color}"></span>
            <span class="zone-title">${escHtml(catSummary.category)}</span>
          </div>
          <span class="zone-count">${matchedItems.length} 项</span>
        </div>
        <div class="zone-items"></div>
      `;

      const listEl = box.querySelector(".zone-items");
      for (const item of matchedItems) {
        const cls = classifications[item.id] || {};
        const row = document.createElement("div");
        row.className = `zone-item-row${item.id === selectedItemId ? " selected" : ""}`;
        row.innerHTML = `
          <div class="zone-item-icon">${renderIconHtml(item)}</div>
          <div class="zone-item-meta">
            <div class="zone-item-name">${escHtml(item.display_name)}</div>
            <div class="zone-item-sub">${escHtml(cls.content_type || "-")}</div>
          </div>
        `;
        row.addEventListener("click", () => selectItem(item.id));
        if (item.is_dir) row.addEventListener("dblclick", () => openFolder(item));
        listEl.appendChild(row);
      }
      zonesGrid.appendChild(box);
    }
  }

  function renderHistoryAndTableView() {
    const activeTxCount = transactions.filter(
      (t) => t.status !== "rolled_back" && ((t.entries || []).some((e) => e.status === "committed") || (t.empty_dirs_moved || []).length > 0)
    ).length;
    if (txTabBadge) {
      txTabBadge.textContent = String(activeTxCount || transactions.length);
      txTabBadge.classList.toggle("hidden", transactions.length === 0);
    }

    if (transactions.length === 0) {
      txList.innerHTML = `<div class="muted">暂无整理执行记录。执行安全整理后，每笔操作都会生成事务日志用于一键还原。</div>`;
    } else {
      txList.innerHTML = "";
      for (const tx of transactions) {
        const cr = tx.conservation_report || {};
        const committedCount = cr.committed ?? (tx.entries || []).filter((e) => e.status === "committed").length;
        const keptCount = cr.kept ?? (tx.entries || []).filter((e) => e.status === "kept").length;
        const canRollback =
          !isStandalone &&
          tx.status !== "rolled_back" &&
          (committedCount > 0 || (tx.empty_dirs_moved || []).length > 0 || Boolean(tx.guide_md_path));
        const statusDot =
          tx.status === "rolled_back"
            ? "dot-muted"
            : tx.status === "running"
            ? "dot-warn"
            : tx.conservation_ok
            ? "dot-safe"
            : "dot-warn";
        const statusText =
          tx.status === "rolled_back"
            ? "已还原"
            : tx.status === "running"
            ? "中断/可还原"
            : tx.conservation_ok
            ? "守恒通过"
            : tx.status;
        const row = document.createElement("div");
        row.className = "tx-row";
        row.innerHTML = `
          <div class="tx-meta">
            <span class="tx-title-line"><span class="status-dot ${statusDot}"></span>${escHtml(tx.tx_id)} · ${escHtml(statusText)}</span>
            <span class="tx-sub">${escHtml(tx.created_at)} · 已移动 ${committedCount} 项 / 保留 ${keptCount} 项 · 目录: ${escHtml(tx.archive_root)}</span>
          </div>
          <div>
            ${canRollback ? `<button class="btn btn-warning btn-tx-rb" data-tx="${tx.tx_id}" type="button">一键还原</button>` : `<span class="muted">${escHtml(tx.rollback_note || tx.status)}</span>`}
          </div>
        `;
        txList.appendChild(row);
      }
      txList.querySelectorAll(".btn-tx-rb").forEach((btn) => {
        btn.addEventListener("click", () => runRollback(btn.dataset.tx));
      });
    }

    const report = getActiveReport();
    if (!report) return;
    const { items, classifications } = report;
    inventoryTbody.innerHTML = "";
    let shown = 0;

    for (const item of items) {
      const cls = classifications[item.id] || {};
      if (activeCategory !== "ALL" && cls.category !== activeCategory) continue;
      if (!itemMatchesFilter(item, cls)) continue;
      shown++;

      const tr = document.createElement("tr");
      if (item.id === selectedItemId) tr.className = "selected";
      const catColor = getCategoryColor(cls.category);
      tr.innerHTML = `
        <td><strong>${escHtml(item.display_name)}</strong></td>
        <td>${escHtml(cls.content_type || "-")}</td>
        <td><span class="cat-badge" style="background:${catColor}">${escHtml(cls.category || "-")}</span></td>
        <td>${escHtml(cls.summary || cls.reason || "-")}</td>
      `;
      tr.addEventListener("click", () => selectItem(item.id));
      if (item.is_dir) tr.addEventListener("dblclick", () => openFolder(item));
      inventoryTbody.appendChild(tr);
    }
    tableCountHint.textContent = `显示 ${shown} / ${items.length} 项`;
  }

  function renderCategoryFilters() {
    const report = getActiveReport();
    if (!report) return;
    const { categories, total_items } = report;
    categoryFilters.innerHTML = "";

    const allBtn = document.createElement("button");
    allBtn.className = `cat-chip${activeCategory === "ALL" ? " active" : ""}`;
    allBtn.textContent = `全部 (${total_items})`;
    allBtn.addEventListener("click", () => {
      activeCategory = "ALL";
      renderAll();
    });
    categoryFilters.appendChild(allBtn);

    for (const cat of categories) {
      const btn = document.createElement("button");
      btn.className = `cat-chip${activeCategory === cat.category ? " active" : ""}`;
      btn.innerHTML = `<span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:${cat.color};margin-right:4px"></span>${escHtml(cat.category)} (${cat.count})`;
      btn.addEventListener("click", () => {
        activeCategory = activeCategory === cat.category ? "ALL" : cat.category;
        renderAll();
      });
      categoryFilters.appendChild(btn);
    }
  }

  function renderInspectorDrawer() {
    const report = getActiveReport();
    if (!report || !selectedItemId) {
      drawerEmpty.classList.remove("hidden");
      drawerContent.classList.add("hidden");
      return;
    }
    const item = report.items.find((it) => it.id === selectedItemId);
    if (!item) {
      drawerEmpty.classList.remove("hidden");
      drawerContent.classList.add("hidden");
      return;
    }

    const cls = report.classifications[item.id] || {};
    const ins = item.inspection || {};
    const catColor = getCategoryColor(cls.category);

    drawerEmpty.classList.add("hidden");
    drawerContent.classList.remove("hidden");

    document.getElementById("drawerIcon").innerHTML = renderIconHtml(item);
    document.getElementById("drawerTitle").textContent = item.display_name;
    document.getElementById("drawerSubname").textContent = item.is_dir ? "文件夹" : item.name;

    document.getElementById("dContentType").textContent = cls.content_type || "-";
    const catBadge = document.getElementById("dCategoryBadge");
    catBadge.textContent = cls.category || "-";
    catBadge.style.background = catColor;
    document.getElementById("dZone").textContent = cls.suggested_zone || "-";
    document.getElementById("dConclusion").textContent = cls.summary || cls.reason || "已完成识别。";

    // Optional plan action control in drawer when at desktop root with an active plan
    const planRow = document.getElementById("dPlanActionRow");
    const planSel = document.getElementById("dPlanActionSelect");
    const planOp = navigationStack.length <= 1 ? (currentPlan?.operations || []).find((o) => o.item_id === item.id) : null;
    if (planOp && !planOp.locked && !isStandalone) {
      planRow.classList.remove("hidden");
      const choices = planOp.is_dir ? ["keep", "move_folder", "split_folder"] : ["keep", "move", "quarantine"];
      planSel.innerHTML = choices
        .map((a) => `<option value="${a}" ${planOp.action === a ? "selected" : ""}>${ACTION_LABELS[a]}</option>`)
        .join("");
      planSel.onchange = () => {
        actionOverrides[item.id] = planSel.value;
        rebuildPlan();
      };
    } else {
      planRow.classList.add("hidden");
    }

    const folderActionBox = document.getElementById("dFolderAction");
    const btnOpenFolder = document.getElementById("btnOpenFolder");
    if (item.is_dir) {
      folderActionBox.classList.remove("hidden");
      btnOpenFolder.onclick = () => openFolder(item);
    } else {
      folderActionBox.classList.add("hidden");
      btnOpenFolder.onclick = null;
    }

    document.getElementById("dRawDetails").open = false;
    document.getElementById("dPath").textContent = item.path;
    const excerptEl = document.getElementById("dExcerpt");
    if (ins.text_excerpt) {
      excerptEl.classList.remove("hidden");
      excerptEl.textContent = ins.text_excerpt;
    } else {
      excerptEl.classList.add("hidden");
    }
  }

  function selectItem(itemId) {
    selectedItemId = itemId;
    renderAll();
  }

  function renderAll() {
    const report = getActiveReport();
    if (!report) return;

    const isLlm = report.engine_mode === "llm_agent";
    statEngine.textContent = isLlm ? `引擎: ${report.llm_provider}` : "引擎: 本地解析";
    statCount.textContent = `项目: ${report.total_items}`;
    taskbarScanInfo.textContent = `${report.generated_at} · ${(report.scanned_paths || []).join(", ")}`;
    btnBuildPlan.disabled = isStandalone || !rootReport;

    if (report.fallback_reason && navigationStack.length <= 1) {
      fallbackBanner.classList.remove("hidden");
      fallbackBanner.textContent = report.fallback_reason;
    } else {
      fallbackBanner.classList.add("hidden");
    }

    renderCategoryFilters();
    renderDesktopView();
    renderPlanView();
    renderZonesView();
    renderHistoryAndTableView();
    renderInspectorDrawer();
  }

  async function refreshStatus() {
    if (isStandalone) {
      btnScan.disabled = true;
      btnBuildPlan.disabled = true;
      btnConfig.disabled = true;
      btnExportHtml.disabled = true;
      scanModeSelect.disabled = true;
      engineStatusPill.textContent = "离线只读快照";
      return;
    }
    try {
      const resp = await fetch("/api/status");
      const data = await resp.json();
      if (data.default_archive_root && !planArchiveRoot.value) {
        defaultArchiveRoot = data.default_archive_root;
        planArchiveRoot.value = defaultArchiveRoot;
      }
      const llm = data.llm || {};
      engineStatusPill.textContent = llm.has_api_key
        ? `已接入 ${llm.active_provider} (${llm.active_model})`
        : "配置大模型 API";

      document.getElementById("cfgProvider").value = llm.configured_provider || "auto";
      document.getElementById("cfgQwenBase").value = llm.qwen_base_url || "https://dashscope.aliyuncs.com/compatible-mode/v1";
      document.getElementById("cfgQwenModel").value = llm.qwen_model || "qwen-plus";
      document.getElementById("cfgOpenaiBase").value = llm.openai_base_url || "";
      document.getElementById("cfgOpenaiModel").value = llm.openai_model || "gpt-4o-mini";
      document.getElementById("cfgDeepseekModel").value = llm.deepseek_model || "deepseek-chat";
      document.getElementById("cfgGeminiModel").value = llm.gemini_model || "gemini-2.5-flash";
    } catch (err) {
      console.error(err);
    }
  }

  async function loadTransactions() {
    if (isStandalone) return;
    try {
      const resp = await fetch("/api/transactions");
      if (resp.ok) {
        const data = await resp.json();
        transactions = data.transactions || [];
        if (transactions.length > 0) {
          const activeTx = transactions.find((t) => t.status !== "rolled_back");
          latestTx = activeTx || transactions[0];
        }
        renderPlanView();
        renderHistoryAndTableView();
      }
    } catch (err) {
      console.error(err);
    }
  }

  async function loadLatestReport() {
    if (isStandalone && window.__STANDALONE_REPORT__) {
      rootReport = window.__STANDALONE_REPORT__;
      navigationStack = [{ title: "桌面", path: "desktop", report: rootReport }];
      selectedItemId = rootReport.items?.[0]?.id || null;
      renderAll();
      return;
    }

    try {
      const resp = await fetch("/api/result/latest");
      if (resp.ok) {
        const data = await resp.json();
        if (data && data.report) {
          rootReport = data.report;
          navigationStack = [{ title: "桌面", path: "desktop", report: rootReport }];
          selectedItemId = rootReport.items?.[0]?.id || null;
          setWorkflowStep(2);
          renderAll();
        }
      }
      const pResp = await fetch("/api/plan/latest");
      if (pResp.ok) {
        const pData = await pResp.json();
        if (pData && pData.plan) {
          currentPlan = pData.plan;
          planArchiveRoot.value = currentPlan.archive_root;
          renderAll();
        }
      }
    } catch (err) {
      console.error(err);
    }
    loadTransactions();
  }

  async function startScan() {
    if (isStandalone) return;
    const mode = scanModeSelect.value;
    const customPath = customPathInput.value.trim();
    if (mode === "custom_dir" && !customPath) {
      toast("请输入要扫描的目录路径", "error");
      return;
    }

    btnScan.disabled = true;
    setWorkflowStep(1);
    progressBanner.classList.remove("hidden");
    progressText.textContent = "正在全面扫描桌面与文件夹内部...";
    progressFill.style.width = "8%";

    try {
      const resp = await fetch("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode, custom_path: customPath, extract_icons: mode === "windows_desktop" }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "扫描请求失败");

      while (true) {
        const jResp = await fetch(`/api/jobs/${encodeURIComponent(data.job_id)}`);
        const job = await jResp.json();
        progressText.textContent = job.message || "Agent 分析中...";
        progressFill.style.width = `${job.progress || 0}%`;

        if (job.status === "completed") {
          rootReport = job.report;
          currentPlan = null;
          actionOverrides = {};
          categoryOverrides = {};
          navigationStack = [{ title: mode === "windows_desktop" ? "桌面" : "模拟桌面", path: "desktop", report: rootReport }];
          activeCategory = "ALL";
          selectedItemId = rootReport.items?.[0]?.id || null;
          useRealWallpaper = true;
          planArchiveRoot.value = "";
          await refreshStatus();
          await loadTransactions();
          setWorkflowStep(2);
          renderAll();
          toast(`识别完成：共 ${rootReport.total_items} 项（已预识别所有文件夹内部）`, "success");
          setTimeout(() => progressBanner.classList.add("hidden"), 400);
          break;
        }
        if (job.status === "failed") {
          progressBanner.classList.add("hidden");
          throw new Error(job.error || "扫描失败");
        }
        await new Promise((r) => setTimeout(r, 320));
      }
    } catch (err) {
      progressBanner.classList.add("hidden");
      toast(`扫描失败: ${err.message}`, "error");
    } finally {
      btnScan.disabled = false;
    }
  }

  async function rebuildPlan(switchToPlanTab = false) {
    if (isStandalone || !rootReport) return;
    try {
      const resp = await fetch("/api/plan/build", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          archive_root: planArchiveRoot.value.trim() || undefined,
          action_overrides: actionOverrides,
          category_overrides: categoryOverrides,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "生成方案失败");

      currentPlan = data.plan;
      planArchiveRoot.value = currentPlan.archive_root;
      setWorkflowStep(2);
      renderAll();
      if (switchToPlanTab) {
        switchTab("plan");
        toast("已生成 Dry-Run 安全整理方案（尚未改动任何文件）", "success");
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function openConfirmDialog() {
    if (!currentPlan) return;
    const counts = computeLiveSummary(currentPlan.operations || []);
    const totalActive = counts.moves + counts.splits + counts.quarantines;
    if (totalActive === 0) {
      toast("当前没有勾选需要整理的条目", "error");
      return;
    }
    confirmSummary.innerHTML = `
      <div>目标归档根目录：<code>${escHtml(planArchiveRoot.value.trim() || currentPlan.archive_root)}</code></div>
      <div style="margin-top:6px">
        本次将执行：<strong>安全移动 ${counts.moves} 项</strong> · <strong>拆分混合文件夹 ${counts.splits} 个</strong> ·
        <strong>移入待确认区 ${counts.quarantines} 项</strong> · <strong>保留不动 ${counts.keeps} 项</strong> ·
        <strong style="color:#34d399">永久删除 0 项</strong>
      </div>
    `;
    confirmModal.classList.remove("hidden");
  }

  async function executeCurrentPlan() {
    if (!currentPlan) return;
    const selectedIds = (currentPlan.operations || []).filter((o) => o.selected && !o.locked).map((o) => o.op_id);
    btnConfirmExecute.disabled = true;
    confirmModal.classList.add("hidden");

    try {
      const resp = await fetch("/api/plan/execute", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          plan_id: currentPlan.plan_id,
          selected_op_ids: selectedIds,
          confirmed: true,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "执行失败");

      latestTx = data.transaction;
      setWorkflowStep(3);
      await loadTransactions();
      renderAll();
      if (latestTx.conservation_ok) {
        toast("安全整理执行成功，账目守恒校验通过！", "success");
      } else {
        toast("守恒校验异常，已自动回滚！", "error");
      }
    } catch (err) {
      toast(`执行失败: ${err.message}`, "error");
    } finally {
      btnConfirmExecute.disabled = false;
    }
  }

  async function runRollback(txId) {
    if (!txId || isStandalone) return;
    btnQuickRollback.disabled = true;
    document.querySelectorAll(".btn-tx-rb").forEach((b) => (b.disabled = true));
    toast(`正在还原事务 ${txId}，请稍候...`, "info");
    try {
      const resp = await fetch("/api/transactions/rollback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tx_id: txId }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "还原失败");
      latestTx = data.transaction;
      await loadTransactions();
      renderAll();
      toast(latestTx.rollback_note || `已一键还原事务 ${txId}`, latestTx.status === "rolled_back" ? "success" : "error");
    } catch (err) {
      toast(`还原失败: ${err.message}`, "error");
    } finally {
      btnQuickRollback.disabled = false;
      document.querySelectorAll(".btn-tx-rb").forEach((b) => (b.disabled = false));
    }
  }

  // Events
  scanModeSelect.addEventListener("change", () => {
    customPathGroup.classList.toggle("hidden", scanModeSelect.value !== "custom_dir");
  });

  btnScan.addEventListener("click", startScan);
  btnBuildPlan.addEventListener("click", () => rebuildPlan(true));
  btnRefreshPlan.addEventListener("click", () => rebuildPlan(false));
  btnExecutePlan.addEventListener("click", openConfirmDialog);
  btnConfirmExecute.addEventListener("click", executeCurrentPlan);
  btnQuickRollback.addEventListener("click", () => latestTx && runRollback(latestTx.tx_id));
  btnRefreshTx.addEventListener("click", loadTransactions);

  [btnCloseConfirm, btnCancelConfirm].forEach((el) =>
    el.addEventListener("click", () => confirmModal.classList.add("hidden"))
  );

  chkSelectAllOps.addEventListener("change", () => {
    if (!currentPlan) return;
    for (const op of currentPlan.operations) {
      if (!op.locked) op.selected = chkSelectAllOps.checked;
    }
    renderPlanView();
    renderDesktopView();
  });

  btnFolderBack.addEventListener("click", () => {
    if (navigationStack.length > 1) {
      navigationStack.pop();
      activeCategory = "ALL";
      selectedItemId = null;
      renderAll();
    }
  });

  btnExportHtml.addEventListener("click", () => {
    if (isStandalone) return;
    if (!rootReport) {
      toast("请先执行一次识别扫描，再导出独立 HTML", "error");
      return;
    }
    window.location.href = "/api/export-html";
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.view));
  });

  searchInput.addEventListener("input", () => {
    searchQuery = searchInput.value.trim().toLowerCase();
    renderAll();
  });

  chkShowBadges.addEventListener("change", renderDesktopView);

  btnToggleTheme.addEventListener("click", () => {
    if (rootReport?.wallpaper_data_uri && useRealWallpaper) {
      useRealWallpaper = false;
    } else {
      document.body.classList.remove(THEMES[themeIndex]);
      themeIndex = (themeIndex + 1) % THEMES.length;
      document.body.classList.add(THEMES[themeIndex]);
      if (themeIndex === 0 && rootReport?.wallpaper_data_uri) {
        useRealWallpaper = true;
      }
    }
    renderDesktopView();
  });

  btnConfig.addEventListener("click", () => {
    configMsg.textContent = "";
    configModal.classList.remove("hidden");
  });
  [btnCloseConfig, btnCancelConfig].forEach((el) =>
    el.addEventListener("click", () => configModal.classList.add("hidden"))
  );

  configForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      LLM_PROVIDER: document.getElementById("cfgProvider").value,
      DASHSCOPE_API_KEY: document.getElementById("cfgQwenKey").value || "__KEEP__",
      QWEN_BASE_URL: document.getElementById("cfgQwenBase").value || "https://dashscope.aliyuncs.com/compatible-mode/v1",
      QWEN_MODEL: document.getElementById("cfgQwenModel").value || "qwen-plus",
      OPENAI_API_KEY: document.getElementById("cfgOpenaiKey").value || "__KEEP__",
      OPENAI_BASE_URL: document.getElementById("cfgOpenaiBase").value,
      OPENAI_MODEL: document.getElementById("cfgOpenaiModel").value || "gpt-4o-mini",
      DEEPSEEK_API_KEY: document.getElementById("cfgDeepseekKey").value || "__KEEP__",
      DEEPSEEK_MODEL: document.getElementById("cfgDeepseekModel").value || "deepseek-chat",
      GEMINI_API_KEY: document.getElementById("cfgGeminiKey").value || "__KEEP__",
      GEMINI_MODEL: document.getElementById("cfgGeminiModel").value || "gemini-2.5-flash",
    };

    const resp = await fetch("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (resp.ok) {
      configMsg.textContent = "已保存至 .env，下次扫描生效";
      await refreshStatus();
      setTimeout(() => configModal.classList.add("hidden"), 600);
    } else {
      configMsg.textContent = "保存失败";
    }
  });

  refreshStatus();
  loadLatestReport();
})();
