# Financial MCP Agent

一个面向 A 股研究场景的多智能体分析项目。系统使用 LangGraph 编排数据快照、基本面、技术面、估值和新闻分析，并由汇总智能体生成带来源与质量校验的研究报告。

> 本项目仅用于技术研究和作品展示，不构成任何投资建议。市场数据及模型输出可能存在延迟、缺失或错误，请勿据此直接进行交易决策。

## 核心能力

- 数据快照先行：在分析前固化股票行情、财务、估值和新闻数据，保留可追溯底稿。
- 并行多智能体：基本面、技术面、估值和新闻 Agent 并行执行，再统一汇总。
- MCP 数据工具：集成项目内的 A 股 MCP 服务，并支持 BaoStock、东方财富等数据来源。
- 可靠性控制：包含超时、重试、缓存降级、日志记录和报告质量校验。
- 多种交互方式：支持命令行分析及本地 Web 页面。
- 报告交付：生成 Markdown 报告、验证结果和技术图表，并支持文档导出。

## 工作流

```text
用户问题
  -> 数据快照
  -> 基本面 / 技术面 / 估值 / 新闻 Agent（并行）
  -> 汇总 Agent
  -> 报告校验与导出
```

## 快速开始

建议使用 Python 3.11 或更高版本。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

编辑 `.env`，填写兼容 OpenAI 接口的密钥、地址和模型名称。真实 `.env` 已被 Git 忽略，不应提交到仓库。

命令行运行：

```powershell
python -m src.main --command "帮我分析贵州茅台(600519)的股票"
```

启动本地 Web 页面：

```powershell
python -m src.webapp
```

默认访问地址为 `http://127.0.0.1:8765`。公开或共享服务前，请务必通过环境变量修改 Web 用户名和密码。

## 测试

```powershell
python -m pytest -q
```

测试覆盖数据快照、快照分析、报告校验和 Web 稳定性。运行过程中产生的日志、快照、图表与报告均属于本地生成物，不纳入版本控制。

## 项目结构

```text
src/
  agents/        多智能体节点
  tools/         MCP 与数据访问工具
  utils/         快照、日志、图表和报告校验
  main.py        命令行入口
  webapp.py      本地 Web 入口
scripts/         报告验证与跟踪脚本
tests/           自动化测试与测试夹具
```

`src/tools/a-share-mcp-is-just-i-need/` 为项目内使用的第三方 MCP 数据工具，其原始 README 和 MIT License 已保留。
