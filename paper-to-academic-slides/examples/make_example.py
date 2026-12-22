#!/usr/bin/env python3
"""Generate a deterministic, clearly synthetic paper and a four-slide plan.

Standard library only. Poppler is required indirectly because source_tool.py crop
uses pdftoppm. This is not an official evaluation case and must not be presented
as real research.
"""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


PAGES = [
    [
        (54, 746, 14, "SYNTHETIC PAPER - NOT A REAL STUDY"),
        (54, 714, 18, "Validation-Only Temperature Scaling Under Distribution Shift"),
        (54, 674, 13, "Problem"),
        (54, 650, 11, "A model with frozen calibration can become overconfident when the data"),
        (54, 634, 11, "distribution shifts."),
        (54, 606, 11, "The evaluation asks whether validation-only post-hoc calibration can reduce this error."),
        (54, 566, 13, "Method"),
        (54, 542, 11, "Temperature scaling is fitted only on the validation partition."),
        (54, 518, 11, "The model parameters remain unchanged during calibration."),
        (54, 470, 11, "All data, claims, and figures in this document are synthetic instructional fixtures."),
    ],
    [
        (54, 746, 14, "SYNTHETIC PAPER - NOT A REAL STUDY"),
        (54, 714, 16, "Validation Results"),
        (54, 676, 11, "Temperature scaling is fitted only on the validation partition."),
        (54, 638, 11, "Validation accuracy remains 92.5%."),
        (54, 610, 11, "Expected calibration error decreases from 18.0% to 7.5%."),
        (90, 545, 11, "Calibration error on the validation partition"),
        (142, 333, 10, "Before"),
        (362, 333, 10, "After"),
        (90, 250, 10, "Figure 1: Validation accuracy is 92.5% before and after temperature scaling."),
        (90, 228, 10, "The bars depict synthetic calibration error; accuracy is unchanged."),
    ],
    [
        (54, 746, 14, "SYNTHETIC PAPER - NOT A REAL STUDY"),
        (54, 714, 16, "Limitations"),
        (54, 672, 11, "Evaluation uses one synthetic benchmark."),
        (54, 644, 11, "Clinical generalization is not established."),
        (54, 606, 11, "The fixture demonstrates evidence tracing and slide construction only."),
        (54, 578, 11, "It is not empirical evidence for clinical deployment or scientific validity."),
        (54, 530, 11, "No external dataset, patient population, or clinical trial was used."),
    ],
]


