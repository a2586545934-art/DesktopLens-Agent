# DesktopLens Agent

Windows 智能桌面内容识别与零删除安全整理工具（大模型优先 + 本地深度解析 + 仿真桌面 UI + WAL 一键回滚）。

> **在线静态演示（GitHub Pages）**：<https://a2586545934-art.github.io/DesktopLens-Agent/>  
> **使用提示**：GitHub Pages 仅在线展示内置模拟桌面（`demo_desktop`）的只读前端界面；**扫描与整理本机真实桌面必须下载并在本地 Windows 运行**（网页无法访问本地文件系统）。

---

## 核心特性

1. **多引擎深度内容识别与智能代码分流**
   - 支持 **通义千问 (Qwen)**、**OpenAI / 兼容接口**、**DeepSeek**、**Google Gemini**，以及离线无 Key 场景下的**纯本地多信号解析引擎**。
   - 内置只读解析器：`.lnk` / `.url` / `.exe` 软件属性提取、文件夹时间预算目录扫描与混合内容预分析、PDF / Word / Excel / PPT / 源码正文抽样。
   - **代码与统计文件保护策略**：支持 Stata（`.do` / `.dta` / `.gph`）、SPSS（`.sav` / `.spv` / `.sps`）、R / SAS / MATLAB / Jupyter / 常见源码；能识别用途的优先归入原对应分类（如课程脚本入 `【学习与资料】`、工程脚本入 `【开发与项目】`），识别不出具体用途的兜底归入独立 `【代码文件】`，**严禁**自动投入待清理区。

2. **真实视角模拟桌面 + 高克制工具化前端**
   - **桌面视图**：还原 Windows 桌面网格与图标布局，支持双击文件夹查看内部预识别明细、分类筛选与关键词检索，提供 Graphite / Ink / Daylight 三套主题外观。
   - **分区归类视图与全量清单**：按分类聚合预览整理后结构，支持导出单文件离线交互式 HTML 快照。

3. **Dry-Run 安全方案 + 零删除与 WAL 一键还原**
   - 先生成 Dry-Run 整理方案并支持逐项勾选、改动作、改分区、碰撞自动重命名避让，二次确认后执行。
   - **桌面就地大文件夹**：为每个分区在桌面创建独立大文件夹（如 `【工作文档】`、`【学习与资料】`、`【开发与项目】`、`【代码文件】`、`【待确认清理区】`）并生成 `桌面整理说明.md`。
   - **账目守恒与零删除**：全链路零文件删除，移动前记录 WAL 事务日志与大小/SHA-256，支持随时一键 LIFO 原路回滚。

---

## 本地运行方法（Windows）

### 1. 安装依赖

```powershell
pip install -r requirements.txt
```

### 2. 配置大模型（可选，不配置也可纯本地运行）

复制 `.env.example` 为 `.env`，填入任一 API Key（也可在启动后点击界面右上角「模型配置」填写）：

```env
LLM_PROVIDER=auto
DASHSCOPE_API_KEY=
OPENAI_API_KEY=
DEEPSEEK_API_KEY=
GEMINI_API_KEY=
```

### 3. 启动 Web 工作台

```powershell
# 方式一：命令行启动
python main.py serve --preload-demo

# 方式二：双击项目根目录下的 run_app.bat 或 启动DesktopLens.bat
```

### 4. 导出静态 HTML 快照（用于离线分享或更新 GitHub Pages）

```powershell
# 生成仓库内置模拟桌面的离线展示页（用于 GitHub Pages /docs）
python main.py scan --mode demo --local --html-out docs/index.html

# 只读扫描本机真实桌面并导出个人报告（已被 .gitignore 忽略，不会误提交）
python main.py scan --mode windows --extract-icons --html-out my_desktop_report.html
```

---

## 启用 GitHub Pages 在线预览

1. 进入仓库 **Settings → Pages**
2. **Build and deployment → Source** 选择 **Deploy from a branch**
3. **Branch** 选择 **`main`**、目录选择 **`/docs`**，点击 **Save**
4. 等待约 1 分钟即可访问：<https://a2586545934-art.github.io/DesktopLens-Agent/>

---

## 运行测试

```powershell
python -m unittest discover -s tests -v
```
