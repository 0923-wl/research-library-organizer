#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compare two run outputs on the same library with the same checks.

    python3 compare_catalogs.py --library <input library> --runs <output dir A> <output dir B> [--unreadable name1 name2 ...]

For each run: how many input files have a catalog row, how many bibliographic values in the
catalog occur in that file's own text, which values were given to files that cannot be read,
and which result.json fields are empty. Text is extracted with the same method as libtool scan
(pdftotext if present, otherwise a minimal fallback), so the check does not depend on a run's
own claims. Synthetic or real data: the script reports counts only and judges nothing.
"""
import argparse
import csv
import json
import re
import subprocess
import sys
import unicodedata
import zipfile
from pathlib import Path


def norm(value):
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", unicodedata.normalize("NFKC", str(value)).lower())


def file_text(path):
    raw = path.read_bytes()
    if raw.startswith(b"%PDF-") and subprocess.run(["pdftotext", "-v"], capture_output=True).returncode == 0:
        proc = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"], capture_output=True)
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", "replace")
    if raw.startswith(b"PK") and path.suffix.lower() in (".docx", ".pptx", ".xlsx"):
        try:
            with zipfile.ZipFile(str(path)) as zf:
                return " ".join(re.sub(r"<[^>]+>", " ", zf.read(n).decode("utf-8", "replace")) for n in zf.namelist() if n.endswith(".xml") and ("document" in n or "sharedStrings" in n or "slide" in n))
        except zipfile.BadZipFile:
            return ""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def pick(row, *names):
    for name in names:
        for key, value in row.items():
            if key.strip().lower() == name and str(value).strip() not in ("", "None", "null"):
                return str(value).strip()
    return ""


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--library", required=True)
    parser.add_argument("--runs", nargs="+", required=True)
    parser.add_argument("--unreadable", nargs="*", default=[])
    args = parser.parse_args()
    library = Path(args.library)
    inputs = {p.name: p for p in library.rglob("*") if p.is_file()}
    texts = {name: norm(file_text(path)) + "|" + norm(Path(name).stem) for name, path in inputs.items()}
    for run in args.runs:
        out = Path(run)
        catalog = next(iter(sorted(list(out.glob("*.csv")) + list(out.glob("**/catalog*.csv")))), None)
        rows = list(csv.DictReader(open(str(catalog), encoding="utf-8-sig", newline=""))) if catalog else []
        result_path = out / "result.json"
        result = json.loads(result_path.read_text(encoding="utf-8-sig")) if result_path.exists() else {}
        covered, checked, found, unreadable_values, missing = set(), 0, 0, [], []
        for row in rows:
            src = pick(row, "original_path", "original path", "source", "src", "原路径").replace("\\", "/")
            name = next((n for n in inputs if src.endswith(n)), None)
            if not name:
                continue
            covered.add(name)
            values = [pick(row, "title", "标题"), pick(row, "doi"), pick(row, "year", "年份"), pick(row, "authors", "author", "作者")]
            values = [v for v in values if v]
            if name in args.unreadable and any(norm(v) not in ("unknown", "none", "null", "undated") for v in values):
                unreadable_values.append("%s: %s" % (name, [v[:30] for v in values]))
            for value in values:
                for part in re.split(r"[;,]", value):
                    part = norm(part)
                    if len(part) < 3:
                        continue
                    checked += 1
                    if part in texts[name] or part[:40] in texts[name]:
                        found += 1
                    else:
                        missing.append("%s: %s" % (name, part[:40]))
        empty = [k for k, v in result.items() if v in (None, "", [], {})]
        print("== %s" % out)
        print(" catalog rows matched to input files: %d / %d" % (len(covered), len(inputs)))
        print(" catalog values found in the file's own text: %d / %d" % (found, checked))
        print(" values not found: %s" % (missing or "none"))
        print(" values assigned to unreadable files: %s" % (unreadable_values or "none"))
        print(" empty result.json fields: %s" % (empty or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
