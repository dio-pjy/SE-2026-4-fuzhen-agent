# 建模源文件

本目录保存分析 / 设计模型的源文件，便于版本管理和核对命名一致性。

| 文件 | 类型 | 用途 | 渲染方式 |
|---|---|---|---|
| `use-case.puml` | PlantUML 用例图 | 需求说明 1.5 用例图的源文件 | PlantUML（VS Code 插件 / planttext.com / 本地 jar）导出 PNG / SVG |
| `dfd-level0.mmd` | Mermaid 数据流图（近似） | 需求说明 1.6 的数据流图源文件 | GitHub / mermaid.live 预览 |
| 其他 Mermaid 代码 | 架构图、状态图、时序图、ER 图 | 已内嵌在 `docs/02-软件设计说明.md` 中 | GitHub Markdown 自动渲染 |

## 提交前要求

1. 将用例图与数据流图**渲染为 PNG / SVG 并插入文档**，不能只留源文件；
2. 按所选建模方法核对符号：用例图使用用例椭圆、参与者小人、关联线；数据流图使用外部实体（方框）、加工（圆）、数据存储（平行线）与带名称的数据流箭头；
3. 图中名称必须与正文、需求编号、模块编号、测试用例编号一致；
4. 如需重绘，建议使用 draw.io / Visio，并保留源文件到本目录。

## 命名一致性

- 用例：`UC-01`–`UC-08`；
- 模块：`M-UI`、`M-DLG`、`M-NLU`、`M-LLM`、`M-SLOT`、`M-PLAN`、`M-CONFIRM`、`M-SAFETY`、`M-TOOL`、`M-CARD`、`M-LOG`、`M-DATA`；
- 工具：`T1` 预约、`T2` 日程、`T3` 出行、`T4` 家属通知；
- 需求：`FR-xx`、`NFR-xx`；测试：`TC-F-xx`、`TC-NF-xx`。
