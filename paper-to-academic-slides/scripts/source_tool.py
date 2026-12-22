#!/usr/bin/env python3
"""Inventory sources, inspect extracted pages, render/crop PDFs, and check deck plans.

Python 3.8+; only the Python standard library is required.  PDF extraction uses
``pdftotext`` and PDF rendering uses ``pdftoppm`` (both from Poppler), invoked
without a shell.  No OCR is attempted.

Usage:
  python source_tool.py scan --input PATH [--input PATH ...] --work DIR --out INDEX.json
  python source_tool.py show --index INDEX.json --document ID --page N [--chars 4000]
  python source_tool.py render --pdf PATH --page N --out PNG [--dpi 150]
  python source_tool.py crop --pdf PATH --page N --box X,Y,W,H --out PNG [--dpi 200]
  python source_tool.py check --index INDEX.json --plan PLAN.json --out REPORT.json

``scan`` accepts files and directories (directories are traversed recursively).
Page text is stored below WORK/pages; the JSON index contains metadata and small
previews, not page payloads.  Text references are relative to the recorded work
directory.  ``show`` writes original extracted text, truncated to --chars, to
stdout.  ``crop`` writes its evidence sidecar to the output PNG path plus
``.json`` (for example, figure.png.json).  Crop boxes are normalized X,Y,W,H
relative to the whole rendered page.

``check`` verifies source hashes, evidence and figure quotes, numeric claims,
notes, figure image existence, and max_slides.  It exits 0 for a passing report,
1 for validation failures, and 2 for malformed/unreadable inputs or invocation
errors.  ``render`` and ``crop`` also return nonzero when Poppler is unavailable.
All JSON is deterministic (sorted keys and no timestamps).  Scan and check print
only compact summaries; extraction and quote text are never dumped by them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import uuid
import zipfile
import xml.etree.ElementTree as ET
from contextlib import contextmanager


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


TEXT_SUFFIXES = {
    ".txt", ".text", ".md", ".markdown", ".tex", ".latex", ".rst",
    ".bib", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".srt",
}
IMAGE_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff",
    ".bmp", ".svg", ".eps",
}
DASHES = dict.fromkeys(
    map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-"
)
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CAPTION_RE = re.compile(
    r"^\s*(?P<label>(?:Figure|Fig\.?|Table|Algorithm)\s+"
    r"[A-Za-z0-9]+(?:[-.][A-Za-z0-9]+)*|"
    r"[图表]\s*[A-Za-z0-9一二三四五六七八九十百千]+)"
    r"\s*[:：.]?\s*(?P<caption>.*)$",
    re.IGNORECASE,
)
# Units are deliberately explicit: treating arbitrary following words as units
# would turn ordinary phrases such as "10 in the study" into numeric quantities.
UNITS = (
    "percent", "ppm", "ppb", "GHz", "MHz", "kHz", "Hz", "keV", "MeV",
    "GeV", "TeV", "eV", "kPa", "MPa", "GPa", "Pa", "kJ", "MJ", "J",
    "kW", "MW", "GW", "mW", "W", "mV", "kV", "V", "mA", "kA", "A",
    "mmol", "mol", "mM", "uM", "µM", "μM", "nM", "pM", "M", "mL",
    "µL", "μL", "nL", "L", "mg", "kg", "µg", "μg", "ng", "pg", "g",
    "km", "cm", "mm", "µm", "μm", "nm", "pm", "m", "min", "ms",
    "µs", "μs", "ns", "ps", "sec", "s", "hours", "hour", "hrs", "hr",
    "h", "days", "day", "weeks", "week", "years", "year", "yr", "K",
    "°C", "℃", "°F", "℉", "bar", "atm", "T", "N", "C", "bps",
    "kbps", "Mbps", "Gbps", "KB", "MB", "GB", "TB", "KiB", "MiB",
    "GiB", "TiB", "dpi", "px", "%",
)
UNIT_RE = "|".join(sorted((re.escape(unit) for unit in UNITS), key=len, reverse=True))
NUMBER_RE = re.compile(
    r"(?<![\w.])"
    r"(?P<number>[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+-]?\d+)?)"
    r"(?P<unit>\s*(?:" + UNIT_RE + r"))?"
    r"(?!\w)",
    re.IGNORECASE,
)
WORD_RE = re.compile(
    r"[a-z0-9]+(?:[._%+\-][a-z0-9]+)*|"
    r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"
)


class BadInput(Exception):
    """Malformed command input or unreadable essential JSON."""


def eprint(message):
    print(message, file=sys.stderr)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def read_json(path, description):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BadInput("Cannot read {} {}: {}".format(description, path, exc))


def normalize_text(value):
    """Exact comparison after only Unicode/PDF-layout normalization."""
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value).translate(DASHES).casefold()
    value = unicodedata.normalize("NFKC", value)
    return "".join(char for char in value if not char.isspace())


def nonspace_count(value):
    return sum(not char.isspace() for char in value)


def decode_text(data):
    try:
        return data.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        # Replacement is reported rather than silently claiming lossless input.
        return data.decode("utf-8", errors="replace"), "Text was not valid UTF-8; replacement characters were used."


def first_lines(text):
    result = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            result.append(stripped[:200])
        if len(result) == 3:
            break
    return result


def extract_captions(page_texts):
    captions = []
    for page_number, text in enumerate(page_texts, 1):
        for line in text.splitlines():
            match = CAPTION_RE.match(line)
            if match:
                captions.append({
                    "label": match.group("label").strip(),
                    "caption": match.group("caption").strip()[:1000],
                    "page": page_number,
                })
    return captions


def page_path(work, document_id, page_number):
    return Path(work) / "pages" / document_id / "page-{:04d}.txt".format(page_number)


def store_pages(work, document_id, page_texts):
    records = []
    for number, text in enumerate(page_texts, 1):
        destination = page_path(work, document_id, number)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with open(destination, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        records.append({
            "page": number,
            "chars": len(text),
            "text_ref": destination.relative_to(Path(work)).as_posix(),
            "first_lines": first_lines(text),
        })
    return records


def extraction_status(page_texts):
    total = sum(nonspace_count(text) for text in page_texts)
    if total == 0:
        return "no_text", "No extractable text was found; OCR was not attempted."
    average = total / max(len(page_texts), 1)
    if total < 80 or average < 20:
        return "little_text", "Very little text was extracted; content may be scanned or incomplete; OCR was not attempted."
    return "ok", None


def document_id_for(path, digest, used_ids):
    stem = Path(path).stem
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")[:48]
    if not slug:
        slug = "document"
    identity = digest if digest else hashlib.sha256(os.path.abspath(str(path)).encode("utf-8", "replace")).hexdigest()
    base = "{}-{}".format(slug, identity[:12])
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = "{}-{}".format(base, suffix)
        suffix += 1
    used_ids.add(candidate)
    return candidate


def base_record(path, document_id, digest, size, kind):
    return {
        "document_id": document_id,
        "path": os.path.abspath(str(path)),
        "sha256": digest,
        "size": size,
        "type": kind,
        "status": "ok",
        "problem": None,
        "page_count": 0,
        "pages": [],
        "captions": [],
    }


@contextmanager
def writable_temp_dir(prefix):
    """Create a unique temporary directory with the platform's default ACL.

    tempfile.TemporaryDirectory uses mode 0700, which is not writable in some
    Windows sandboxes. Plain mkdir keeps the same isolation without that ACL.
    """
    path = Path(tempfile.gettempdir()) / (prefix + uuid.uuid4().hex)
    path.mkdir()
    try:
        yield str(path)
    finally:
        shutil.rmtree(str(path), ignore_errors=True)


def run_poppler(executable, arguments):
    """Run Poppler with file arguments only; return process and stderr text."""
    try:
        process = subprocess.run(
            [executable] + list(arguments),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        return None, str(exc)
    stderr = process.stderr.decode("utf-8", errors="replace").strip()
    return process, stderr


def scan_pdf(record, source, work):
    executable = shutil.which("pdftotext")
    if not executable:
        record["status"] = "unavailable"
        record["problem"] = "pdftotext is unavailable; PDF text was not extracted and OCR was not attempted."
        return
    Path(work).mkdir(parents=True, exist_ok=True)
    with writable_temp_dir("source-tool-pdf-") as temporary:
        output = Path(temporary) / "extracted.txt"
        process, stderr = run_poppler(executable, [
            "-layout", "-enc", "UTF-8", str(source), str(output),
        ])
        if process is None or process.returncode != 0:
            detail = stderr or "pdftotext failed with no diagnostic output."
            lowered = detail.casefold()
            if any(token in lowered for token in ("encrypted", "password", "owner password")):
                record["status"] = "encrypted"
            elif any(token in lowered for token in ("corrupt", "damaged", "invalid", "syntax error", "not a pdf")):
                record["status"] = "corrupt"
            else:
                record["status"] = "error"
            record["problem"] = detail[:2000]
            return
        try:
            raw = output.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            record["status"] = "error"
            record["problem"] = "Could not read pdftotext output: {}".format(exc)
            return
    page_texts = raw.split("\f")
    if page_texts and page_texts[-1] == "":
        page_texts.pop()
    if not page_texts:
        page_texts = [""]
    record["pages"] = store_pages(work, record["document_id"], page_texts)
    record["page_count"] = len(record["pages"])
    record["captions"] = extract_captions(page_texts)
    status, problem = extraction_status(page_texts)
    record["status"] = status
    if stderr:
        problem = (problem + " " if problem else "") + "pdftotext diagnostic: " + stderr[:1000]
    record["problem"] = problem


def docx_paragraphs(data):
    root = ET.fromstring(data)
    paragraphs = []
    for paragraph in root.iter(WORD_NS + "p"):
        pieces = []
        for node in paragraph.iter():
            if node.tag == WORD_NS + "t" and node.text:
                pieces.append(node.text)
            elif node.tag == WORD_NS + "tab":
                pieces.append("\t")
            elif node.tag in (WORD_NS + "br", WORD_NS + "cr"):
                pieces.append("\n")
        text = "".join(pieces)
        if text:
            paragraphs.append(text)
    if not paragraphs:
        paragraphs = [text for text in root.itertext() if text]
    return "\n".join(paragraphs)


def scan_docx(record, source, work):
    try:
        with zipfile.ZipFile(str(source), "r") as archive:
            data = archive.read("word/document.xml")
        text = docx_paragraphs(data)
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
        record["status"] = "corrupt"
        record["problem"] = "DOCX word/document.xml could not be extracted: {}".format(exc)
        return
    record["pages"] = store_pages(work, record["document_id"], [text])
    record["page_count"] = 1
    record["captions"] = extract_captions([text])
    record["status"], record["problem"] = extraction_status([text])


def scan_text(record, source, work):
    try:
        data = Path(source).read_bytes()
    except OSError as exc:
        record["status"] = "error"
        record["problem"] = str(exc)
        return
    text, problem = decode_text(data)
    record["pages"] = store_pages(work, record["document_id"], [text])
    record["page_count"] = 1
    record["captions"] = extract_captions([text])
    status, extraction_problem = extraction_status([text])
    record["status"] = status
    record["problem"] = " ".join(item for item in (problem, extraction_problem) if item) or None


def collect_inputs(inputs):
    files = {}
    for raw_path in inputs:
        path = Path(raw_path).expanduser()
        try:
            if path.is_dir():
                for root, directories, names in os.walk(str(path)):
                    directories.sort()
                    for name in sorted(names):
                        candidate = Path(root) / name
                        key = os.path.normcase(os.path.abspath(str(candidate)))
                        files[key] = candidate
            else:
                key = os.path.normcase(os.path.abspath(str(path)))
                files[key] = path
        except OSError:
            key = os.path.normcase(os.path.abspath(str(path)))
            files[key] = path
    return [files[key] for key in sorted(files)]


def command_scan(args):
    work = Path(args.work).expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    output = Path(args.out).expanduser().resolve()
    records = []
    used_ids = set()
    for source in collect_inputs(args.input):
        absolute = os.path.abspath(str(source))
        kind = "unknown"
        suffix = source.suffix.casefold()
        if suffix == ".pdf":
            kind = "pdf"
        elif suffix == ".docx":
            kind = "docx"
        elif suffix == ".pptx":
            kind = "pptx"
        elif suffix in IMAGE_SUFFIXES:
            kind = "image"
        elif suffix in TEXT_SUFFIXES:
            kind = "text"
        try:
            size = source.stat().st_size
            digest = sha256_file(str(source))
        except OSError as exc:
            document_id = document_id_for(absolute, None, used_ids)
            record = base_record(absolute, document_id, None, None, kind)
            record["status"] = "missing" if not source.exists() else "error"
            record["problem"] = str(exc)
            records.append(record)
            continue
        document_id = document_id_for(absolute, digest, used_ids)
        record = base_record(absolute, document_id, digest, size, kind)
        if kind == "pdf":
            scan_pdf(record, source, work)
        elif kind == "docx":
            scan_docx(record, source, work)
        elif kind == "text":
            scan_text(record, source, work)
        elif kind == "pptx":
            record["status"] = "hashed_only"
            record["problem"] = "PPTX content was not inspected; use presentation tooling."
        elif kind == "image":
            record["status"] = "hashed_only"
            record["problem"] = "Image content was not inspected."
        else:
            record["status"] = "hashed_only"
            record["problem"] = "No parser is defined for this file type; hash and size only."
        records.append(record)
    index = {
        "format": "source-tool-index-v1",
        "work": str(work),
        "documents": records,
    }
    write_json(output, index)
    status_counts = {}
    for record in records:
        status_counts[record["status"]] = status_counts.get(record["status"], 0) + 1
    summary = ", ".join("{}={}".format(key, status_counts[key]) for key in sorted(status_counts)) or "none"
    print("Scanned {} file(s): {}. Index: {}".format(len(records), summary, output))
    return 0


def load_index(path):
    index = read_json(path, "index")
    if not isinstance(index, dict) or not isinstance(index.get("documents"), list):
        raise BadInput("Index must be an object containing a documents list.")
    return index


def resolve_text_ref(index, text_ref):
    if not isinstance(text_ref, str) or not text_ref:
        return None
    work = index.get("work", "")
    if not isinstance(work, str):
        raise BadInput("Index work must be a path string.")
    candidate = Path(text_ref)
    if not candidate.is_absolute():
        candidate = Path(work) / candidate
    return candidate


def read_page(index, document, page_number):
    pages = document.get("pages", []) if isinstance(document, dict) else []
    if not isinstance(pages, list):
        raise BadInput("Document {} has an invalid pages list.".format(document.get("document_id", "?")))
    for page in pages:
        if isinstance(page, dict) and page.get("page") == page_number and not isinstance(page.get("page"), bool):
            text_path = resolve_text_ref(index, page.get("text_ref"))
            if text_path is None:
                raise BadInput("Page {} has no text_ref.".format(page_number))
            try:
                return text_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise BadInput("Cannot read page {} text {}: {}".format(page_number, text_path, exc))
    raise BadInput("Document {} has no extracted page {}.".format(document.get("document_id", "?"), page_number))


def command_show(args):
    index = load_index(args.index)
    matches = [doc for doc in index["documents"] if isinstance(doc, dict) and doc.get("document_id") == args.document]
    if not matches:
        raise BadInput("Document ID not found: {}".format(args.document))
    text = read_page(index, matches[0], args.page)
    sys.stdout.write(text[:args.chars])
    return 0


def positive_int(value):
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer")
    if parsed < 1 or str(value).strip() not in (str(parsed), "+" + str(parsed)):
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def png_size(path):
    """Read dimensions from PNG IHDR; use Pillow only as an optional fallback."""
    try:
        with open(path, "rb") as handle:
            header = handle.read(24)
        if len(header) >= 24 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
            width, height = struct.unpack(">II", header[16:24])
            if width > 0 and height > 0:
                return width, height
    except OSError:
        pass
    try:
        from PIL import Image  # type: ignore
    except ImportError:
        raise BadInput("Rendered output is not a readable PNG (IHDR unavailable).")
    try:
        with Image.open(str(path)) as image:
            return image.size
    except Exception as exc:
        raise BadInput("Cannot determine rendered PNG dimensions: {}".format(exc))


def render_pdf_page(pdf, page, dpi, destination):
    executable = shutil.which("pdftoppm")
    if not executable:
        raise RuntimeError("pdftoppm is unavailable; install Poppler to render PDF pages.")
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with writable_temp_dir("source-tool-render-") as temporary:
        prefix = Path(temporary) / "page"
        process, stderr = run_poppler(executable, [
            "-f", str(page), "-l", str(page), "-r", str(dpi), "-png",
            str(pdf), str(prefix),
        ])
        if process is None or process.returncode != 0:
            raise RuntimeError("pdftoppm failed: " + (stderr or "no diagnostic output"))
        # Poppler uses prefix-N.png, often zero-padded.  Discover its actual name.
        generated = sorted(Path(temporary).glob("page*.png"))
        if len(generated) != 1:
            raise RuntimeError("Expected one rendered PNG, found {}.".format(len(generated)))
        os.replace(str(generated[0]), str(destination))
    return destination


def command_render(args):
    try:
        output = render_pdf_page(args.pdf, args.page, args.dpi, args.out)
    except (OSError, RuntimeError, BadInput) as exc:
        eprint("render: {}".format(exc))
        return 1
    print("Rendered page {} to {}".format(args.page, output))
    return 0


def parse_box(value):
    try:
        parts = [float(piece.strip()) for piece in value.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError("box must be X,Y,W,H with numeric values")
    if len(parts) != 4 or not all(math.isfinite(piece) for piece in parts):
        raise argparse.ArgumentTypeError("box must contain four finite numbers")
    x, y, width, height = parts
    if x < 0 or y < 0 or width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
        raise argparse.ArgumentTypeError("box must lie inside 0..1 and have positive W,H")
    return parts


def command_crop(args):
    pdf = Path(args.pdf).expanduser().resolve()
    output = Path(args.out).expanduser().resolve()
    sidecar = Path(str(output) + ".json")
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        source_sha = sha256_file(str(pdf))
        with writable_temp_dir("source-tool-crop-") as temporary:
            full_png = Path(temporary) / "full.png"
            render_pdf_page(pdf, args.page, args.dpi, full_png)
            full_width, full_height = png_size(full_png)
            x, y, width, height = args.box
            left = max(0, min(full_width - 1, int(math.floor(x * full_width))))
            top = max(0, min(full_height - 1, int(math.floor(y * full_height))))
            right = max(left + 1, min(full_width, int(math.ceil((x + width) * full_width))))
            bottom = max(top + 1, min(full_height, int(math.ceil((y + height) * full_height))))
            pixel_rect = {
                "x": left, "y": top, "width": right - left, "height": bottom - top,
            }
            executable = shutil.which("pdftoppm")
            if not executable:
                raise RuntimeError("pdftoppm is unavailable; install Poppler to crop PDF pages.")
            prefix = Path(temporary) / "crop"
            process, stderr = run_poppler(executable, [
                "-f", str(args.page), "-l", str(args.page), "-r", str(args.dpi),
                "-x", str(left), "-y", str(top), "-W", str(right - left),
                "-H", str(bottom - top), "-png", str(pdf), str(prefix),
            ])
            if process is None or process.returncode != 0:
                raise RuntimeError("pdftoppm crop failed: " + (stderr or "no diagnostic output"))
            generated = sorted(Path(temporary).glob("crop*.png"))
            if len(generated) != 1:
                raise RuntimeError("Expected one cropped PNG, found {}.".format(len(generated)))
            os.replace(str(generated[0]), str(output))
        evidence = {
            "source_pdf": str(pdf),
            "source_pdf_sha256": source_sha,
            "page": args.page,
            "normalized_box": {"x": x, "y": y, "width": width, "height": height},
            "dpi": args.dpi,
            "full_page_pixels": {"width": full_width, "height": full_height},
            "crop_pixel_rectangle": pixel_rect,
            "output": str(output),
            "output_sha256": sha256_file(str(output)),
        }
        write_json(sidecar, evidence)
    except (OSError, RuntimeError, BadInput) as exc:
        eprint("crop: {}".format(exc))
        return 1
    print("Cropped page {} to {}; evidence: {}".format(args.page, output, sidecar))
    return 0


def number_tokens(text):
    tokens = []
    if not isinstance(text, str):
        return tokens
    for match in NUMBER_RE.finditer(text):
        raw = match.group("number") + (match.group("unit") or "")
        digits = re.sub(r"[^0-9]", "", match.group("number"))
        is_single_integer = (
            re.fullmatch(r"[+-]?\d", match.group("number")) is not None
            and not match.group("unit")
        )
        if is_single_integer or not digits:
            continue
        tokens.append(re.sub(r"\s+", " ", raw).strip())
    return tokens


def explanation_keys(explanations):
    keys = set()
    if not isinstance(explanations, dict):
        return keys
    for key, explanation in explanations.items():
        nonempty = (
            isinstance(explanation, str) and bool(explanation.strip())
        ) or (
            isinstance(explanation, list) and any(isinstance(item, str) and item.strip() for item in explanation)
        ) or (
            isinstance(explanation, dict) and bool(explanation)
        )
        if nonempty and isinstance(key, str):
            keys.add(normalize_text(key))
    return keys


def notes_words(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return set(WORD_RE.findall(normalized))


def jaccard(left, right):
    if not left and not right:
        return 1.0
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def command_check(args):
    index = load_index(args.index)
    plan_path = Path(args.plan).expanduser().resolve()
    plan = read_json(plan_path, "plan")
    if not isinstance(plan, dict):
        raise BadInput("Plan must be a JSON object.")
    meta = plan.get("meta")
    slides = plan.get("slides")
    if not isinstance(meta, dict) or not isinstance(slides, list):
        raise BadInput("Plan must contain object meta and list slides.")

    failures = []
    warnings = []
    checks = []

    def fail(code, message, slide=None):
        item = {"code": code, "message": message}
        if slide is not None:
            item["slide"] = slide
        failures.append(item)

    def warn(code, message, slide=None):
        item = {"code": code, "message": message}
        if slide is not None:
            item["slide"] = slide
        warnings.append(item)

    documents = [doc for doc in index["documents"] if isinstance(doc, dict)]
    source_values = meta.get("source_documents")
    source_documents = []
    if not isinstance(source_values, list):
        fail("source_documents", "meta.source_documents must be a list of SHA-256 values.")
        source_values = []
    elif not source_values:
        fail("source_documents", "meta.source_documents is empty.")
    for source_hash in source_values:
        if not isinstance(source_hash, str) or not source_hash.strip():
            fail("source_documents", "Every source document must be a nonempty SHA-256 string.")
            continue
        matches = [doc for doc in documents if doc.get("sha256") == source_hash]
        if not matches:
            fail("missing_source", "No indexed document has source SHA-256 {}.".format(source_hash))
        else:
            source_documents.extend(matches)
            if any(doc.get("status") in ("encrypted", "corrupt", "unavailable", "error", "missing") for doc in matches):
                warn("source_status", "Source {} has a failed or unavailable extraction status.".format(source_hash))
    # Preserve plan order while avoiding duplicate candidates from repeated hashes.
    unique_sources = []
    seen_ids = set()
    for doc in source_documents:
        identity = id(doc)
        if identity not in seen_ids:
            seen_ids.add(identity)
            unique_sources.append(doc)
    source_documents = unique_sources
    checks.append({
        "name": "source_documents",
        "passed": not any(item["code"] in ("source_documents", "missing_source") for item in failures),
        "declared": len(source_values),
        "resolved": len(source_documents),
    })

    constraints = meta.get("constraints", {})
    if constraints is None:
        constraints = {}
    if not isinstance(constraints, dict):
        fail("constraints", "meta.constraints must be an object when present.")
        constraints = {}
    max_slides = constraints.get("max_slides")
    exact_slides = constraints.get("slide_count")
    if exact_slides is not None:
        if isinstance(exact_slides, bool) or not isinstance(exact_slides, int) or exact_slides < 1:
            fail("slide_count", "meta.constraints.slide_count must be a positive integer.")
        elif len(slides) != exact_slides:
            fail("slide_count", "Plan has {} slides but the case requires exactly {}.".format(len(slides), exact_slides))
    if max_slides is not None:
        if isinstance(max_slides, bool) or not isinstance(max_slides, int) or max_slides < 1:
            fail("max_slides", "meta.constraints.max_slides must be a positive integer.")
        elif len(slides) > max_slides:
            fail("max_slides", "Plan has {} slides, exceeding max_slides={}.".format(len(slides), max_slides))
    checks.append({
        "name": "max_slides",
        "passed": not any(item["code"] in ("max_slides", "slide_count") for item in failures),
        "slide_count": len(slides),
        "maximum": max_slides,
        "required_exact": exact_slides,
    })

    narrative = meta.get("narrative")
    narrative_keys = ("problem", "method", "results", "limitations")
    if not isinstance(narrative, dict):
        fail("narrative", "meta.narrative must define problem, method, results and limitations.")
        narrative = {}
    for key in narrative_keys:
        item = narrative.get(key)
        if not isinstance(item, dict) or not isinstance(item.get("statement"), str) or not item["statement"].strip():
            fail("narrative", "Narrative element '{}' needs a nonempty statement.".format(key))
    talk_order = narrative.get("talk_order")
    if not isinstance(talk_order, list) or not talk_order:
        fail("narrative", "Narrative needs a nonempty talk_order list.")
    checks.append({"name": "narrative", "passed": not any(item["code"] == "narrative" for item in failures),
                   "required_elements": list(narrative_keys)})

    page_cache = {}

    def page_text(doc, page_number):
        key = (doc.get("document_id"), page_number)
        if key not in page_cache:
            try:
                page_cache[key] = (read_page(index, doc, page_number), None)
            except BadInput as exc:
                page_cache[key] = (None, str(exc))
        return page_cache[key]

    def matching_quote_documents(page_number, quote, paper_ref=None, document=None):
        candidates = []
        errors = []
        for doc in source_documents:
            if document and document not in (doc.get("document_id"), doc.get("sha256"), doc.get("path"), Path(doc.get("path", "")).name):
                continue
            text, error = page_text(doc, page_number)
            if error:
                errors.append(error)
                continue
            normalized = normalize_text(text)
            if normalize_text(quote) in normalized and (
                paper_ref is None or normalize_text(paper_ref) in normalized
            ):
                candidates.append(doc.get("document_id"))
        return candidates, errors

    slide_results = []
    seen_slide_indexes = set()
    seen_notes = {}
    for position, slide in enumerate(slides, 1):
        if not isinstance(slide, dict):
            fail("slide_structure", "Slide at position {} must be an object.".format(position), position)
            slide_results.append({"index": position, "passed": False, "failures": ["slide_structure"]})
            continue
        before = len(failures)
        slide_index = slide.get("index", position)
        if isinstance(slide_index, bool) or not isinstance(slide_index, int) or slide_index < 1:
            fail("slide_index", "Slide index must be a positive integer.", position)
            slide_index = position
        elif slide_index in seen_slide_indexes:
            fail("slide_index", "Duplicate slide index {}.".format(slide_index), slide_index)
        seen_slide_indexes.add(slide_index)
        slide_check_results = []
        title = slide.get("title")
        claim = slide.get("claim")
        if not isinstance(title, str) or not title.strip():
            fail("title", "Slide title must be a nonempty string.", slide_index)
            title = "" if not isinstance(title, str) else title
        if not isinstance(claim, str):
            fail("claim", "Slide claim must be a string.", slide_index)
            claim = ""
        bullets = slide.get("bullets", [])
        if not isinstance(bullets, list):
            fail("bullets", "Slide bullets must be a list.", slide_index)
            bullets = []
        evidence = slide.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            fail("evidence", "Slide must contain a nonempty evidence list.", slide_index)
            evidence = evidence if isinstance(evidence, list) else []
        figures = slide.get("figures", [])
        if not isinstance(figures, list):
            fail("figures", "Slide figures must be a list.", slide_index)
            figures = []
        explanations = slide.get("number_explanations", {})
        if explanations is None:
            explanations = {}
        if not isinstance(explanations, dict):
            fail("number_explanations", "number_explanations must be an object.", slide_index)
            explanations = {}

        displayed_parts = [title, claim]
        for bullet_position, bullet in enumerate(bullets):
            if not isinstance(bullet, dict):
                fail("bullet", "Bullet {} must be an object.".format(bullet_position), slide_index)
                continue
            text = bullet.get("text")
            if not isinstance(text, str):
                fail("bullet", "Bullet {} text must be a string.".format(bullet_position), slide_index)
            else:
                displayed_parts.append(text)
            references = bullet.get("evidence", [])
            if not isinstance(references, list):
                fail("bullet_evidence", "Bullet {} evidence must be a list of zero-based indices.".format(bullet_position), slide_index)
            else:
                for reference in references:
                    if isinstance(reference, bool) or not isinstance(reference, int) or not 0 <= reference < len(evidence):
                        fail("bullet_evidence", "Bullet {} has invalid evidence reference {!r}.".format(bullet_position, reference), slide_index)

        evidence_results = []
        normalized_evidence = []
        for evidence_position, item in enumerate(evidence):
            result = {"evidence": evidence_position, "passed": False, "matched_documents": []}
            if not isinstance(item, dict):
                fail("evidence_structure", "Evidence {} must be an object.".format(evidence_position), slide_index)
                evidence_results.append(result)
                continue
            locator = item.get("locator")
            quote = item.get("quote")
            page_number = item.get("page")
            valid = True
            if not isinstance(locator, str) or not locator.strip():
                fail("locator", "Evidence {} needs a nonempty locator.".format(evidence_position), slide_index)
                valid = False
            if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
                fail("page", "Evidence {} needs an integer 1-based page.".format(evidence_position), slide_index)
                valid = False
            if not isinstance(quote, str) or not quote.strip():
                fail("quote", "Evidence {} needs a nonempty verbatim quote.".format(evidence_position), slide_index)
                valid = False
            if valid:
                normalized_quote = normalize_text(quote)
                normalized_evidence.append(normalized_quote)
                matches, errors = matching_quote_documents(page_number, quote, document=item.get("document"))
                result["matched_documents"] = matches
                if matches:
                    result["passed"] = True
                else:
                    available = False
                    for doc in source_documents:
                        pages = doc.get("pages", [])
                        if isinstance(pages, list) and any(isinstance(page, dict) and page.get("page") == page_number for page in pages):
                            available = True
                            break
                    code = "quote_mismatch" if available else "missing_page"
                    detail = "Evidence {} quote was not found on page {} of any source document.".format(evidence_position, page_number)
                    if errors:
                        detail += " " + " | ".join(sorted(set(errors))[:3])
                    fail(code, detail, slide_index)
            evidence_results.append(result)
        evidence_passed = bool(evidence) and all(result["passed"] for result in evidence_results)
        slide_check_results.append({"name": "evidence", "passed": evidence_passed})

        figure_results = []
        for figure_position, figure in enumerate(figures):
            result = {"figure": figure_position, "passed": False, "matched_documents": []}
            if not isinstance(figure, dict):
                fail("figure_structure", "Figure {} must be an object.".format(figure_position), slide_index)
                figure_results.append(result)
                continue
            paper_ref = figure.get("paper_ref")
            caption_quote = figure.get("caption_quote")
            page_number = figure.get("page")
            image = figure.get("image")
            valid = True
            if not isinstance(paper_ref, str) or not paper_ref.strip():
                fail("paper_ref", "Figure {} needs a nonempty paper_ref.".format(figure_position), slide_index)
                valid = False
            if not isinstance(caption_quote, str) or not caption_quote.strip():
                fail("caption_quote", "Figure {} needs a nonempty caption_quote.".format(figure_position), slide_index)
                valid = False
            else:
                displayed_parts.append(caption_quote)
            if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
                fail("page", "Figure {} needs an integer 1-based page.".format(figure_position), slide_index)
                valid = False
            if not isinstance(image, str) or not image.strip():
                fail("figure_image", "Figure {} needs an image path.".format(figure_position), slide_index)
                valid = False
            else:
                image_path = Path(image).expanduser()
                if not image_path.is_absolute():
                    image_path = plan_path.parent / image_path
                result["image"] = str(image_path)
                if not image_path.is_file():
                    fail("figure_image", "Figure image does not exist: {}.".format(image_path), slide_index)
                    valid = False
                else:
                    sidecar_path = Path(str(image_path) + ".json")
                    if sidecar_path.is_file():
                        try:
                            sidecar = read_json(str(sidecar_path), "figure crop sidecar")
                            source_hash = sidecar.get("source_pdf_sha256")
                            if source_hash not in source_values:
                                fail("figure_provenance", "Crop sidecar source hash is not declared in meta.source_documents.", slide_index)
                                valid = False
                            if sidecar.get("page") != page_number:
                                fail("figure_provenance", "Crop sidecar page differs from the figure's cited page.", slide_index)
                                valid = False
                            if sidecar.get("output_sha256") != sha256_file(str(image_path)):
                                fail("figure_provenance", "Figure image hash differs from its crop sidecar.", slide_index)
                                valid = False
                            result["crop_sidecar"] = str(sidecar_path)
                        except (BadInput, OSError) as exc:
                            fail("figure_provenance", "Cannot validate crop sidecar: {}".format(exc), slide_index)
                            valid = False
                    else:
                        warn("figure_provenance", "Figure has no crop sidecar; visual provenance must be reviewed manually.", slide_index)
            if valid:
                matches, errors = matching_quote_documents(page_number, caption_quote, paper_ref, document=figure.get("document"))
                result["matched_documents"] = matches
                if matches:
                    result["passed"] = True
                else:
                    detail = "Figure {} paper_ref and caption_quote were not both verified on page {}.".format(figure_position, page_number)
                    if errors:
                        detail += " " + " | ".join(sorted(set(errors))[:3])
                    fail("figure_mismatch", detail, slide_index)
            figure_results.append(result)
        slide_check_results.append({
            "name": "figures", "passed": all(result["passed"] for result in figure_results),
        })

        combined_evidence = "".join(normalized_evidence)
        explained = explanation_keys(explanations)
        numeric_results = []
        seen_numbers = set()
        for displayed in displayed_parts:
            for token in number_tokens(displayed):
                identity = normalize_text(token)
                if identity in seen_numbers:
                    continue
                seen_numbers.add(identity)
                numeric_core = ""
                match = NUMBER_RE.search(token)
                if match:
                    numeric_core = normalize_text(match.group("number"))
                in_quote = identity in combined_evidence
                is_explained = identity in explained or (numeric_core and numeric_core in explained)
                passed = in_quote or is_explained
                numeric_results.append({"token": token, "passed": passed, "in_evidence": in_quote, "explained": is_explained})
                if not passed:
                    fail("unverified_number", "Displayed numeric token {!r} is absent from evidence quotes and number_explanations.".format(token), slide_index)
        slide_check_results.append({
            "name": "numbers", "passed": all(item["passed"] for item in numeric_results),
        })

        notes = slide.get("notes")
        similarity = None
        if not isinstance(notes, str) or not notes.strip():
            fail("notes", "Slide notes must exist and be a nonempty string.", slide_index)
            notes_passed = False
        else:
            displayed_text = "\n".join(part for part in displayed_parts if isinstance(part, str))
            similarity = jaccard(notes_words(notes), notes_words(displayed_text))
            notes_passed = similarity <= 0.75
            if not notes_passed:
                fail("notes_similarity", "Notes/displayed word Jaccard {:.4f} exceeds 0.75.".format(similarity), slide_index)
            normalized_notes = normalize_text(notes)
            if normalized_notes in seen_notes:
                fail("notes_duplicate", "Notes duplicate slide {}.".format(seen_notes[normalized_notes]), slide_index)
                notes_passed = False
            else:
                seen_notes[normalized_notes] = slide_index
        slide_check_results.append({"name": "notes", "passed": notes_passed, "jaccard": similarity})

        new_failures = failures[before:]
        slide_results.append({
            "index": slide_index,
            "title": title,
            "passed": not new_failures,
            "checks": slide_check_results,
            "evidence_results": evidence_results,
            "figure_results": figure_results,
            "numeric_results": numeric_results,
            "notes_jaccard": similarity,
            "failures": new_failures,
        })

    expected_indexes = list(range(1, len(slides) + 1))
    if sorted(index for index in seen_slide_indexes if isinstance(index, int)) != expected_indexes:
        warn("slide_sequence", "Slide indexes are not a contiguous 1-based sequence.")

    report = {
        "passed": not failures,
        "checks": checks,
        "failures": failures,
        "warnings": warnings,
        "slide_results": slide_results,
    }
    write_json(args.out, report)
    print("Check {}: {} failure(s), {} warning(s). Report: {}".format(
        "PASSED" if report["passed"] else "FAILED", len(failures), len(warnings), Path(args.out).resolve()
    ))
    return 0 if report["passed"] else 1


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="inventory files and extract page text")
    scan.add_argument("--input", action="append", required=True, help="input file or directory; repeatable")
    scan.add_argument("--work", required=True, help="working directory for page text")
    scan.add_argument("--out", required=True, help="output index JSON")
    scan.set_defaults(handler=command_scan)

    show = subparsers.add_parser("show", help="print original extracted page text")
    show.add_argument("--index", required=True)
    show.add_argument("--document", required=True)
    show.add_argument("--page", required=True, type=positive_int)
    show.add_argument("--chars", type=positive_int, default=4000)
    show.set_defaults(handler=command_show)

    render = subparsers.add_parser("render", help="render one PDF page with pdftoppm")
    render.add_argument("--pdf", required=True)
    render.add_argument("--page", required=True, type=positive_int)
    render.add_argument("--out", required=True)
    render.add_argument("--dpi", type=positive_int, default=150)
    render.set_defaults(handler=command_render)

    crop = subparsers.add_parser("crop", help="render a normalized PDF crop with pdftoppm")
    crop.add_argument("--pdf", required=True)
    crop.add_argument("--page", required=True, type=positive_int)
    crop.add_argument("--box", required=True, type=parse_box, help="normalized X,Y,W,H")
    crop.add_argument("--out", required=True)
    crop.add_argument("--dpi", type=positive_int, default=200)
    crop.set_defaults(handler=command_crop)

    check = subparsers.add_parser("check", help="validate a unified deck plan")
    check.add_argument("--index", required=True)
    check.add_argument("--plan", required=True)
    check.add_argument("--out", required=True)
    check.set_defaults(handler=command_check)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except BadInput as exc:
        eprint("{}: {}".format(args.command, exc))
        return 2
    except (OSError, UnicodeError) as exc:
        eprint("{}: {}".format(args.command, exc))
        return 2


if __name__ == "__main__":
    sys.exit(main())
