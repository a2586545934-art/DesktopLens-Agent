"""Shared file-extension registries for code, statistical scripts/data, and cleanup guards."""

from __future__ import annotations

# Statistical, econometric, and scientific computing artifacts -> always "代码文件"
STAT_CODE_LABELS: dict[str, tuple[str, str, float, list[str]]] = {
    ".do": ("Stata 统计分析脚本 (.do)", "代码文件/统计脚本与代码", 0.94, ["Stata", "代码脚本", "统计分析"]),
    ".ado": ("Stata 扩展程序代码 (.ado)", "代码文件/统计脚本与代码", 0.94, ["Stata", "代码脚本"]),
    ".smcl": ("Stata 运行日志文档 (.smcl)", "代码文件/统计脚本与代码", 0.90, ["Stata", "分析日志"]),
    ".sthlp": ("Stata 帮助文档 (.sthlp)", "代码文件/统计脚本与代码", 0.88, ["Stata", "技术文档"]),
    ".dta": ("Stata 统计数据集 (.dta)", "代码文件/统计分析数据", 0.92, ["Stata", "数据集", "统计分析"]),
    ".gph": ("Stata 统计图表文件 (.gph)", "代码文件/统计分析图表", 0.91, ["Stata", "图表", "统计分析"]),
    ".sav": ("SPSS 统计数据集 (.sav)", "代码文件/统计分析数据", 0.92, ["SPSS", "数据集", "统计分析"]),
    ".zsav": ("SPSS 压缩数据集 (.zsav)", "代码文件/统计分析数据", 0.92, ["SPSS", "数据集"]),
    ".spv": ("SPSS 分析输出结果 (.spv)", "代码文件/统计分析结果", 0.92, ["SPSS", "分析结果", "统计分析"]),
    ".spo": ("SPSS 分析输出结果 (.spo)", "代码文件/统计分析结果", 0.90, ["SPSS", "分析结果"]),
    ".sps": ("SPSS 语法脚本 (.sps)", "代码文件/统计脚本与代码", 0.94, ["SPSS", "代码脚本", "统计分析"]),
    ".r": ("R 语言分析脚本 (.R)", "代码文件/统计脚本与代码", 0.94, ["R语言", "代码脚本", "统计分析"]),
    ".rmd": ("R Markdown 分析脚本 (.Rmd)", "代码文件/统计脚本与代码", 0.93, ["R语言", "代码脚本"]),
    ".qmd": ("Quarto 科学计算文档 (.qmd)", "代码文件/统计脚本与代码", 0.92, ["Quarto", "代码脚本"]),
    ".rproj": ("RStudio 工程配置 (.Rproj)", "代码文件/统计脚本与代码", 0.93, ["RStudio", "工程配置"]),
    ".rds": ("R 数据对象 (.rds)", "代码文件/统计分析数据", 0.91, ["R语言", "数据集"]),
    ".rdata": ("R 工作空间数据 (.RData)", "代码文件/统计分析数据", 0.91, ["R语言", "数据集"]),
    ".rda": ("R 数据文件 (.rda)", "代码文件/统计分析数据", 0.91, ["R语言", "数据集"]),
    ".sas": ("SAS 统计程序代码 (.sas)", "代码文件/统计脚本与代码", 0.94, ["SAS", "代码脚本"]),
    ".sas7bdat": ("SAS 统计数据集 (.sas7bdat)", "代码文件/统计分析数据", 0.92, ["SAS", "数据集"]),
    ".m": ("MATLAB 程序代码 (.m)", "代码文件/科学计算代码", 0.93, ["MATLAB", "代码脚本"]),
    ".mat": ("MATLAB 数据矩阵 (.mat)", "代码文件/科学计算数据", 0.91, ["MATLAB", "数据文件"]),
    ".mlx": ("MATLAB 实时脚本 (.mlx)", "代码文件/科学计算代码", 0.92, ["MATLAB", "代码脚本"]),
    ".jl": ("Julia 科学计算代码 (.jl)", "代码文件/科学计算代码", 0.93, ["Julia", "代码脚本"]),
    ".ipynb": ("Jupyter Notebook 代码笔记本 (.ipynb)", "代码文件/Notebook代码", 0.94, ["Python", "Notebook", "代码"]),
    ".parquet": ("Parquet 列式数据文件 (.parquet)", "代码文件/数据与模型", 0.91, ["数据文件", "代码"]),
    ".feather": ("Feather 列式数据文件 (.feather)", "代码文件/数据与模型", 0.90, ["数据文件", "代码"]),
    ".pkl": ("Python 序列化数据/模型 (.pkl)", "代码文件/数据与模型", 0.91, ["Python", "模型/数据"]),
    ".pickle": ("Python 序列化数据/模型 (.pickle)", "代码文件/数据与模型", 0.91, ["Python", "模型/数据"]),
    ".npy": ("NumPy 数组文件 (.npy)", "代码文件/数据与模型", 0.90, ["NumPy", "数据文件"]),
    ".npz": ("NumPy 压缩数组 (.npz)", "代码文件/数据与模型", 0.90, ["NumPy", "数据文件"]),
    ".h5": ("HDF5 科学数据/模型 (.h5)", "代码文件/数据与模型", 0.91, ["HDF5", "模型/数据"]),
    ".hdf5": ("HDF5 科学数据/模型 (.hdf5)", "代码文件/数据与模型", 0.91, ["HDF5", "模型/数据"]),
}

