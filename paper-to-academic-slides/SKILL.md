---
name: paper-to-academic-slides
description: 把用户提供的论文、模板或起始PPT转为可编辑、逐页有原文证据、经渲染与视觉复核的学术演示文稿；不是文献检索、论文写作或单纯科研绘图。
---

# 论文转学术幻灯片

## 何时使用

- **触发**：用户说“把这篇 PDF 做成 10 页组会 PPT，沿用 template.pptx，给出处”“将论文改成答辩幻灯片并保留图表证据”。
- **非触发**：只做“检索某主题近五年文献”、只“写论文引言/润色稿件”、只“画一张机制图/科研插图”，且不要求生成或修改 PPT。此时不要套用本流程。

科学叙事、证据取舍和图像身份由 agent 判断；脚本负责提取、组包和检查。**不得改写 `scripts/source_tool.py` 或 `scripts/deck_tool.py`，不得虚构检查结果、文件、视觉审阅或软件状态。**

## 预算与交付底线

评测预算为 **64 次请求 / 900 秒 / 16k tokens**。前 90 秒完成输入读取、初扫和 partial 结果；阅读与规划控制在约 35%，构建与自动检查约 25%，至少 25% 留给渲染、逐页目检和最终契约。至少预留 8 次请求与 3k tokens 处理失败及收尾。复用索引/检查报告，避免反复全目录扫描。650 秒冻结非必要润色，750 秒后只做阻断问题修复与复核。若预算不足，诚实交付 partial，不能跳过门禁。

所有中间文件放 **`/app/work`**，交付放 **`/app/output`**。以下命令中先把 `SKILL_DIR` 设为本 Skill 的绝对目录；`TEMPLATE`、`STARTING_DECK`、`DOC_ID` 必须来自实际输入或报告，不能照抄占位符。

## 执行顺序

### 1. 读取输入，立即写 contract-complete 的 partial

读取 `/input/case.json`、`/input/task.md`，并读取 `environment/resources.yaml`（若平台放在 `/input/environment/resources.yaml` 则读该路径），确认论文、真实模板/起始 deck、输出契约、页数与受众。case 中的 `output_contract` 是最终字段的唯一权威。

```bash
export SKILL_DIR=/absolute/path/to/paper-to-academic-slides
mkdir -p /app/work /app/output
# fields.partial.json 先写为 {"status":"partial"}
python "$SKILL_DIR/scripts/deck_tool.py" result \
  --case /input/case.json \
  --fields /app/work/fields.partial.json \
  --out /app/output/result.json \
  --status partial --reason "已开始；产物和门禁检查尚未完成"
```

`result` 会补齐契约缺失字段为 `null` 并记录 `run_status.null_reasons`。不得等最后才创建结果，也不得把“命令退出 0”误当成科学或视觉检查通过。

### 2. 扫描真实文件并读原文

```bash
python "$SKILL_DIR/scripts/source_tool.py" scan \
  --input /input --work /app/work/source --out /app/work/index.json
python "$SKILL_DIR/scripts/source_tool.py" show \
  --index /app/work/index.json --document "$DOC_ID" --page 1 --chars 6000
```

从 `index.json` 取真实 `document_id`、SHA-256、页码和提取状态；按需 `show` 相关页，不凭摘要或记忆补内容。PDF 文本依赖 Poppler `pdftotext`，工具不做 OCR。图像/PPTX 的 `hashed_only` 不是正文提取成功。

### 3. 检查真实模板与起始 deck

```bash
python "$SKILL_DIR/scripts/deck_tool.py" inspect \
  --pptx "$TEMPLATE" --out /app/work/template-inspect.json
# 仅输入含起始 deck 时再执行：
python "$SKILL_DIR/scripts/deck_tool.py" inspect \
  --pptx "$STARTING_DECK" --out /app/work/starting-deck-inspect.json
```

依据实际 layout 名称、占位符、母版、字体和已有页制定映射。只有模板时用 `mode=new`；修改起始 deck 时用 `mode=adapt`，并以 `edit_slide_index` 指定要编辑的**1-based 原页**。不要在 `adapt` 中假设未编辑页会消失。

### 4. agent 先写叙事，再写唯一统一 plan

先形成 problem → method → results → limitations 的论证线和 `talk_order`，再按 `references/plan-schema.md` 写一个 JSON。不要按 PDF 段落顺序机械切片，不维护第二套 plan 格式。

- 每个显示的事实和数字都能回溯到本页原文 quote；quote 必须是指定页连续原文，页码 1-based，bullet 的 evidence 下标 0-based。
- 原文未报告的局限就写“未报告”并放入 `open_issues`，不得用常见局限冒充作者结论。
- notes 写转场、强调和 Q&A，不复读幻灯片；科学不确定性与缺失图也写入 `open_issues`。

### 5. 裁图、看图，再跑 source 硬门禁

