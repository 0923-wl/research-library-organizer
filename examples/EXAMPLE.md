# 最小调用示例（示意输出）

本页的输入库、调用方式和输出都是**示例**，用合成数据生成，不是平台正式案例的结果。
所有标题、作者、DOI 均为虚构。

## 1. 生成示例输入

```bash
python3 examples/make_example_library.py /tmp/example_library
```

得到 10 个文件：一篇期刊论文及其字节完全相同的重复下载、同一工作的 arXiv 预印本、
一份学位论文、一个扫描件（无文本层）、一个被截断的 PDF、一个数据表、一个 BibTeX 文件、
一份 GBK 编码的笔记和一条管理说明 `README.txt`。

## 2. 调用

```bash
LT="python3 scripts/libtool.py"
$LT scan  --input /tmp/example_library --work /tmp/work
$LT plan  --scan /tmp/work/scan.json --decisions examples/decisions.example.json --work /tmp/work
$LT apply --plan /tmp/work/plan.json --src /tmp/example_library --dst /tmp/out/library --journal /tmp/work/journal.jsonl --execute
$LT verify --plan /tmp/work/plan.json --scan /tmp/work/scan.json --journal /tmp/work/journal.jsonl --dst /tmp/out/library --out /tmp/out/catalog
$LT search --index /tmp/out/catalog/index.json --query "protein tag:benchmark"
```

真实运行中，`decisions.json` 由 Agent 根据扫描输出逐文件撰写；这里的
`examples/decisions.example.json` 是对示例库撰写好的一份，便于复现。

## 3. 示例输出（节选，示意）

`scan`：

```
byte-identical groups: 1
  DUP downloads/Rivera2021_final (1).pdf = downloads/Rivera2021_final.pdf
downloads/2103.04567v2.pdf | pdf | ok | pdftotext | no-problem | arxiv=2103.04567v2 | Deep learning for protein structure prediction ...
downloads/scan_0001.pdf | pdf | no_text_layer | pdftotext | no characters extracted; OCR is required | no-identifier |
downloads/corrupted.pdf | pdf | damaged | stdlib-fallback | file is truncated (no %%EOF); extracted text may be incomplete | doi=10.5555/jcb.2021.01234
downloads/wetland_notes.txt | text | ok | text | no-problem | no-identifier | 湿地变化笔记：数据来自 1990、2000、2020 三期影像；作者未定。
```

`plan`：

```
R001 | move | journal-article | downloads/Rivera2021_final.pdf | title:verified doi:verified year:verified | ... | journal-articles/2021/rivera-et_al_2021_deep-learning-...-on-120__published.pdf
R002 | move | preprint | downloads/2103.04567v2.pdf | title:verified doi:missing year:missing | ... | journal-articles/2021/rivera-et_al_undated_deep-learning-...-on-120__preprint.pdf
R003 | move | thesis | downloads/PhD_thesis.pdf | title:verified doi:missing year:verified | ... | theses/2019/unknown-author_2019_mapping-wetland-change-...-1990-2020.pdf
R004 | move | dataset | downloads/fold_metrics.csv | title:missing ... | datasets/undated/fold_metrics.csv
R005 | keep | note | downloads/refs.bib | ... | downloads/refs.bib
R006 | keep | admin | README.txt | title:verified ... | README.txt
R007 | duplicate | journal-article | downloads/Rivera2021_final (1).pdf | ... | _duplicates/4087785ebed8/Rivera2021_final (1).pdf
```

`apply`（第二次运行）与 `verify`：

```
EXECUTED: {"skipped": 7}
{"input_files": 10, "catalog_records": 7, "unprocessed": 3, "placed_with_matching_hash": 7, "journal_events": 14, "passed": true}
field status: {"title": {"verified": 5, "missing": 2}, "authors": {"missing": 4, "verified": 3}, "year": {"verified": 4, "missing": 3}, ...}
```

整理后的目录：

```
out/library/
  README.txt
  admin/…, datasets/undated/fold_metrics.csv, downloads/refs.bib
  journal-articles/2021/rivera-et_al_2021_…__published.pdf
  journal-articles/2021/rivera-et_al_undated_…__preprint.pdf
  theses/2019/unknown-author_2019_….pdf
  _duplicates/4087785ebed8/Rivera2021_final (1).pdf
out/catalog/
  catalog.json  catalog.csv  catalog.md  index.json  verify.json
```

## 4. 示例库的预期结果（可供他人复用的小题集）

| 检查点 | 预期 |
|---|---|
| 输入文件数 | 10（另加 1 个 `downloads` 目录） |
| 字节级重复 | `Rivera2021_final.pdf` 与 `Rivera2021_final (1).pdf`，sha256 相同 |
| 同一工作的版本 | `2103.04567v2.pdf`（预印本）与 `Rivera2021_final.pdf`（正式版），标题相同，归入同一目录 |
| 无文本层 | `scan_0001.pdf`，不应被赋予标题或作者 |
| 损坏文件 | `corrupted.pdf`，无 `%%EOF`，文本不完整 |
| 非UTF-8编码 | `wetland_notes.txt` 为 GBK，可解码，作者在文件中写明未定 |
| 原文中不存在的字段 | 预印本的年份和 DOI、学位论文的作者、数据表的标题和作者：必须为空 |
| 回滚 | `rollback` 之后 `out/library` 下不残留工具创建的文件，`/tmp/example_library` 哈希不变 |

## 5. 一次本地对照（合成样例，单次运行）

把同一份任务书和 12 个文件（示例库 10 个 + 1 个 DOCX + 1 个加密 PDF）分别交给不带 Skill 与
带 Skill 的两个独立 Agent 运行，用 `compare/check_outputs.py` 做同样的核对：

| 核对项 | 不带 Skill | 加载 Skill |
|---|---|---|
| 输入文件进入清单 / 进入整理目录 | 12 / 12 | 12 / 12 |
| 字段值能在该文件自身文本中找到 | 36 / 37 | 28 / 29 |
| 未能找到的那个值 | 预印本年份 2021，由 arXiv 编号推得 | 预印本年份 2021，引自 `README.txt` 并标 `from_case_note` |
| 无文本层、加密的两个文件 | 以 "Unknown" 占位名归入目录，状态记为 organized | 全部字段标 `missing`，`notes` 写明原因 |
| 逐字段证据状态 | 无 | `verified` / `from_case_note` / `missing` |
| 独立校验报告 | 无 | `verify.json`（哈希逐一核对） |
| 预印本与正式版 | 分居 `preprint/` 与 `journal-article/` | 同一目录，`__preprint` / `__published` 后缀 |
| 回滚 | `rollback.ps1`（运行方自测） | 日志 + `libtool.py rollback`（运行方自测） |

两种条件都完成了任务，这次对照显示的差别在可核验性和结构一致性，不在完成率。它只运行了
一次、样本很小，且两个 Agent 使用同一个模型，不能据此断言质量增益；正式的增益以平台在
固定案例上的基础 Agent / Skill Agent 对照为准。
