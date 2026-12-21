#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the EXAMPLE input library used in EXAMPLE.md (synthetic data, not an official case).

    python3 make_example_library.py <target_dir>

Creates a small folder that contains the situations the skill must handle: a published
paper and its preprint, a byte-identical duplicate, a corrupt PDF, a PDF without a text
layer, a thesis, a dataset, a BibTeX file, an administrative version note and a GBK
file with a misleading name.  All titles, authors and identifiers are invented.
"""
import os
import shutil
import sys
from pathlib import Path


def esc(text):
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def make_pdf(lines, title="", author=""):
    content = "BT /F1 12 Tf 72 720 Td 15 TL\n" + "".join("(%s) Tj T*\n" % esc(line) for line in lines) + "ET\n"
    content = content.encode("latin-1", "replace")
    info = ("<< /Title (%s) /Author (%s) >>" % (esc(title), esc(author))).encode("latin-1", "replace") if title else b"<< >>"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        info,
    ]
    out = [b"%PDF-1.4\n"]
    offsets = []
    for number, body in enumerate(objs, 1):
        offsets.append(sum(len(part) for part in out))
        out.append(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = sum(len(part) for part in out)
    out.append(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    out.extend(b"%010d 00000 n \n" % offset for offset in offsets)
    out.append(b"trailer\n<< /Size %d /Root 1 0 R /Info 6 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return b"".join(out)


PUBLISHED = [
    "Deep learning for protein structure prediction: assessment on 120 novel folds",
    "Anna L. Rivera, Mei Chen, Tomasz Kowalski",
    "Journal of Computational Biology 28 (2021) 415-431",
    "https://doi.org/10.5555/jcb.2021.01234",
    "Abstract: We benchmark five deep learning models on 120 novel protein folds.",
    "Keywords: protein structure; deep learning; benchmark",
]
PREPRINT = [
    "Deep learning for protein structure prediction: assessment on 120 novel folds",
    "Anna L. Rivera, Mei Chen, Tomasz Kowalski",
    "Preprint. arXiv:2103.04567v2  [q-bio.BM]",
    "Abstract: We benchmark five deep learning models on 120 novel protein folds.",
]


def main(target):
    root = Path(target)
    if root.exists():
        sys.exit("target exists; choose a new directory: %s" % root)
    (root / "downloads").mkdir(parents=True)
    files = {
        "downloads/Rivera2021_final.pdf": make_pdf(PUBLISHED, "Protein structure prediction assessment", "Rivera, Anna L."),
        "downloads/Rivera2021_final (1).pdf": make_pdf(PUBLISHED, "Protein structure prediction assessment", "Rivera, Anna L."),
        "downloads/2103.04567v2.pdf": make_pdf(PREPRINT),
        "downloads/scan_0001.pdf": make_pdf([]),
        "downloads/corrupted.pdf": make_pdf(PUBLISHED)[:900],
        "downloads/PhD_thesis.pdf": make_pdf([
            "Mapping wetland change with multi-temporal satellite imagery, 1990-2020",
            "Supervisor: Prof. Lin Hao",
            "A thesis submitted for the degree of Doctor of Philosophy, 2019",
        ]),
        "downloads/fold_metrics.csv": "model,fold_count,rmse\nNetA,120,1.42\nNetB,120,1.55\n",
        "downloads/refs.bib": "@article{rivera2021deep,\n  title = {Deep learning for protein structure prediction: assessment on 120 novel folds},\n"
                             "  author = {Rivera, Anna L. and Chen, Mei and Kowalski, Tomasz},\n  journal = {Journal of Computational Biology},\n"
                             "  year = {2021},\n  volume = {28},\n  doi = {10.5555/jcb.2021.01234}\n}\n",
        "downloads/wetland_notes.txt": "湿地变化笔记：数据来自 1990、2000、2020 三期影像；作者未定。\n".encode("gb18030"),
        "README.txt": "Library note (administrative, 2024-03-02):\n"
                      "- 2103.04567v2.pdf is the preprint of Rivera et al. 2021; the journal version is the one to cite.\n"
                      "- 'Rivera2021_final (1).pdf' is a second download of the same file.\n"
                      "- scan_0001.pdf is a scanned appendix; keep it, do not try to guess its text.\n"
                      "- wetland_notes.txt is a draft note; the author is unknown.\n",
    }
    for name, data in files.items():
        path = root / name
        if isinstance(data, str):
            path.write_text(data, encoding="utf-8")
        else:
            path.write_bytes(data)
    link = root / "downloads" / "latest.pdf"
    try:
        os.symlink(os.path.join("Rivera2021_final.pdf"), str(link))
    except (OSError, NotImplementedError):
        print("symlink not created (not permitted on this system)")
    print("example library written to %s (%d files)" % (root, len(files)))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "example_library")
