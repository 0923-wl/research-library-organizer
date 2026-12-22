# 统一 plan 格式

只使用下面这一种 JSON。它同时驱动原文检查、PPTX 组装、证据映射和页数检查；不要另建“内容大纲”“构建配置”等平行 schema。

```json
{
  "meta": {
    "title": "演示标题",
    "source_documents": ["实际源文件的64位sha256"],
    "narrative": {
      "problem": {"statement": "要解决什么问题，为什么重要"},
      "method": {"statement": "方法和研究设计的主线"},
      "results": {"statement": "证据支持的主要结果及适用范围"},
      "limitations": {"statement": "原文报告的局限；未报告则明确未报告"},
      "talk_order": ["problem", "method", "results", "limitations"]
    },
    "constraints": {
      "audience": "实际受众",
      "duration_minutes": 12,
      "max_slides": 12,
      "slide_count": 12
    }
  },
  "slides": [
    {
      "index": 1,
      "role": "content",
      "layout": "inspect报告中的真实layout名称、part或序号；自动选择时为null",
      "edit_slide_index": null,
      "title": "本页标题",
      "claim": "本页唯一核心论断",
      "subtitle": "可选副标题",
      "bullets": [
        {"text": "有证据支撑的短句", "level": 0, "evidence": [0]}
      ],
      "evidence": [
        {
          "document": "可选：索引中的document_id、sha256、路径或文件名",
          "type": "pdf_text",
          "locator": "章节、表或段落的人类可读定位",
          "page": 1,
          "quote": "指定页上的连续逐字原文",
          "note": "解释证据与论断的关系，不补充新事实"
        }
      ],
      "figures": [
        {
          "document": "可选：与evidence.document相同的选择规则",
          "paper_ref": "Figure 1",
          "page": 2,
          "image": "相对于本plan目录的figure1.png",
          "caption_quote": "指定页上包含图注文字的连续逐字原文",
          "caption_note": "实际裁图和图身份的简短来源说明"
        }
      ],
      "caption": "幻灯片上可选的短图注，不制造新事实",
      "notes": "给演讲者的转场、强调与问答提示，不复读页面",
      "number_explanations": {},
      "open_issues": []
    }
  ],
  "open_issues": [],
  "decisions": [
    {"decision": "实际作出的叙事或模板决策", "reason": "理由与约束"}
  ]
}
```

## 字段语义与硬约束

### meta 与叙事

- `source_documents` 只放 scan 索引中真实文件的 SHA-256，不放文件名代替 hash。`document` 省略时在该 hash 集合中匹配；多文档同名或同页内容相近时应显式填写。
- 四个 narrative 元素都必须是含非空 `statement` 的对象，`talk_order` 是非空数组。先确定论证线，再决定每页 claim 和证据；**不是把 PDF 段落依次切成幻灯片**。
- `max_slides` 是上限，`slide_count` 是精确页数；任务给定哪个就真实填写哪个，二者同时存在时必须都满足。slides 的 `index` 采用连续 1-based 顺序。
- 局限必须区分“作者报告”“agent 基于原文边界的谨慎表述”和“原文未报告”。原文未报告时，在 statement/open_issues 明说未报告，不把常见局限伪装成作者结论。

### 每页内容与证据

- `role` 常用 `title/content/figure/two_column/section`，但 layout 是否适合以 inspect 的真实占位符为准。
- `title`、`claim`、`subtitle`、bullet 和图注是显示内容；每条 bullet 的 `evidence` 是本页 `evidence` 数组的 **0-based** 下标，不是页码，也不是全局证据编号。
- `evidence` 每页至少一条。`page` 为 **1-based**；`locator` 必须可读；`quote` 必须非空且能在指定页找到。
- **逐字 quote 规则**：复制连续原文，不改写、不拼接相距很远的句子、不凭记忆修正语法或数字。工具仅做 Unicode/连字符兼容及空白归一化后匹配，这不授权释义。跨行但语义连续的原文可按原顺序复制；省略内容就不能冒充连续 quote。
- `note` 只解释关联、范围与不确定性，不是绕过 quote 的第二证据栏。
- 幻灯片上出现的每个数值 token 必须出现在本页 evidence/caption quote 中，或在 `number_explanations` 中以相同 token 为键说明。**禁止 remembered numbers**：样本量、年份、百分比、P 值等科研数值不能靠 explanation 洗白；若属于派生的页码/结构性计数，说明计算依据，否则回到原文找证据或删除。
- 结果数值保持原文精度和适用范围，不自行换算后仍称逐字引用，不把验证集表现写成临床效能。

### 图与 sidecar 来源

- `paper_ref`（如 `Figure 1`）与 `caption_quote` 必须同时在指定 PDF 页匹配；`image` 相对路径以 plan 所在目录解析。
- 每个实际论文图都应由 `source_tool crop` 生成，并保留 `<image>.json` sidecar。sidecar 的 `source_pdf_sha256` 必须在 `meta.source_documents`，`page` 必须与 figure.page 相同，`output_sha256` 必须等于当前图像 hash。
- 裁图后如果编辑了像素，旧 sidecar 即失效；不要手工伪造 hash。应重新从源页生成可证明来源的裁图。check 对缺 sidecar 可能只 warning，但本 Skill 仍要求阻断。
- 自动 hash/quote 检查不能确认图身份。agent 还要对照源页看图号、面板、坐标轴、单位和 caption，确认没有裁掉关键标记或错用同名文件。

### 模板映射与演讲备注

- `layout` 可填 inspect 报告中的真实序号、part、名称或 basename；`null` 表示按 role 自动回退，回退 warning 仍需审阅。
- `mode=new` 只保留模板母版/layout/theme，移除模板原 slides，通常令 `edit_slide_index=null`。
- `mode=adapt` 时 `edit_slide_index` 是起始 deck 的 **1-based 页码**；越界/无效会追加新页并 warning。未编辑旧页会保留，因此必须核对精确页数。
- `notes` 写“下一页为何出现”“本句应强调什么”“Q&A 如何回答及回看哪条证据”，不要复制标题、claim 和 bullets。工具会把证据定位附加到备注，但仍要求 notes 非空且与页面文本有区别。
- 本页和全局 `open_issues` 记录未解决的来源、图像、模板或外推问题；`decisions` 记录真实选择及理由，不记录未发生的操作。
