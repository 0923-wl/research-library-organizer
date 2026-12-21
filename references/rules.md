# Default rules (used only where the task gives no rule of its own)

The case's `task.md`, its rules file and its administrative notes take precedence over everything
below. When you apply a default, say so in the record's `notes` and in `run_status.uncertainty`.

## 1. Where a field value may come from

Priority order for `title`, `authors`, `year`, `venue`, `doi`:

1. Structured metadata inside the file: PDF Info/XMP (`show` prints it under `structured.pdf_meta`),
   BibTeX/RIS fields, JSON/YAML front matter, a CSV metadata column.
2. The first page or header text of the document itself.
3. A metadata or catalog file supplied with the case that names this file (cite it in `notes`).
4. The file name. Allowed only with `"status": "from_filename"`; it is weaker evidence and the
   catalog shows it as such.

Never used: your own memory of the paper, a web lookup, a guess from the topic, or values copied from
a different file. One exception: a byte-identical duplicate inherits the keeper record's fields, and
the script labels them as inherited.

Year: the publication year stated in the file (`journal ... 28 (2021)`, `© 2021`, BibTeX `year`).
Do not derive a year from an arXiv identifier (`2103` is not "2021" unless the file says so).
Authors: names as printed; a supervisor, editor or contact is not an author. If only part of the
author list is legible, list those and write in `notes` that the list is partial.

## 2. Document type: evidence required

| `type` | Acceptable evidence in the file |
|---|---|
| `journal-article` | Journal name with volume/pages or a journal DOI, "Published ...", copyright line of a publisher |
| `preprint` | "Preprint", arXiv/bioRxiv/SSRN/medRxiv identifier, "not peer reviewed" |
| `conference-paper` | "Proceedings of", conference name, "IEEE/CVPR/NeurIPS ..." header |
| `manuscript` | "Manuscript", "Revised manuscript", "Submitted to", tracked-changes markers |
| `accepted` (version label, not a type) | "Accepted manuscript", "Author accepted manuscript", "Final author version" |
| `thesis` | "A thesis/dissertation submitted ... for the degree", university name |
| `book`, `book-chapter` | ISBN, publisher, "Chapter N", "In: ..." |
| `supplement` | "Supporting Information", "Supplementary Material", "Appendix", file named SI by the case note |
| `dataset` | Data table (CSV/XLSX), data README, "Data availability" file, archive of data files |
| `code` | Source files, notebook, `README` with install/run instructions |
| `note` | Working notes, drafts, lab notebook pages, annotations |
| `admin` | Administrative messages: version notes, catalog files, logs, correspondence about the library |
| `report`, `presentation`, `poster`, `patent` | Self-declaration in the header |
| `other` | None of the above can be established |

## 3. Versions of one work

- Two records are the same work when they share a DOI, or their normalised titles are identical
  (15+ characters) and no DOI separates them.
- Rank for the primary record: `published` / `erratum` > `accepted` > `manuscript` / `revised` >
  `preprint`. The primary record's type folder and year are used for all versions; each file keeps
  its own name with a `__<version>` suffix (for example `..._2021_title__preprint.pdf` next to
  `..._2021_title__published.pdf`).
- An administrative note that names a file as "final", "superseded", "v2" overrides the ranking:
  set `version` from the note and cite the note in `notes`.
- Same DOI, different bytes: versions, keep both. Same title, different DOI (for example a conference
  paper and its extended journal version): keep both as separate works and note the relation in
  `notes`; do not merge.
- Byte-identical files (same sha256): one keeper, the others under `_duplicates/<sha12>/` with
  `duplicate_of` set. Nothing is deleted. Different files with the same name: different targets,
  a `~<sha8>` suffix is added on collision.

## 4. Directory hierarchy and naming (defaults)

Hierarchy, `layout=type` (default): `<type-dir>/<year|undated>/<file name>`.
Type directories: `journal-articles/`, `preprints/`, `conference-papers/`, `manuscripts/`, `theses/`,
`books/`, `book-chapters/`, `supplements/`, `datasets/`, `code/`, `notes/`, `admin/`, `reports/`,
`presentations/`, `posters/`, `patents/`, `other/`. Plus `_duplicates/` and `_archive/` at the root.

Hierarchy, `layout=topic` (when the case groups by project or topic): `<topic>/<project>/<file name>`.

File name template: `<first-author-surname>[-et_al]_<year|undated>_<title slug>[__<version>].<ext>`

- Surname: last token of the first author's name, or the part before a comma; a Chinese name is kept
  whole. `et_al` is added when there is more than one author.
- Slug: lower-case, letters and digits (Latin and CJK kept), other characters become `-`, at most
  70 characters cut at a word boundary; the whole name is capped at 200 UTF-8 bytes.
- Degradation when a field is missing, in order: no title and no authors → the original file name is
  kept (record shows `name_basis: original-file-name`); no year → `undated`; no author →
  `unknown-author`. The missing fields stay empty in the catalog; the file name never invents them.
- Characters forbidden in file names (`\ / : * ? " < > |` and control characters) become `_`; leading
  and trailing dots and spaces are removed; reserved names (`CON`, `PRN`, ...) get a `_` prefix.

## 5. Tags

Three facets, at most six tags per record, each one evidenced in the file:

| Facet | Examples |
|---|---|
| object (what is studied) | `protein structure`, `wetland`, `lithium battery`, `CRISPR` |
| method | `deep learning`, `satellite imagery`, `molecular dynamics`, `meta-analysis` |
| material / data | `perovskite`, `single-cell RNA-seq`, `survey data` |

Normalise wording to one canonical tag (`neural networks`, `CNN`, `deep neural network` → `deep
learning`) and give the file's wording as `evidence`. Merge singular/plural and hyphen variants.
`verify` reports the number of distinct tags and singletons: a tag used once that is a near-synonym
of another tag should be merged; a singleton that names a distinct object is acceptable.

## 6. Decisions file schema

| Key | Required | Meaning |
|---|---|---|
| `path` | yes | Relative path exactly as in `scan.json` |
| `type` | yes | Document type from section 2 |
| `title`, `authors`, `year`, `venue`, `doi` | no | Value or `null`; an object `{value, status, source}` sets the status explicitly |
| `tags` | no | Strings or `{value, evidence}` objects |
| `topic`, `project` | no | Grouping labels for `layout=topic` |
| `version` | no | `preprint`, `published`, `accepted`, `manuscript`, `revised`, `erratum`, or a label from the case note |
| `action` | no | `move` (default), `keep`, `archive`, `exclude`; `duplicate` is set by the script |
| `target` | no | Exact relative target path, only when the case prescribes it |
| `notes` | no | Evidence pointers, anomalies, what was not established |
| `unprocessed[]` | no | `{path, reason}` for files left out, with the concrete reason |

## 7. Recipes for operations the case may add

- **Repair an existing catalog**: `audit` it against the scan; classify each problem (`missing_file`,
  `hash_mismatch`, `duplicate_row`, `uncatalogued`); write the corrected catalog as a new file and keep
  the original as `<name>.bak`; list every change in `run_status.change_records`.
- **Recover a file** from a backup or trash folder: scan the backup, confirm the sha256 or name,
  restore with a one-operation plan (see SKILL.md step 5), verify the hash after copying.
- **Answer questions about the collection**: `search` with `field:value` terms; answer with record
  id, original path and the text reference; say "not stated in the library" when no file supports an
  answer.
- **Rename only** (no moving): set `target` to `<original directory>/<new name>` for each record.
- **Inventory only**: stop after step 2, copy `scan.json` to the output and build `result.json`
  from it.