# Binary statistical/data/output extensions that must not be decoded as raw text
BINARY_STAT_CODE_EXTENSIONS: frozenset[str] = frozenset({
    ".dta", ".gph", ".sav", ".zsav", ".spv", ".spo",
    ".sas7bdat", ".rds", ".rdata", ".rda", ".mat", ".mlx",
    ".parquet", ".feather", ".pkl", ".pickle", ".npy", ".npz", ".h5", ".hdf5",
})

PROGRAMMING_CODE_EXTENSIONS: frozenset[str] = frozenset({
    ".py", ".pyw", ".pyi",
    ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".vue", ".svelte",
    ".java", ".kt", ".kts", ".scala", ".groovy",
    ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".cs", ".fs",
    ".go", ".rs", ".rb", ".php", ".swift", ".dart", ".lua", ".pl", ".pm",
    ".sql", ".sh", ".bash", ".zsh", ".fish", ".ps1", ".psm1", ".bat", ".cmd",
})

DEV_CONFIG_STYLE_EXTENSIONS: frozenset[str] = frozenset({
    ".json", ".jsonl", ".yaml", ".yml", ".toml", ".css", ".scss", ".sass", ".less", ".env",
})

TEXT_DOC_CONFIG_EXTENSIONS: frozenset[str] = frozenset({
    ".txt", ".md", ".rst", ".tex", ".bib", ".log",
    ".xml", ".html", ".htm", ".ini", ".cfg", ".conf", ".properties",
})

ALL_TEXT_CODE_EXTENSIONS: frozenset[str] = (
    frozenset(STAT_CODE_LABELS)
    | PROGRAMMING_CODE_EXTENSIONS
    | DEV_CONFIG_STYLE_EXTENSIONS
    | TEXT_DOC_CONFIG_EXTENSIONS
)

# Extensions that must ALWAYS map into code partition ("开发与项目") and NEVER quarantine
NON_CLEANUP_CODE_EXTENSIONS: frozenset[str] = (
    frozenset(STAT_CODE_LABELS)
    | PROGRAMMING_CODE_EXTENSIONS
    | DEV_CONFIG_STYLE_EXTENSIONS
)

EBOOK_OTHER_EXTENSIONS: frozenset[str] = frozenset({
    ".caj", ".kdh", ".nh", ".epub", ".mobi", ".azw3", ".djvu",
})

TEMP_CLEANUP_OTHER_EXTENSIONS: frozenset[str] = frozenset({
    ".tmp", ".temp", ".crdownload", ".part", ".dmp", ".msi", ".msix", ".appx", ".cab", ".iso",
})
