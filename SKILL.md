---
name: research-library-organizer
description: Organize a folder of research files for real, not as advice. Use when a task asks to sort, classify, rename, tag, deduplicate or version a batch of papers, preprints, theses, supplements, datasets, notes or administrative files; to repair a document library, an existing catalog or index; to recover files; or to answer questions about a file collection with checkable evidence. Produces an organized directory, a field-by-field verified catalog, a reversible operation log and result.json. Not for literature search or discovery, single-paper deep reading, translation or writing.
---

# Research library organizer

A run has seven steps. Each step is one or two shell commands; the deterministic work is done by
`scripts/libtool.py` (Python >= 3.8, standard library only). Everything you state about a file must come
from that file's own content, from a metadata field inside it, or from a note supplied with the case.
Anything else stays empty and is reported as missing.

Set once per session (use the directory that contains this SKILL.md; never rely on the current directory):

```bash
SKILL_DIR="<directory of this SKILL.md>"          # e.g. /skills/weekly-skill
LT="python3 $SKILL_DIR/scripts/libtool.py"
mkdir -p /app/work /app/output
```

Budget for a run: 64 model requests, 900 s, 16k tokens per reply. Do not print whole PDFs, whole
catalogs or `scan.json`; use the commands below, which print compact lines. Write a partial
`result.json` as soon as step 6 has run once, then improve it.

## 1. Read the task before touching any file

1. Read `/input/case.json` and `/input/task.md` in full. If case.json names other inputs (rules, a
   catalog, an index, a backup folder, questions), list them; open each one once.
2. Write down, in `/app/work/checklist.md`, every requested operation as one line (for example
   "inventory with hashes", "move PDFs into <scheme>", "rename by <template>", "find duplicates",
   "mark preprint vs published", "repair catalog.csv", "answer Q1-Q3", "recover X from backup").
   Each line will be marked done, partial or failed in step 7.
3. Note the rules the task fixes: directory scheme, naming template, fields, what must be kept,
   archived or never touched, read-only locations, required output paths and the output contract
   (the fields of `result.json`). Task rules always override the defaults in `references/rules.md`.
4. If `environment/resources.yaml` exists, read it once for pre-installed tools (pdftotext, OCR).

## 2. Inventory and extract evidence (read-only)

```bash
$LT scan --input "<library root from case.json>" --work /app/work/scan
```

This writes `/app/work/scan.json` (every file and directory: relative path, size, mtime, permissions,
sha256, symlink target, text status, encoding, DOI/arXiv/ISBN/year found by regex, text head) and the
extracted text of each file under `/app/work/scan/text/<sha256>.txt`. It prints one line per file
(first 60; use `--only no_text_layer`, `--only .pdf` or `--max-lines` for the rest) and byte-identical
groups. Do not skip unreadable files: they are listed with a reason.

Text status values and what they mean: `ok`; `little_text` (few characters per page, possibly
scanned); `no_text_layer` (needs OCR); `encrypted`; `damaged` (truncated, text may be incomplete);
`binary`; `permission_denied`; `empty`.

## 3. Decide, one record per file

Look at the evidence you need with `show`, never by dumping whole texts:

```bash
$LT show --scan /app/work/scan.json --work /app/work/scan --path "downloads/x.pdf" [--chars 1500] [--grep "doi|journal|received"]
```

Write `/app/work/decisions.json` (split into `decisions_1.json`, `decisions_2.json`, ... with at most
about 30 items each for large batches):

```json
{
  "items": [
    {"path": "downloads/Rivera2021_final.pdf",
     "type": "journal-article",
     "title": "Deep learning for protein structure prediction: assessment on 120 novel folds",
     "authors": ["Anna L. Rivera", "Mei Chen", "Tomasz Kowalski"],
     "year": 2021, "venue": "Journal of Computational Biology", "doi": "10.5555/jcb.2021.01234",
     "tags": ["protein structure", {"value": "benchmark", "evidence": "benchmark five deep learning models"}],
     "topic": "protein-structure-prediction",
     "version": "published",
     "action": "move",
     "target": null,
     "notes": "journal version; README.txt line 2 says to cite this one"}
  ],
  "unprocessed": [
    {"path": "downloads/scan_0001.pdf", "reason": "no text layer; title and authors cannot be established without OCR"}
  ]
}
```

