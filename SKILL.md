---
name: weekly-skill
description: 解析科研 PDF 并回答实际 task.md：用 pdftotext 或可选 fitz 生成带页码、bbox、块 ID 的 paper.md、parse-map.json，完成官方案例 output_contract 的 result.json，保留双栏顺序、页眉页脚处理、结构候选和诚实 OCR/失败状态。
---

# 阅读01｜文献文档解析

## 交付目标

直接处理真实 `/input/case.json`、`/input/task.md` 与 `/input/` 中实际 PDF，不根据文件名或领域标签猜内容，不先填复杂 JSON 计划。先把可交付文件写全，再检查。正常工作流只有下列 **4 条命令**；阅读、判断和编辑由 Agent 在命令之间完成。

最终 `/app/output` 必须有：

- `paper.md`：按阅读顺序排列的观察文本；每块有页码、bbox、块 ID、栏和后端来源。
- `parse-map.json`：全部块（含被排除页眉页脚）、元数据、章节、题注、脚注、表格、公式、图、参考文献、OCR 缺口和边界。
- `result.json`：正确 `case_id`、实际任务结果、证据、状态、不确定性、变更记录、官方契约全部字段和真实产物清单。

## 四条命令工作流

以下 `SKILL_DIR=/skills/weekly-skill` 是平台安装路径，不是作者机器路径。

### 1. 检查真实输入

```bash
python "$SKILL_DIR/resources/harbor_case.py" inspect --case /input/case.json --task /input/task.md --out /app/work/context.json
```

同时亲自读取原 `case.json`、`task.md` 和生成的 `context.json`。从 `input_files` 找实际 PDF，并记录官方 `output_contract_fields`；不要假定 PDF 文件名或任务类型。

### 2. 立即解析 PDF 并写出三份产物

```bash
python "$SKILL_DIR/resources/pdf_parse.py" --pdf "/input/实际文件.pdf" --case /input/case.json --task /input/task.md --outdir /app/output
```

默认 `auto` 优先调用已有 `pdftotext -bbox-layout`，不可用时尝试已有 fitz；不安装依赖。已有 PyMuPDF 时可加 `--backend fitz` 获取字符/字体、原生表格与图像清单。进程失败时也会尽量留下 `failed` 三件套，读取错误而非重写成成功。

### 3. 完成实际任务并定稿官方契约

先读 `task.md`、`paper.md`、`parse-map.json` 和刚生成的 `result.json`。解析器只负责 PDF；若任务要求翻译、问答、提取、核验或知识结构化，Agent 必须现在完成，而不是只交全文。

- 按原 `case.json` 的 `output_contract` 逐字段填写 `result.json`，不得另建固定自定义契约替代。解析器已为官方字段建立键；未观察或无法判断的值保留 `null` 并解释。
- 关键结论在 `sources` 中给出 `field/page/block_id/bbox/excerpt`（按任务需要取舍），块文本必须能在 `parse-map.json` 回查。表格给 `table_id/page`，图给 `figure_id/page`，公式给 `formula_id/block_id`。
- 在 `uncertainty` 写明未报告、冲突、乱码、 OCR 和推断边界；在 `change_records` 追加实际编辑。不要把候选标题、公式或章节当成确定事实。
- 所有字段完成且 PDF 无未决页/错误时，将 `result.status` 设为 `success`；否则设为 `partial` 或 `failed` 并说明人工接管位置。`parse-map.run_status.status` 表示 PDF 提取状态，不用于伪装任务完成。
- 不改字“修复”原文，不删除来源，不用示例代替正式案例答案。

然后执行原样提供的官方适配器：

```bash
python "$SKILL_DIR/resources/harbor_case.py" finalize --case /input/case.json --task /input/task.md --output-dir /app/output
```

退出 1 表示仍有官方字段为 `null`；这不是可忽略的成功。保留诚实的 `partial`，不得编值消错。适配器会绑定产物、计算哈希和输入来源。

### 4. 独立检查

```bash
python "$SKILL_DIR/resources/verify_parse.py" --outdir /app/output --case /input/case.json --task /input/task.md
```

`VERIFY PASS` 表示结构、逐块原文覆盖、来源、产物哈希、状态与官方字段完整，不代表科学答案自动正确。失败时修复真实产物再定稿/复检；若为材料限制，交付可验证的 `partial/failed`，不要绕过规则。

## 解析与证据规则

- **逐字与覆盖**：pdftotext 保留观察到的 word 文本，仅重建词间空格和换行；fitz 使用字符。`paper.md` 的纳入块与 map 精确一致，不擅自 Unicode/大小写/标点规范化。
- **页眉页脚**：顶部/底部 12% 的跨页重复指纹可从正文排除，但原文、页码、bbox 和排除理由仍留在 map；逐页变化页码不会被此规则猜删。
- **双栏/跨栏**：由几何间隔识别左右栏，跨栏块切断分栏带，带内先左后右、栏内先上后下。复杂布局须对照原 PDF 复核。
- **结构**：章节、题注、脚注、标题、单位与公式候选均来自观察文本并回指块。原生表格保留 `null` 单元格；无直接来源时公式 `latex=null`，不猜跨页续表或 LaTeX。
- **OCR/异常**：脚本不执行 OCR。无文字层页进入 `document.ocr.pages`，部分可读则 `partial`，完全无可交付文本则 `failed`。加密、后端失败、无文本和任务未决分别记录，不相互掩盖。

## 自测与示例

`resources/selftest.py` 临时生成明确标记 **SYNTHETIC** 的两页双栏真实 PDF，跑通 inspect → parse → 任务字段完成 → finalize → verify，并测试空字段伪成功、案例 ID 不匹配和 OCR 缺口。它不包含正式案例答案。

```bash
python "$SKILL_DIR/resources/selftest.py"
```

接口、合成示意输出、适用范围和维护限制见 `README.md`。
