# 可重复的最小示例（非正式案例）

本例由 `make_example.py` 生成三页 **SYNTHETIC** 论文、四页统一 plan 和 Figure 1 裁图。它不是官方 case，也不是真实研究。仓库不附带第三方模板；把 `TEMPLATE` 换成**用户自己提供且有权使用的真实 template.pptx**。需要 Python 3.8+ 与 Poppler（`pdftotext`、`pdftoppm`）；渲染另需 LibreOffice 或 Windows PowerPoint。

在 Skill 根目录执行（POSIX shell）：

```bash
export SKILL_DIR="$PWD"
export TEMPLATE=/absolute/path/to/user-supplied/template.pptx
export WORK=/app/work/synthetic-example
export OUT=/app/output/synthetic-example
mkdir -p "$WORK" "$OUT"

# 生成 synthetic paper.pdf、case/plan JSON、figure1.png 和 figure1.png.json
python "$SKILL_DIR/examples/make_example.py" --outdir "$WORK"

# 立即创建字段齐全的早期 partial；不是最终结果
printf '%s\n' '{"status":"partial"}' > "$WORK/fields.partial.json"
python "$SKILL_DIR/scripts/deck_tool.py" result \
  --case "$WORK/case.example.json" --fields "$WORK/fields.partial.json" \
  --out "$OUT/result.json" --status partial \
  --reason "synthetic example: build and checks not completed"

python "$SKILL_DIR/scripts/source_tool.py" scan \
  --input "$WORK/paper.pdf" --work "$WORK/source" --out "$WORK/index.json"
DOC_ID=$(python -c 'import json,sys; print(json.load(open(sys.argv[1],encoding="utf-8"))["documents"][0]["document_id"])' "$WORK/index.json")
python "$SKILL_DIR/scripts/source_tool.py" show \
  --index "$WORK/index.json" --document "$DOC_ID" --page 2 --chars 5000
python "$SKILL_DIR/scripts/source_tool.py" check \
  --index "$WORK/index.json" --plan "$WORK/plan.example.json" \
  --out "$WORK/source-check.json"

python "$SKILL_DIR/scripts/deck_tool.py" inspect \
  --pptx "$TEMPLATE" --out "$WORK/template-inspect.json"
python "$SKILL_DIR/scripts/deck_tool.py" build \
  --plan "$WORK/plan.example.json" --template "$TEMPLATE" \
  --out "$OUT/example-deck.pptx" --report "$WORK/build.json" --mode new
python "$SKILL_DIR/scripts/deck_tool.py" render \
  --pptx "$OUT/example-deck.pptx" --outdir "$WORK/render" \
  --report "$WORK/render.json"
python "$SKILL_DIR/scripts/deck_tool.py" verify \
  --pptx "$OUT/example-deck.pptx" --plan "$WORK/plan.example.json" \
  --render-report "$WORK/render.json" --out "$WORK/deck-verify.json"
```

打开 `figure1.png` 对照第 2 页，再打开 `render.json` 列出的**每张** slide PNG；按 `assets/visual-review.template.json` 写 `$WORK/visual_review.json`。上述命令若任一门禁失败，应修 plan/环境并保留真实失败报告，不能继续标 complete。

以下字段名仅说明映射方式，是**示例而非正式结果或已发生状态**：

```json
{
  "status": "complete（仅四门禁实际通过并逐页目检后）",
  "deck": "/app/output/synthetic-example/example-deck.pptx",
  "pdf": "/app/work/render/example-deck.pdf",
  "previews": ["/app/work/render/slide-1.png", "其余实际PNG路径"],
  "source_check": "/app/work/synthetic-example/source-check.json",
  "deck_check": "/app/work/synthetic-example/deck-verify.json",
  "render_check": "/app/work/synthetic-example/render.json",
  "visual_review": "/app/work/synthetic-example/visual_review.json"
}
```

实际运行时应把真实最终字段写到 `$WORK/fields.final.json`，再运行：

```bash
python "$SKILL_DIR/scripts/deck_tool.py" result \
  --case "$WORK/case.example.json" --fields "$WORK/fields.final.json" \
  --out "$OUT/result.json"
```

最终 `result.json` 以工具实际输出为准。上文路径、状态和文件名都是演示，不能复制为另一个任务的完成证据。