按论文实际版面选归一化 `X,Y,W,H`；坐标相对于整页，必须位于 0..1。需要整页时用 `0,0,1,1`。

```bash
python "$SKILL_DIR/scripts/source_tool.py" crop \
  --pdf /actual/paper.pdf --page 2 --box 0.10,0.20,0.80,0.55 \
  --out /app/work/figure1.png --dpi 200
python "$SKILL_DIR/scripts/source_tool.py" check \
  --index /app/work/index.json --plan /app/work/plan.json \
  --out /app/work/source-check.json
```

裁图会生成 `/app/work/figure1.png.json`，含源 PDF hash、页码、框、DPI 和图像 hash。裁后不得改图而不更新 sidecar。agent 必须打开裁图，与 PDF 页和 caption 对照，确认图号、面板、坐标轴及裁切完整性；文件名相同不代表图身份正确。

`check` 必须 **exit 0 且报告 `passed:true`** 才能 build；quote/page/number/notes/figure/sidecar/slide_count 任一失败都先修 plan 或来源。缺 sidecar 即使只给 warning，本 Skill 也视为阻断。图缺失不得拿相似图顶替。

### 6. 构建并渲染全部页面

模板新建：

```bash
python "$SKILL_DIR/scripts/deck_tool.py" build \
  --plan /app/work/plan.json --template "$TEMPLATE" \
  --out /app/output/deck.pptx --report /app/work/build.json --mode new
```

起始 deck 适配（`--template` 确实传起始 deck）：

```bash
python "$SKILL_DIR/scripts/deck_tool.py" build \
  --plan /app/work/plan.json --template "$STARTING_DECK" \
  --out /app/output/deck.pptx --report /app/work/build.json --mode adapt
```

```bash
python "$SKILL_DIR/scripts/deck_tool.py" render \
  --pptx /app/output/deck.pptx --outdir /app/work/render \
  --report /app/work/render.json
python "$SKILL_DIR/scripts/deck_tool.py" verify \
  --pptx /app/output/deck.pptx --plan /app/work/plan.json \
  --render-report /app/work/render.json --out /app/work/deck-verify.json
```

必须取得 **PDF + 每一页 PNG**，并同时确认 render、verify 的 JSON `passed:true`。核对 PDF 页数、PNG 数、实际幻灯片数与契约完全一致；还要读 build/verify 的 warning、字体替换、溢出、越界、变形、notes 与 package relationship 结果。

### 7. 每页视觉复核与最终结果

按 `references/output-and-review.md` 和 `assets/visual-review.template.json` 记录。agent 必须实际打开**最终 deck 渲染出的每张 PNG**，检查遮挡、溢出、字体、对齐、可读性、图比例和图身份；未看就 `checked:false`，不能批量预填通过。修改后重新 render，并复查受影响页及最终页数。

最后从 case 契约逐项填 `fields.final.json`，改用该 fields 文件运行同一 `result` 命令，并去掉 `--status partial` 与 partial `--reason`；只有 **source check + build/结构 verify + render + 全部视觉检查** 均通过，才在 fields 中写 `status=complete`。任一不可用或失败则保持 `partial`/`failed`，未交付字段为 `null` 并给具体 `--reason`，保留真实报告路径。

## 常见失败处理

| 情况 | 识别与处理 | 最终状态 |
|---|---|---|
| 加密、扫描件、文本过少或需 OCR | 看 index 的 `encrypted/no_text/little_text/unavailable` 与 problem；工具不 OCR。请求合法可文本版/解密版；不得凭页面图像编 quote，不能声称原文验证通过 | 未解决则 partial/failed |
| 缺图、caption 不匹配、裁切错误 | 查 figure/caption/page/sidecar；回原页重裁并目检，找不到就记 open issue，不替图 | 未解决则 partial |
| 模板占位符不足 | 回 inspect 结果换真实 layout/role，精简文字或调整 plan；不得改脚本伪造通过，build warning 需核实 | 结构或视觉不过则 partial |
| 字体缺失或替换 | 对照 inspect fonts、render `font_substitution_warnings` 与 PNG；优先沿用模板可用字体，不谎称已嵌入 | 影响可读性则 partial |
| renderer 不可用或 PDF/PNG 不全 | 保留 render 非零退出码和 `render_gap/failures`；不得用旧预览冒充本轮结果，也不能视觉通过 | partial/failed |
| 精确页数不符 | 修 plan 的 slides 数量、adapt 保留页或编辑映射，重新 build/render/verify；以实际 PPTX 页数为准 | 不一致不得 complete |
| 契约字段缺失 | 继续用 `deck_tool result` 补全；真实未知值为 null 并写 `null_reasons`，不能编造路径或检查结论 | partial，除非全部满足 |

命令退出码也要如实保留：source check/deck verify 的验证失败通常为 1，输入或调用错误可为 2；不要只凭进程“运行过”写成功。
