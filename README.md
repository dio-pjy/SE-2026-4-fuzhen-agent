# 面向银发群体的复诊事项协同办理智能体

> 软件工程学实验课程作业 · 2026 · 第 4 组  
> 建议仓库名：`SE-2026-4-fuzhen-agent`  
> 当前阶段：🚧 骨架 v0.1（需求 / 设计初稿 + 最小可运行界面）

> **第一次打开请先看**：[提交前自检清单（按 20 个评分项）](docs/提交前自检清单.md)。

## 1. 项目简介

本项目是一个**本地运行**的“复诊事项协同办理”智能体原型。老年用户用自然语言（文字，后续支持模拟语音）描述复诊需求后，智能体主动补全必要信息，将需求拆解为预约查询、时间选择、材料准备、日程冲突检查、出发时间建议、复诊提醒、家属通知等任务，调用**本地模拟工具**执行，并在关键操作前获得用户明确确认；同时处理无号、冲突、工具失败等异常，提供大字号、高对比度、一次一问的适老化交互和办理结果事项卡片。

**服务边界**：本系统只做复诊事务协同，不提供疾病诊断、药品推荐、用药剂量调整、检查结果解读或替代医生决策；遇到紧急情况优先提示联系急救服务并停止普通预约流程。

**重要说明**：医院预约、日程、出行、家属通知均为**本地模拟**，不连接真实医院、地图、短信或即时通信平台；仓库中的医院、医生、用户、家属数据均为虚构示例。

## 2. 团队成员与分工

| 成员 | GitHub 账号 | 角色 | 主要工作 | 详细记录 |
|---|---|---|---|---|
| （组长姓名待填写） | （待填写） | 组长 / 需求与开发负责人 | 需求分析、总体设计、核心开发、测试、部署、文档统稿 | 附录 C |
| （组员姓名待填写） | （待填写） | 评审人 / 验收与文档 | PR 评审、用户手册评审、Demo 验收、部署复现验证 | 附录 C |

> ⚠️ 作业要求每组 4–6 人。若老师确认允许 2 人组，按实际情况填写；若不允许，请尽快补足成员，并给每名新成员安排**可核查的小贡献**（如评审 1 个 PR、复现部署、执行测试并截图）。
>
> **所有 PR 合并必须由另一名成员评审并留下意见，不能自审自合。**

## 3. 技术栈

| 层次 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.11+ | 团队熟悉的语言，DeepSeek 代码生成质量高 |
| 界面 | Streamlit | 单仓库内快速搭建 Web 界面，便于大字号、高对比度适老化样式 |
| 大模型 | DeepSeek（OpenAI 兼容接口） | 负责口语需求理解与回复措辞；未配置 API Key 或调用失败时由规则引擎兜底 |
| 数据 | JSON 模拟数据（后续可迁移 SQLite） | 无需真实外部服务，便于本地复现与演示 |
| 测试 | pytest | 自动执行数据校验、工具契约、流程测试 |
| 协作 | Git + GitHub | 分支、Issue、PR、评审、AI 使用记录全程留痕 |

## 4. 项目架构

```mermaid
flowchart TB
    U["老年用户"] --> UI["M-UI 适老化界面（Streamlit）"]
    UI --> DLG["M-DLG 对话编排 / 状态机"]
    DLG --> NLU["M-NLU 需求理解"]
    NLU --> LLM["M-LLM DeepSeek 适配层"]
    NLU -.-> RULE["规则引擎兜底"]
    DLG --> SLOT["M-SLOT 信息补全"]
    DLG --> PLAN["M-PLAN 任务计划"]
    DLG --> CONFIRM["M-CONFIRM 确认管理"]
    DLG --> SAFETY["M-SAFETY 安全护栏"]
    DLG --> TOOL["M-TOOL 工具路由"]
    TOOL --> T1["预约工具（模拟）"]
    TOOL --> T2["日程工具（模拟）"]
    TOOL --> T3["出行工具（模拟）"]
    TOOL --> T4["家属通知工具（模拟）"]
    T1 --> DATA[("M-DATA 本地模拟数据")]
    T2 --> DATA
    T3 --> DATA
    T4 --> DATA
    DLG --> LOG["M-LOG 调用记录"]
    DLG --> CARD["M-CARD 事项卡片"]
    CARD --> UI
    LOG --> UI
```

模块编号与职责详见 [docs/02-软件设计说明.md](docs/02-软件设计说明.md)。

## 5. 开发计划

| 里程碑 | 内容 | 建议时间 |
|---|---|---|
| M1 需求与流程 | 仓库初始化、需求评审、FR/NFR、用例规约、数据字典 | D1–D2 |
| M2 设计 | 架构 / 模块 / 数据 / 接口 / UI / 安全设计，代码骨架 | D2–D3 |
| M3 迭代开发 | 智能体编排、4 类模拟工具、确认、异常、适老化界面、事项卡片 | D3–D6 |
| M4 测试与交付 | 测试执行、缺陷回归、Demo 录屏、手册、附录、统稿自检 | D7–D9 |

