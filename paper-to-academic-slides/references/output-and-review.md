# 输出契约与视觉复核

## 默认输出映射

`/input/case.json` 的 `output_contract` 优先；下表只是常见字段映射，不替代实际 case。所有路径必须指向本轮真实存在的文件，目录中不能混入旧 run 的 PNG。

| 契约概念/常见字段 | 应填内容 | 通过依据 |
|---|---|---|
| `status` | `partial` / `failed` / `complete` | complete 需四部门禁全过 |
| `deck` / `pptx` | 最终可编辑 PPTX 绝对路径 | build 成功，verify `passed:true` |
| `pdf` | 最终渲染 PDF 绝对路径 | render 报告存在且页数等于 deck |
| `previews` / `png` | **全部**最终 PNG 路径数组 | 数量等于 PDF/deck 页数且逐页看过 |
| `source_check` | `source_tool check` 报告路径 | 退出 0，`passed:true`，无未解决 sidecar warning |
| `deck_check` / `verify` | 带 render-report 的 verify 报告路径 | 退出 0，`passed:true` |
| `render_check` / `render` | render 报告路径 | 退出 0，`passed:true`，renderer/pdf_pages/png 为实际值 |
| `visual_review` | 下述审阅 JSON 路径 | 每页 checked，图身份确认，overall_passed true |
| 其他 case 专属字段 | 按 case 语义填真实产物/摘要 | 不从本表猜字段含义 |

`deck_tool result` 会从 case 递归寻找 `output_contract`，接受 fields JSON 对象或 `{"fields": {...}}`，保留并合并已有结果，且从 case 的 `case_id`/`id` 填 `case_id`。缺失必需字段自动写为 `null`，原因进入 `run_status.null_reasons`。`run_status` 还记录 status、uncertainty、changes 和工具生成时间。

开始时应立即写 partial；之后每次真实进展都可更新。**`--status complete` 只是结果写入参数，不会替 agent 做科学、渲染或视觉判断。** 若字段仍有 null，必须保持 partial 并给原因；不得为消除 null 编造路径、摘要或检查结果。

## 两个 evidence 文件不要混淆

1. **裁图 sidecar**：`source_tool crop --out figure1.png` 生成 `figure1.png.json`，证明源 PDF hash、页码、normalized box、DPI、像素框和输出图 hash。
2. **deck 证据映射**：`deck_tool build --out /app/output/deck.pptx` 自动生成 `/app/output/deck.evidence.json`，即去掉 `.pptx` 后加 `.evidence.json`。其 `format` 为 `page-evidence-map-v1`，含 meta、narrative、逐页 evidence/figures/notes/open_issues 和最终 `deck_sha256`。

deck 证据映射不是视觉检查，也不能替代 figure sidecar。重建 deck 后应确认映射的 deck hash 与最终文件一致。

## `visual_review.json` 结构

从 `assets/visual-review.template.json` 复制后填写。模板中的 false/null/空数组都表示**尚未审阅**，不是默认通过。

```json
{
  "schema_version": "visual-review-v1",
  "synthetic_example": false,
  "deck": {"path": "", "sha256": ""},
  "template": {"path": "", "sha256": "", "mode": "new"},
  "render": {
    "report_path": "",
    "report_sha256": "",
    "renderer": "",
    "renderer_version": "",
    "pdf_path": "",
    "pdf_sha256": "",
    "png_count": 0,
    "fonts": [],
    "font_substitution_warnings": []
  },
  "slides": [
    {
      "index": 1,
      "png": "",
      "checked": false,
      "issues": [],
      "figure_identity_confirmed": null
    }
  ],
  "change_log": [],
  "self_check": {
    "all_final_pngs_opened": false,
    "slide_pdf_png_counts_match": false,
    "no_blocking_visual_issues": false,
    "all_figure_identities_checked": false,
    "hashes_match_final_artifacts": false
  },
  "overall_passed": false,
  "reviewer_note": ""
}
```

### 逐页判定

- `slides[]` 与最终 PNG 一一对应，`index` 为 1-based，`png` 是本轮实际打开的文件路径。
- 只有 agent 实际看过该 PNG 后才把 `checked` 设为 true。issues 用具体文字记录位置、严重性和现象，例如“标题第二行被裁切”；无问题才是空数组，不能写“应该正常”。
- 无论文图的页面 `figure_identity_confirmed:null`；有图页面必须在裁图、caption 和最终 PNG 对照后才能为 true，错误/无法确认为 false。有图页的 null 与 false 都阻断通过。
- 检查文字溢出/遮挡、字体替换与乱码、对齐和留白、图表比例与分辨率、图号/面板身份、结论是否被视觉元素夸大。
- `overall_passed:true` 的必要条件：最终 deck/render hash 一致，页数一致，每页 checked，全部有图页身份 true，无未解决阻断问题，五项 self_check 均真实成立。非阻断问题也必须留在 issues。

### 字体、renderer、模板 hash 与变更日志

从真实报告复制，不猜测：模板 hash 用 inspect/build 的 hash；renderer/version、字体替换 warning 用 render 报告；字体集合用 inspect 的 fonts；deck/PDF hash 由最终文件计算。若工具没有提供某值，保留空值并在 reviewer_note 说明“未获得”，不能填“无问题”。

`change_log` 每项建议为 `{"slide_index":3,"change":"缩短标题并重新裁图","reason":"原标题溢出","rechecked":true}`。只有修改后重新 render 并实际查看最终 PNG，`rechecked` 才能为 true。任何后续 rebuild 都可能改变 deck hash，旧审阅不能自动沿用。

## 最终自检清单

- [ ] result.json 从任务开始就存在，早期 partial 的契约字段齐全，null 有原因。
- [ ] plan 只有一个 schema；source hash、逐页连续 quote、页码、数字、notes 与精确页数均通过 source check。
- [ ] 每幅论文图有有效 crop sidecar，且已对照源页确认图身份。
- [ ] build 使用真实 template/starting deck，mode 正确，evidence map 与最终 deck hash 一致。
- [ ] PDF、全部 PNG、PPTX 页数一致；verify 带 render report 且通过。
- [ ] 每张最终 PNG 都实际打开审阅，问题与再检查写入 visual_review。
- [ ] result 中所有字段来自真实产物；任一 source/deck/render/visual 门禁未过就不标 complete。
