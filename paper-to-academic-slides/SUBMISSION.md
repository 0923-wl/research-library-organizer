# 提交说明

## 好任务

这个任务把“读论文”与“做学术 PPT”连成一条可审计流程：不仅看页面是否像幻灯片，还要求每个核心论断、数字、图注和裁图都能回到真实来源；同时保留模板母版与可编辑文本，兼顾科学叙事和现场表达。精确页数、真实 speaker notes、PDF/全页 PNG、逐页视觉复核和输出契约，使评测能够区分“生成了文件”与“完成了可靠交付”。

公开样本只用于发现问题，不作为分数推断。本次查阅中，**一份已下载、关联标注 73.67 的公开作品**提供了有用的 plan/template 思路，但实现没有检查 quote 是否真实出现在来源页，并且两套 plan schema 并存，容易造成叙事与构建输入不一致。另有所见材料**标注为 83 分，但只提供 manifests，未获得代码**，因此无法判断其实现、门禁或高分原因。上述观察仅针对拿到的材料，不代表官方评价，也不据此声称本提交获得任何官方分数。

## 好作品

本提交将统一规范、可运行示例和负向自测放在一起：

- **硬证据门禁**：source hash、指定页逐字 quote、图注与图号、显示数字、figure 文件及 crop sidecar 一致性均在构建前检查；sidecar 将图像与源 PDF hash、页码、归一化裁框和输出 hash 绑定。
- **单一 plan schema**：narrative、constraints、slides、evidence、figures、notes、open_issues 和 decisions 使用同一份 JSON，避免双重 schema 漂移；先论证线，后页面，而非按段落机械切片。
- **标准库 PPTX 组包**：沿用现有 `deck_tool.py` 直接处理 OOXML package，保留真实模板的 masters/layouts/themes，写入可编辑占位符文本与真实 notesSlides；没有依赖 python-pptx。
- **真实结果门禁**：结构 verify、PDF/全部 PNG render、逐页 visual review 与 result contract 分开记录；`complete` 必须同时满足 source、deck、render、visual 四类检查，早期即写 contract-complete partial，未知值不编造。
- **可重复合成夹具**：仅用标准库生成确定性的三页 synthetic PDF 和四页 plan，并实际调用 crop；自测包含故意 quote mismatch、契约 null/partial 行为、真实模板 inspect/build/verify，以及可选 render。仓库不附带第三方模板。

## 好效果

预期效果不是“更漂亮的截图”这一单点，而是减少静默错误：错引、记错数字、错图、图注不符、模板映射不当、备注复读、页数偏差、缺渲染或缺契约字段都会在明确阶段暴露。失败时保留真实退出码、报告、open issues 和 partial 原因，便于修复，也避免把软件不可用包装成成功。

视觉质量仍由 agent 对最终每张 PNG 的实际观察决定；自动 hash、XML 和文本检查不能证明图身份或版面美观。本提交不把示例输出、工具可运行或公开样本标注宣称为官方效果分数。

### 本地自测（2026-12-22）

- 环境：Windows 11、Python 3.12.14、Poppler `pdftotext/pdftoppm` 26.02.0；使用公开参考作品中的真实 PPTX 作为本地模板输入，SHA-256 为 `78eb4fe6ab691f6aeee62aa7fba538127baa190adb5b9a48821c3efe2fe9b4a7`，未随提交再分发。
- `tests/selftest.py` 共 8 项全部符合预期：合成 fixture、scan/check、quote mismatch 负测（预期退出 1）、partial result contract、真实模板 inspect、4 页 build 和结构 verify 均通过；详细记录见 `tests/selftest-report.json`。
- 另行执行 `mode=adapt`：从 9 页起始 deck 编辑第 2 页，输出仍为 9 页，目标文本与 notes 已写入；输出 SHA-256 为 `155ddd6f4f5edd4e0d4f266e12a8f0c206f50110b49bc6f4c8e78771bc1621fa`。
- 合成 Figure 1 裁图已实际打开，坐标轴、柱、类别标签、图注和说明完整可见。
- 本地 LibreOffice 不可用，PowerPoint COM 渲染尝试失败；因此通过的自测**不包含最终 deck 的 PDF/PNG 渲染与逐页视觉通过结论**，也不宣称正式 case 已完成。运行环境有 renderer 时须追加 `--render` 并按 Skill 逐页审阅。