def pdf_escape(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def text_operator(x, y, size, text):
    return "BT /F1 {} Tf 1 0 0 1 {} {} Tm ({}) Tj ET\n".format(
        size, x, y, pdf_escape(text)
    )


def page_stream(lines, page_number):
    parts = [text_operator(x, y, size, text) for x, y, size, text in lines]
    if page_number == 2:
        # A simple vector figure: axes, two bars, and a baseline. No raster data.
        parts.extend([
            "0.2 0.2 0.2 RG 1.2 w 90 350 m 90 500 l S\n",
            "0.2 0.2 0.2 RG 1.2 w 90 350 m 500 350 l S\n",
            "0.25 0.45 0.75 rg 135 350 110 150 re f\n",
            "0.35 0.65 0.45 rg 355 350 110 63 re f\n",
        ])
    return "".join(parts).encode("ascii")


def build_pdf(path):
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R 5 0 R 7 0 R] /Count 3 >>",
        9: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for number, (page_id, content_id) in enumerate(((3, 4), (5, 6), (7, 8)), 1):
        stream = page_stream(PAGES[number - 1], number)
        objects[page_id] = (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            "/Resources << /Font << /F1 9 0 R >> >> /Contents {} 0 R >>".format(content_id)
        ).encode("ascii")
        objects[content_id] = (
            b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n"
            + stream + b"endstream"
        )
    data = bytearray(b"%PDF-1.4\n% Synthetic deterministic fixture\n")
    offsets = {0: 0}
    for object_id in range(1, 10):
        offsets[object_id] = len(data)
        data.extend("{} 0 obj\n".format(object_id).encode("ascii"))
        data.extend(objects[object_id])
        data.extend(b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 10\n0000000000 65535 f \n")
    for object_id in range(1, 10):
        data.extend("{:010d} 00000 n \n".format(offsets[object_id]).encode("ascii"))
    data.extend(
        "trailer\n<< /Size 10 /Root 1 0 R >>\nstartxref\n{}\n%%EOF\n".format(xref).encode("ascii")
    )
    path.write_bytes(bytes(data))


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def make_plan(paper_hash):
    return {
        "meta": {
            "title": "SYNTHETIC: Validation-Only Temperature Scaling",
            "source_documents": [paper_hash],
            "narrative": {
                "problem": {"statement": "Frozen calibration can produce overconfidence after distribution shift."},
                "method": {"statement": "Fit temperature scaling only on the validation partition while leaving model parameters unchanged."},
                "results": {"statement": "On the synthetic validation partition, accuracy remains 92.5% and calibration error falls from 18.0% to 7.5%."},
                "limitations": {"statement": "One synthetic benchmark is evaluated; clinical generalization is not established."},
                "talk_order": ["problem", "method", "results", "limitations"],
            },
            "constraints": {
                "audience": "Academic methods group using a synthetic teaching example",
                "duration_minutes": 8,
                "max_slides": 4,
                "slide_count": 4,
            },
        },
        "slides": [
            {
                "index": 1,
                "role": "title",
                "layout": None,
                "edit_slide_index": None,
                "title": "Problem: frozen calibration under distribution shift",
                "claim": "Deployment shift can make confidence unreliable.",
                "subtitle": "SYNTHETIC paper-to-slides example",
                "bullets": [],
                "evidence": [
                    {
                        "type": "pdf_text",
                        "locator": "Problem",
                        "page": 1,
                        "quote": "A model with frozen calibration can become overconfident when the data distribution shifts.",
                        "note": "Defines the synthetic problem; not a clinical claim.",
                    }
                ],
                "figures": [],
                "caption": "",
                "notes": "Open with the deployment scenario and emphasize why confidence can mislead. Transition to the fitting constraint. For Q&A, distinguish calibration from retraining.",
                "number_explanations": {},
                "open_issues": [],
            },
            {
                "index": 2,
                "role": "content",
                "layout": None,
                "edit_slide_index": None,
                "title": "Method: validation-only temperature scaling",
                "claim": "Fit calibration without changing model parameters.",
                "subtitle": "A deliberately narrow post-hoc intervention",
                "bullets": [
                    {"text": "Fit temperature scaling only on the validation partition.", "level": 0, "evidence": [0]},
                    {"text": "Leave the underlying model parameters unchanged.", "level": 0, "evidence": [1]},
                ],
                "evidence": [
                    {
                        "type": "pdf_text",
                        "locator": "Method",
                        "page": 1,
                        "quote": "Temperature scaling is fitted only on the validation partition.",
                        "note": "Partition restriction is explicit.",
                    },
                    {
                        "type": "pdf_text",
                        "locator": "Method",
                        "page": 1,
                        "quote": "The model parameters remain unchanged during calibration.",
                        "note": "Scope of the intervention.",
                    },
                ],
                "figures": [],
                "caption": "",
                "notes": "Emphasize the partition boundary rather than algorithmic complexity. Then introduce the validation outcomes. If asked, state that this fixture does not compare alternative calibrators.",
                "number_explanations": {},
                "open_issues": [],
            },
            {
                "index": 3,
                "role": "figure",
                "layout": None,
                "edit_slide_index": None,
                "title": "Calibration error: 18.0% to 7.5%",
                "claim": "Validation accuracy stays at 92.5%.",
                "subtitle": "Synthetic validation partition only",
                "bullets": [
                    {"text": "Expected calibration error: 18.0% before, 7.5% after.", "level": 0, "evidence": [0]}
                ],
                "evidence": [
                    {
                        "type": "pdf_text",
                        "locator": "Validation Results",
                        "page": 2,
                        "quote": "Validation accuracy remains 92.5%. Expected calibration error decreases from 18.0% to 7.5%.",
                        "note": "All displayed performance values come from this synthetic page.",
                    }
                ],
                "figures": [
                    {
                        "paper_ref": "Figure 1",
                        "page": 2,
                        "image": "figure1.png",
                        "caption_quote": "Figure 1: Validation accuracy is 92.5% before and after temperature scaling.",
                        "caption_note": "Synthetic Figure 1, p. 2.",
                    }
                ],
                "caption": "Synthetic data.",
                "notes": "Lead with unchanged accuracy, then emphasize the calibration improvement. For Q&A, keep the claim restricted to this synthetic validation partition and point to the source caption.",
                "number_explanations": {},
                "open_issues": [],
            },
            {
                "index": 4,
                "role": "content",
                "layout": None,
                "edit_slide_index": None,
                "title": "Limitations: evidence is synthetic and narrow",
                "claim": "Clinical generalization is not established.",
                "subtitle": "End with the claim boundary",
                "bullets": [
                    {"text": "Evaluation uses one synthetic benchmark.", "level": 0, "evidence": [0]}
                ],
                "evidence": [
                    {
                        "type": "pdf_text",
                        "locator": "Limitations",
                        "page": 3,
                        "quote": "Evaluation uses one synthetic benchmark. Clinical generalization is not established.",
                        "note": "Both limitations are explicitly reported by the synthetic source.",
                    }
                ],
                "figures": [],
                "caption": "",
                "notes": "Close by narrowing rather than repeating the results. Invite questions about external validity and state that no clinical deployment conclusion is available from this fixture.",
                "number_explanations": {},
                "open_issues": [],
            },
        ],
        "open_issues": [],
        "decisions": [
            {
                "decision": "Use a four-slide problem-method-results-limitations narrative.",
                "reason": "Matches the exact slide-count constraint and the synthetic source structure.",
            },
            {
                "decision": "Restrict every result statement to the synthetic validation partition.",
                "reason": "Prevents unsupported clinical or broader scientific generalization.",
            },
        ],
    }


def make_case():
    properties = {
        "status": {"type": "string", "description": "partial, failed, or complete"},
        "deck": {"type": ["string", "null"], "description": "Absolute PPTX path"},
        "pdf": {"type": ["string", "null"], "description": "Absolute rendered PDF path"},
        "previews": {"type": ["array", "null"], "description": "All rendered PNG paths"},
        "source_check": {"type": ["string", "null"], "description": "Source check report path"},
        "deck_check": {"type": ["string", "null"], "description": "Deck verification report path"},
        "render_check": {"type": ["string", "null"], "description": "Render report path"},
        "visual_review": {"type": ["string", "null"], "description": "Human visual review report path"},
    }
    return {
        "case_id": "synthetic-four-slide-example",
        "synthetic": True,
        "official_case": False,
        "task": "Build exactly four academic slides from the generated synthetic paper using a user-supplied template.",
        "output_contract": {
            "type": "object",
            "required": list(properties),
            "properties": properties,
        },
    }


def main():
    default_out = Path(__file__).resolve().parent / "generated"
    default_tool = Path(__file__).resolve().parents[1] / "scripts" / "source_tool.py"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", type=Path, default=default_out)
    parser.add_argument("--source-tool", type=Path, default=default_tool)
    args = parser.parse_args()
    outdir = args.outdir.resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    paper = outdir / "paper.pdf"
    build_pdf(paper)
    paper_hash = sha256(paper)
    write_json(outdir / "case.example.json", make_case())
    write_json(outdir / "plan.example.json", make_plan(paper_hash))
    command = [
        sys.executable,
        str(args.source_tool.resolve()),
        "crop",
        "--pdf", str(paper),
        "--page", "2",
        "--box", "0.08,0.26,0.84,0.47",
        "--out", str(outdir / "figure1.png"),
        "--dpi", "144",
    ]
    subprocess.run(command, check=True)
    print(json.dumps({
        "synthetic": True,
        "official_case": False,
        "outdir": str(outdir),
        "paper_sha256": paper_hash,
        "figure": str(outdir / "figure1.png"),
        "sidecar": str(outdir / "figure1.png.json"),
    }, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
