# 阅读01｜文献文档解析 Skill

这是本地重做的可执行 Harbor Skill。重点是**先交付实际 PDF 解析结果，再核验**，而不是让 Agent 先填写计划或适配一套自建固定答案格式。正式运行时读取真实 `case.json`、`task.md` 和 PDF；本目录不含正式案例、白板、预制答案或 benchmark 分数，也不需要仓库、网络或上传。

## 文件与复用方式

```text
SKILL.md                         # Agent 入口；正常案例仅 4 条命令
README.md                        # 接口、示例、依赖、限制和维护说明
resources/
  harbor_case.py                 # 官方 harbor_case.py 的原样副本
  pdf_parse.py                   # 实际 PDF 后端、版面分析和三件套输出
  verify_parse.py                # 独立完整性/来源/状态/契约检查
  selftest.py                    # 可执行正向、负向与 OCR 缺口测试
  examples/
    synthetic_case.json           # 明确 SYNTHETIC 的输入契约
    synthetic_task.md             # 明确 SYNTHETIC 的任务
```

`harbor_case.py` 专用于官方 `inspect/finalize`；解析器和校验器复用它的 `contract_fields`，不维护另一套固定 `output_contract`。其他代码可直接作为标准库脚本复用。临时自测文件自动删除。

## 环境与依赖

- Python 3.8+；分析、定稿、校验、自测代码只使用 Python 标准库。
- 实际 PDF 解析至少需要镜像中已有的一种后端：
  - **`pdftotext`**：默认优先，调用 `-bbox-layout -enc UTF-8`，从 XHTML 的页、块、行、word 和坐标重建块；
  - **可选 PyMuPDF (`fitz`)**：只有已经安装时才可用，增加字符/字体、原生表格和嵌入图像清单。
- 不安装第三方包，不调用网络、凭据、OCR 服务或 LLM API。没有后端、加密文件或后端报错都会写入失败产物和原因。

## 正式案例调用

平台安装后 `SKILL_DIR=/skills/weekly-skill`。正常工作流严格为四条命令：

```bash
python "$SKILL_DIR/resources/harbor_case.py" inspect \
  --case /input/case.json --task /input/task.md --out /app/work/context.json

python "$SKILL_DIR/resources/pdf_parse.py" \
  --pdf "/input/实际文件.pdf" --case /input/case.json --task /input/task.md \
  --outdir /app/output

python "$SKILL_DIR/resources/harbor_case.py" finalize \
  --case /input/case.json --task /input/task.md --output-dir /app/output

python "$SKILL_DIR/resources/verify_parse.py" \
  --outdir /app/output --case /input/case.json --task /input/task.md
```

第 2 条后立即读三份产物并完成 `task.md` 要求的实际问答、翻译、提取或结构化，再执行第 3 条。PDF 路径来自 inspect 的真实清单。已有 fitz 且需要其增强能力时，第 2 条可加 `--backend fitz`；显式 `--backend pdftotext` 可禁用自动回退。

`finalize` 返回 1 表示官方字段仍有 `null`，不是脚本崩溃，也不是可伪报的成功。此时可交付结构完整的 `partial`，但必须保留未决字段和原因。校验通过只证明交付完整性和可回查性，不替代科研内容复核。

## 输出说明

### `paper.md`

- 每个纳入块前有一行 `<!-- provenance: {...} -->`，含 `block_id/page/bbox/kind/role/column/order/source`。
- 块文本按全局 `order` 出现且恰好一次；重复页眉页脚从正文省略，但在 map 中保留原文。
- pdftotext 后端的 word 字符不变，词间空格和换行是重建值，因此不声称保留物理空白。

### `parse-map.json`

| 字段 | 内容与边界 |
|---|---|
| `document` | PDF 文件名/SHA-256、后端、页数、页尺寸、栏与 gutter、阅读顺序、覆盖统计、任务哈希 |
| `metadata` | 观察文本中的标题候选、显式作者、单位候选、DOI、摘要、关键词及来源块 |
| `blocks` | 全部观察块、精确文本、页/bbox、角色、栏、顺序、纳入状态和排除理由 |
| `sections/captions/footnotes` | 来自观察文本的章节、图表题注和脚注候选，均回指块 |
| `tables/figures` | fitz 可用时的原生行/单元格和图像；题注只在保守条件下链接，不跨页猜合并 |
| `formulas` | 含数学符号或等号的候选行、块级 bbox；没有直接来源时 `latex=null` |
| `references` | References/参考文献标题后的观察块；保持块粒度 |
| `document.ocr` | `required/available/used/pages/reason`；本版本从不把未执行 OCR 写成已执行 |
| `boundary/run_status` | 观察与推断的边界、未执行动作、限制、警告、错误和未决页 |