具体任务与验收标准见 [docs/ISSUES.md](docs/ISSUES.md)（按该清单在 GitHub 建 Issue 与 Milestone）。

## 6. 快速开始

```powershell
# 1. 进入仓库目录
cd SE-2026-4-fuzhen-agent

# 2. 创建并激活虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. 安装依赖
pip install -r requirements.txt

# 4. 配置（可选：不配置也可使用降级模式；切勿提交 .env）
Copy-Item .env.example .env
# 在 .env 中填写 DEEPSEEK_API_KEY=你的密钥

# 5. 启动
streamlit run app.py
```

浏览器打开 <http://localhost:8501>。当前版本仅展示界面骨架，完整流程待实现。

## 7. 仓库与协作规范

**分支**

| 分支 | 用途 |
|---|---|
| `main` | 仅最终可交付版本；必须通过 PR 合并，禁止直接推送 |
| `dev` | 开发集成分支；功能完成并经评审后合入 |
| `feature/<模块名>` | 功能开发分支，从 `dev` 拉取，如 `feature/slot-filling` |
| `bugfix/<问题>` | 缺陷修复分支 |

**Commit 格式**：`[模块] 功能描述/修复内容`，例如 `[plan] 生成复诊办理计划`、`[ui] 修正确认卡片字号`。

**PR 规则**

- 一个 PR 对应一个 Issue，标题与内容说明变更范围；
- 至少 1 名其他成员评审（Approve）并留下实质意见后才能合并；
- 涉及需求、设计变更时同步更新文档；
- 不得提交 `.env`、API Key、真实个人 / 医疗数据。

**Issue 规则**：按 `docs/ISSUES.md` 建立，标签建议：`requirement`、`design`、`dev`、`test`、`docs`、`ai`、`demo`。

## 8. 目录结构

```text
SE-2026-4-fuzhen-agent/
├─ app.py                     # Streamlit 入口（骨架）
├─ requirements.txt
├─ .env.example               # 环境变量模板（真实 .env 不入库）
├─ README.md
├─ docs/
│  ├─ 01-需求规格说明.md
│  ├─ 02-软件设计说明.md
│  ├─ 03-测试说明.md
│  ├─ 04-用户使用手册.md
│  ├─ 05-项目部署手册.md
│  ├─ 附录A-需求追溯矩阵.md
│  ├─ 附录B-AI使用记录.md
│  ├─ 附录C-个人贡献记录.md
│  ├─ 附录D-参考文献.md
│  ├─ ISSUES.md               # GitHub Issue 清单
│  ├─ DEMO脚本.md             # 演示脚本
│  └─ diagrams/               # 用例图、DFD 等建模源文件
├─ ai-logs/                   # AI 辅助开发的真实记录（开发过程）
├─ evidence/                  # 测试 / 演示截图与计时记录
├─ src/
│  ├─ config.py               # 配置加载
│  ├─ llm.py                  # DeepSeek 适配层
│  └─ mock_data/              # 虚构模拟数据
├─ tests/
├─ .github/
│  ├─ pull_request_template.md
│  ├─ ISSUE_TEMPLATE/task.md
│  └─ workflows/ci.yml
└─ .gitignore
```

## 9. 文档索引

| 交付物 | 文件 |
|---|---|
| 需求规格说明 | [docs/01-需求规格说明.md](docs/01-需求规格说明.md) |
| 软件设计说明 | [docs/02-软件设计说明.md](docs/02-软件设计说明.md) |
| 测试说明 | [docs/03-测试说明.md](docs/03-测试说明.md) |
| 用户使用手册 | [docs/04-用户使用手册.md](docs/04-用户使用手册.md) |
| 项目部署手册 | [docs/05-项目部署手册.md](docs/05-项目部署手册.md) |
| 附录 A 需求追溯矩阵 | [docs/附录A-需求追溯矩阵.md](docs/附录A-需求追溯矩阵.md) |
| 附录 B AI 使用记录 | [docs/附录B-AI使用记录.md](docs/附录B-AI使用记录.md) |
| 附录 C 个人贡献记录 | [docs/附录C-个人贡献记录.md](docs/附录C-个人贡献记录.md) |
| 附录 D 参考文献 | [docs/附录D-参考文献.md](docs/附录D-参考文献.md) |
| 提交前自检清单 | [docs/提交前自检清单.md](docs/提交前自检清单.md) |
| GitHub Issue 清单 | [docs/ISSUES.md](docs/ISSUES.md) |
| Demo 演示脚本 | [docs/DEMO脚本.md](docs/DEMO脚本.md) |

> 最终提交时，按《项目开发模板.docx》将上述章节与附录合并为**一份《项目开发文档》**（Markdown 或 doc/docx）。