Rules for the values:

- `path` is the relative path from `scan.json`. Every scanned file must appear once, either in
  `items` or in `unprocessed` with a concrete reason. A file you cannot describe goes to
  `unprocessed`, not into a guessed record.
- `title`, `authors`, `year`, `venue`, `doi`: copy strings that occur in the file (first page, header,
  PDF info/XMP, BibTeX, front matter, the case's own metadata file). Use `null` when the file does not
  state the field. A value that the script cannot find in the file is downgraded to `unverified` and
  listed as a warning; fix it or remove it. A value found only in the file name may be kept with
  `{"value": "...", "status": "from_filename", "source": "file name"}`.
- `type`: one of `journal-article`, `preprint`, `conference-paper`, `manuscript`, `book`, `book-chapter`,
  `thesis`, `supplement`, `dataset`, `code`, `note`, `admin`, `report`, `presentation`, `poster`, `patent`,
  `other`. Evidence for each type is in `references/rules.md`.
- `version`: `preprint`, `published`, `accepted`, `manuscript`, `revised`, `erratum`, or a label the
  case's administrative note gives. Records with the same DOI or the same title are treated as one
  work: they are placed in the same folder and linked by `version_of`.
- `tags`: at most six per record, from the facets in `references/rules.md` (object, method,
  material/data). Each tag must occur in the file; if the canonical tag is your normalisation of a
  different wording, give that wording as `evidence`.
- `action`: `move` (rename and file by the rules; default), `keep` (same relative path, no rename),
  `archive`, `duplicate`, `exclude`. `target` is optional and only for cases that prescribe an exact
  path.
- Do not set `duplicate_of` yourself: files whose sha256 equals another record's are detected
  automatically and filed under `_duplicates/<sha12>/` without being deleted. Two files with the same
  DOI but different bytes are versions, not duplicates; keep both.

For a batch of several hundred plain files where per-file description is not required by the task,
add `--autofile` to step 4: uncovered files are then filed by type with bibliographic fields left
empty and marked as auto-filed.

## 4. Build and review the plan (no changes yet)

```bash
$LT plan --scan /app/work/scan.json --decisions /app/work/decisions.json [--decisions /app/work/decisions_2.json] \
         --work /app/work/scan [--layout type|topic] [--autofile]
```

Read the printed table and every `WARN` line. `ERROR` means a path is wrong or a file is uncovered:
fix `decisions.json` and rerun. `plan` only writes `plan.json`; nothing has moved.

## 5. Apply with the journal

Default (originals untouched): copy into an organized tree under `/app/output`.

```bash
$LT apply --plan /app/work/scan/plan.json --src "<library root>" --dst /app/output/<organized library name> --journal /app/work/journal.jsonl            # dry run
$LT apply --plan /app/work/scan/plan.json --src "<library root>" --dst /app/output/<organized library name> --journal /app/work/journal.jsonl --execute
```

If the task requires organizing a library in place, first copy the library to the required location,
then run `apply` with `--src` and `--dst` both set to that location; moves are then journaled and
reversible. Running `apply` again is safe: completed operations are reported as `skipped`.
A `conflict` means a different file already occupies the target; nothing is overwritten. Report the
conflict; resolve it only by choosing another target in `decisions.json`.

Rollback, if the task asks for a recovery test or you applied the wrong plan:

```bash
$LT rollback --journal /app/work/journal.jsonl --src "<library root>" --dst "<organized root>"
```

To restore a file from a backup folder (a "recovery" request): write a small plan
`{"ops": [{"op": "place", "src": "<path inside backup>", "dst": "<path inside organized root>", "id": "REC-01"}]}` and run
`apply --plan <that file> --src <backup root> --dst <organized root> --journal <new journal> --execute`.
Confirm the restored file's sha256 equals the backup's before reporting success.

## 6. Verify and write the handover files

```bash
$LT verify --plan /app/work/scan/plan.json --scan /app/work/scan.json --journal /app/work/journal.jsonl --dst <organized root> --out /app/output/catalog
```

This checks that every input file is accounted for, every placed file still has its input hash, and
the journal has no repeated targets; it writes `catalog.json`, `catalog.csv`, `catalog.md` (with the
unprocessed list and the operation log), `index.json` (one searchable entry per original file,
including symlink aliases and hard-link groups) and `verify.json`. Exit code 1 lists what failed.

Useful follow-ups:

```bash
$LT search --index /app/output/catalog/index.json --query "wetland tag:satellite year:2019"
$LT audit --scan /app/work/scan.json --catalog "<the case's existing catalog.csv or .json>" --out /app/output/catalog/audit.json
```

`search` answers questions about the collection; cite the record id and original path in the answer.
`audit` compares an existing catalog with the real files (`missing_file`, `hash_mismatch`,
`duplicate_row`, `uncatalogued`). To repair such a catalog, write the corrected file next to it under
a new name or keep a `.bak` copy of the original; never overwrite the only copy.

## 7. Assemble result.json and finish

1. Write `/app/work/result_fields.json`, an object with one entry per field of the case's output
   contract (`case.json` → `output_contract`), taken from your checklist. For a field that could not
   be delivered, write an explicit object such as `{"status": "failed", "reason": "..."}` rather than
   leaving it out.
2. ```bash
   $LT result --case /input/case.json --fields /app/work/result_fields.json --out /app/output/result.json \
              --journal /app/work/journal.jsonl --plan /app/work/scan/plan.json
   ```
   It creates every contract field, fills `case_id`, and adds a `run_status` block (status,
   incomplete fields, skipped items, failures, uncertainty, recovery). Exit code 1 names the empty
   fields; fill them or explain them.
3. Copy `scan.json` and `journal.jsonl` into `/app/output/catalog/` so the input manifest with hashes
   and the operation log travel with the result. Update `checklist.md` with done / partial / failed
   per line and copy it to `/app/output/`.
4. Last check: the organized tree exists under the required path, `verify.json` says `passed: true` or
   its problems are reported in `run_status`, every contract field is non-empty or explained, and no
   file was deleted.

## When something goes wrong

| Situation | What to do |
|---|---|
| Encrypted PDF | `unprocessed` with reason "encrypted; no password supplied". Do not claim to have read it. |
| Scanned PDF, image, no text layer | The case lists an OCR tool among its resources. If it is installed, OCR the file into `/app/work/scan/ocr/` (for example `pdftoppm -r 200 -png <file> /app/work/scan/ocr/page` then `tesseract page img txt`, or `ocrmypdf --sidecar <out.txt> <in.pdf> <out.pdf>`), read the sidecar text, and set fields only from that text with `"source": "OCR of this file"` in `notes`. If no OCR tool is installed or time is short, put the file in `unprocessed`: "no text layer; OCR not available". |
| Truncated or corrupt file | Status is `damaged`. File it only if its partial text identifies it; say in `notes` that the file is damaged. |
| Garbled file names or GBK text | The scan records the encoding and repairs UTF-8 read as Latin-1; keep the original path in the catalog, never rename outside the organized copy. |
| Permission denied | Listed with `permission_denied`; put it in `unprocessed` with that reason. |
| Same name, different versions or sources | Separate records, separate targets (a hash suffix is added on collision), linked by `version_of` or left independent with a note. |
| Symlink or hard-link alias | Kept as an alias entry in the catalog (target, resolved path, hash); not copied as a second file. |
| `python3` missing | Report it in `run_status.failures` and do the inventory by hand for small inputs; do not simulate the script's output. |
| Out of time | Run steps 5-7 with what exists; `result` marks the run `partial` and lists the incomplete fields. |

## What counts as done

The task is complete when the files are actually in the organized tree, every input file is either
catalogued with field-level status or listed as unprocessed with a reason, the journal allows the
run to be reversed, `verify` has been run, and `result.json` carries every contract field with an
honest status. A chat summary of suggested categories is not a result.