### `result.json`

解析器先写入正确 `case_id`、产物路径、来源、不确定性、变更记录以及官方契约的每个键。Agent 按实际任务填充这些键，不能用一个自定义固定合同替换它们。建议每条任务证据使用：

```json
{
  "field": "official_field_name",
  "page": 2,
  "block_id": "p0002-b0003",
  "bbox": [50.0, 120.0, 250.0, 140.0],
  "excerpt": "PDF 中实际观察到的原文片段"
}
```

表格、图和公式可分别用 `table_id`、`figure_id`、`formula_id`，同时给页码和块来源。`null` 表示未解决，不表示“材料证明没有”。官方 finalize 会生成 `artifacts` 文件哈希、`input_provenance`、`contract_complete` 和 `unresolved_contract_fields`。

## 方法与适用范围

1. **页眉页脚**：比较顶部/底部 12% 区域的空白折叠指纹；达到跨页重复阈值后排除正文，但不删除原块。
2. **双栏顺序**：从左右块几何间隔估计 gutter；宽块或跨 gutter 块作为跨栏边界；每个横带内先左栏后右栏，栏内按纵坐标。
3. **结构元素**：标题优先首页显著字体（fitz）或首个合适块；编号/常见章节名形成层级；图/表题注、底部标记脚注和公式均为保守候选。
4. **核验**：校验器逐字比较 Markdown 与 map，检查来源序列、覆盖计数、结构回指、OCR 状态、官方字段、case ID、任务哈希及 finalize 产物哈希。

适合有文字层的中英文科研 PDF、常见单栏/双栏提取、结构定位和后续阅读任务。它不是完整版面识别系统，也不理解图表或公式的科学含义。

## 最小 SYNTHETIC 示例

输入是 `resources/examples/synthetic_case.json`、`synthetic_task.md`，以及 `selftest.py` 在临时目录用标准库生成的两页双栏 **真实 PDF**。PDF 故意先绘制右栏再绘制左栏，并带重复页眉页脚。它不是正式案例。

```bash
python resources/selftest.py
```

任务完成后的**合成示意片段**如下；实际自测还会 finalize、校验并删除临时输出：

```json
{
  "_notice": "SYNTHETIC 示例，不是正式案例结果",
  "case_id": "synthetic-two-column",
  "status": "success",
  "title": "Synthetic Column Study",
  "page_count": 2,
  "paper_md": "paper.md",
  "parse_map": "parse-map.json"
}
```

本地工作副本于 2026-11-29 实测：**17 项检查通过**，使用可用的 `pdftotext.bbox-layout` 解析真实临时 PDF；覆盖正向端到端、空字段伪成功拒绝、case ID 不匹配拒绝和 OCR 缺口 `partial`。这不是固定官方案例成绩。

## 自查与维护

- 修改解析器后运行 `python resources/selftest.py`，再对目标 PDF 运行四条正式命令。
- 若检查失败，保留现场并修复文本、来源、状态或真实任务字段；不要降低校验标准。
- 新增后端时记录实际后端名称和能力边界，保持无后端时三件套失败输出。
- 保持 `harbor_case.py` 与提供方原件逐字节一致；官方适配器升级时同步替换并重跑自测。

## 已知限制

- 三栏以上、复杂跨栏浮动体、纵向文本、边注、跨页段落/续表和变化页码可能需人工复核；几何顺序是推断而非保证。
- pdftotext 路径不提供原生表格单元格或图像清单；`tables/figures` 为空不等于论文没有这些对象。题注仍可作为文本候选保留。
- 无 OCR 集成；扫描页明确未决。完全无可用文本时为 `failed`，部分页可读时为 `partial`。
- 标题、作者、单位、章节、题注、脚注、参考文献粒度和公式候选可能漏检/误检；公式不自动转 LaTeX，表格不猜空格或合并单元格。
- 本地未安装 fitz，因此其可选增强分支未在本次自测中实测；默认 pdftotext 端到端路径已实测。
- 此副本按用户要求仅本地保存，未创建仓库、未上传，因此不包含 GitHub 链接或附加分材料。
