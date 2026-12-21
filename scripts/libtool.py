#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""libtool.py - evidence-checked, journaled organization of a research file library.

Python standard library only (>= 3.8).  Every command is deterministic; nothing in
this file calls a model or a network service.  Commands:

  scan      inventory a tree and extract text evidence (read-only on the input)
  plan      validate agent-written decisions against the evidence, build a plan
  apply     execute a plan with a write-ahead journal (idempotent, never overwrites)
  rollback  undo journaled operations in reverse order
  verify    audit coverage, hashes and journal; write catalog / index / report
  search    query the catalog (free text or field:value terms)
  audit     compare an existing catalog (CSV/JSON) with the scanned files
  show      print compact evidence for one scanned file
  result    assemble result.json from the case output contract

Exit codes: 0 = command completed (warnings may remain), 1 = completed but the
result is incomplete or failed a check, 2 = bad input / cannot run.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
import zlib
from pathlib import Path

VERSION = "1.1.0"
CHUNK = 1 << 20
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl", ".yaml",
    ".yml", ".toml", ".ini", ".cfg", ".bib", ".ris", ".enw", ".nbib", ".html",
    ".htm", ".xml", ".tex", ".biblatex", ".log", ".org", ".py", ".r", ".sh",
    ".ipynb", ".m", ".c", ".cpp", ".h", ".java", ".js", ".ts", ".sql", ".rdf",
    ".ttl", ".n3", ".gml", ".graffleml", ".fa", ".fasta", ".pdb", ".cif", ".mmcif",
}
OFFICE_MAP = {
    ".docx": ["word/document.xml"], ".xlsx": ["xl/sharedStrings.xml", "xl/workbook.xml"],
    ".pptx": None, ".odt": ["content.xml"], ".ods": ["content.xml"], ".odp": ["content.xml"],
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".bmp", ".webp", ".heic", ".svg"}
AUDIO_VIDEO_EXTS = {".mp3", ".mp4", ".wav", ".mov", ".avi", ".m4a", ".flac", ".wmv", ".mkv"}
ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>\\^\[\]{}]+)", re.I)
ARXIV_RE = re.compile(r"arxiv[:\s]*((?:\d{4}\.\d{4,5})(?:v\d+)?|[a-z\-]+/\d{7}(?:v\d+)?)", re.I)
ISBN_RE = re.compile(r"ISBN(?:-1[03])?[:\s]*([\d\-Xx]{10,17})")
YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
TYPE_DIRS = {
    "journal-article": "journal-articles", "preprint": "preprints", "conference-paper": "conference-papers",
    "book": "books", "book-chapter": "book-chapters", "thesis": "theses", "supplement": "supplements",
    "dataset": "datasets", "code": "code", "note": "notes", "admin": "admin", "presentation": "presentations",
    "poster": "posters", "report": "reports", "patent": "patents", "manuscript": "manuscripts",
    "other": "other",
}
VERSION_RANK = {"published": 5, "erratum": 5, "accepted": 4, "manuscript": 3, "preprint": 2, "revised": 3}
FIELDS = ("title", "authors", "year", "venue", "doi", "type")


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def die(msg, code=2):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(code)


def info(msg):
    print(msg)


def load_json(path, default=None):
    if path is None:
        return default
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except ValueError as exc:
        die("invalid JSON in %s: %s" % (path, exc))


def dump_json(obj, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1, sort_keys=False)
        fh.write("\n")
    os.replace(str(tmp), str(path))


def norm(value):
    """Comparison form: NFKC, lower-case, letters/digits/CJK only."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).lower()
    return re.sub(r"[^0-9a-z\u00c0-\u024f\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", "", text)


def sha256_file(path, limit=None):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                block = fh.read(CHUNK)
                if not block:
                    break
                h.update(block)
    except OSError:
        return None
    return h.hexdigest()


def rel(path, root):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).as_posix()


def safe_rel(base, candidate):
    """Reject absolute paths and parent traversal; return a normalized relative path."""
    p = Path(candidate)
    if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", candidate):
        raise ValueError("path must be relative and must not contain '..': %s" % candidate)
    return Path(*[x for x in p.parts if x not in (".", "")])


# ---------------------------------------------------------------- text decoding

def decode_bytes(raw):
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc), enc, "certain"
        except UnicodeDecodeError:
            pass
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16"), "utf-16", "certain"
        except UnicodeError:
            pass
    try:
        return raw.decode("gb18030"), "gb18030", "probable"
    except UnicodeDecodeError:
        pass
    return raw.decode("latin-1"), "latin-1", "last-resort"


MOJIBAKE_RE = re.compile("[\u00c3\u00c2\u00e2][\u0080-\u00bf\u20ac\ufffd]|\ufffd")


def fix_mojibake(text):
    """Reverse the common UTF-8-read-as-latin1 / GBK damage. Returns (text, fixed)."""
    if not MOJIBAKE_RE.search(text):
        return text, False
    for enc in ("utf-8", "gb18030"):
        try:
            fixed = text.encode("latin-1").decode(enc)
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if not MOJIBAKE_RE.search(fixed):
            return fixed, True
    return text, False


# ---------------------------------------------------------------- PDF handling

PDF_STRING_RE = re.compile(
    rb"/(Title|Author|Subject|Keywords|Creator|Producer)\s*((?:\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>))", re.S)


def pdf_unescape(raw):
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        c = raw[i]
        if c == 0x5C and i + 1 < n:
            nxt = raw[i + 1]
            simple = {0x6E: 0x0A, 0x72: 0x0D, 0x74: 0x09, 0x62: 0x08, 0x66: 0x0C}
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
            elif 0x30 <= nxt <= 0x37:
                j = i + 1
                oct_digits = b""
                while j < n and j < i + 4 and 0x30 <= raw[j] <= 0x37:
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
            else:
                if nxt in (0x28, 0x29, 0x5C):
                    out.append(nxt)
                i += 2
        else:
            out.append(c)
            i += 1
    data = bytes(out)
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be", "replace")
    return data.decode("latin-1")


def pdf_string(token):
    if token.startswith(b"("):
        return pdf_unescape(token[1:-1])
    hexpart = re.sub(rb"[^0-9A-Fa-f]", b"", token[1:-1])
    data = bytes.fromhex(hexpart.decode("ascii")) if len(hexpart) % 2 == 0 else b""
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be", "replace")
    return data.decode("latin-1") if data else ""


XMP_TAGS = ("dc:title", "dc:creator", "prism:publicationName", "prism:doi", "crossmark:doi",
            "prism:volume", "prism:number", "prism:pageRange", "prism:coverDate", "dc:date",
            "datacite:publicationYear", "xmp:CreateDate", "xmp:CreatorTool", "pdf:Keywords")


def pdf_metadata(raw):
    meta = {}
    for match in PDF_STRING_RE.finditer(raw[:4 * CHUNK]):
        key = match.group(1).decode("ascii").lower()
        value = pdf_string(match.group(2)).strip()
        if value and key not in meta:
            meta[key] = value
    for packet in re.findall(rb"<x:xmpmeta.*?</x:xmpmeta>", raw, re.S):
        try:
            xmp = packet.decode("utf-8", "replace")
        except Exception:
            continue
        for tag in XMP_TAGS:
            if tag in meta:
                continue
            found = re.search(r"<%s[^>]*>([^<]+)</%s>" % (re.escape(tag), re.escape(tag)), xmp)
            if found and found.group(1).strip():
                meta[tag] = found.group(1).strip()
    return meta


def pdf_streams(raw):
    """Yield (object_dict_bytes, decoded_stream_bytes) for every stream object."""
    for match in re.finditer(rb"(\d+)\s+\d+\s+obj\b", raw):
        start = match.end()
        end = raw.find(b"endobj", start)
        body = raw[start:end if end > 0 else start + CHUNK]
        sm = re.search(rb"stream(?:\r\n|\n|\r)", body)
        if not sm:
            continue
        head = body[:sm.start()]
        data = body[sm.end():]
        tail = data.rfind(b"endstream")
        if tail >= 0:
            data = data[:tail]
        if b"/FlateDecode" in head:
            try:
                data = zlib.decompressobj().decompress(data)
            except zlib.error:
                continue
        yield int(match.group(1)), head, data


def parse_tounicode(data):
    """Parse a ToUnicode CMap stream into {codepoint: text}."""
    cmap = {}
    text = data.decode("latin-1", "replace")
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            try:
                cmap[int(src, 16)] = bytes.fromhex(dst).decode("utf-16-be", "replace")
            except ValueError:
                pass
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for lo, hi, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            try:
                lo_i, hi_i, base = int(lo, 16), int(hi, 16), int(dst, 16)
                if 0 <= hi_i - lo_i <= 65535:
                    for code in range(lo_i, hi_i + 1):
                        cmap[code] = chr(base + code - lo_i)
            except ValueError:
                pass
    return cmap


def pdf_fallback_text(raw):
    """Minimal content-stream extraction. Low quality; used only when no PDF tool exists."""
    fonts = {}
    for num in re.finditer(rb"(\d+)\s+\d+\s+obj\b", raw):
        start = num.end()
        end = raw.find(b"endobj", start)
        body = raw[start:end if end > 0 else start + 4096]
        base = re.search(rb"/BaseFont\s*/([^\s/\[\]<>()]+)", body)
        uni = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R", body)
        if base:
            fonts[int(num.group(1))] = {"name": base.group(1).decode("latin-1"), "cmap_obj": int(uni.group(1)) if uni else None}
    stream_cmaps = {}
    for obj_num, head, data in pdf_streams(raw):
        if b"beginbfchar" in data or b"beginbfrange" in data:
            stream_cmaps[obj_num] = parse_tounicode(data)
    for font in fonts.values():
        if font["cmap_obj"] in stream_cmaps:
            font["cmap"] = stream_cmaps[font["cmap_obj"]]
    name_to_font = {f["name"].lstrip("/"): f for f in fonts.values()}
    token_re = re.compile(
        rb"\((?:\\.|[^\\()])*\)|<[0-9A-Fa-f\s]*>|\[(?:[^\[\]\\]|\\.)*\]|/[^\s/\[\]()<>{}]+\s+[-\d.]+\s+Tf|\bTJ\b|\bTj\b|\bTd\b|\bTD\b|\bT\*\b|\bET\b|'(?:\\.|[^\\'])*'", re.S)
    out = []
    current = None
    for obj_num, head, data in pdf_streams(raw):
        if not (b"BT" in data and (b"Tj" in data or b"TJ" in data)):
            continue
        for token in token_re.finditer(data):
            tok = token.group(0)
            if tok.startswith(b"/") and tok.endswith(b"Tf"):
                fname = tok[1:].split()[0].decode("latin-1")
                current = name_to_font.get(fname)
            elif tok.startswith(b"("):
                out.append(pdf_unescape(tok[1:-1]))
            elif tok.startswith(b"<") and not tok.startswith(b"<<"):
                hexpart = re.sub(rb"[^0-9A-Fa-f]", b"", tok[1:-1])
                cmap = current.get("cmap") if current else None
                if cmap:
                    width = 4 if max(cmap) > 255 else 2
                    codes = [hexpart[i:i + width] for i in range(0, len(hexpart) - width + 1, width)]
                    out.append("".join(cmap.get(int(code, 16), "") for code in codes))
                else:
                    out.append(pdf_string(tok))
            elif tok in (b"Td", b"TD", b"T*", b"ET") or tok.startswith(b"'"):
                out.append("\n")
        out.append("\n")
    text = "".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def pdf_pages(raw):
    return len(re.findall(rb"/Type\s*/Page(?![s/\w])", raw[:32 * CHUNK]))


def run_pdftotext(path, workdir):
    exe = shutil.which("pdftotext")
    if not exe:
        return None, None
    fd, tmp = tempfile.mkstemp(prefix="pdftotext-", suffix=".txt", dir=str(workdir))
    os.close(fd)
    try:
        with open(tmp, "wb") as out:
            proc = subprocess.run([exe, "-layout", "-enc", "UTF-8", str(path), tmp], stdout=out, stderr=subprocess.DEVNULL, timeout=120)
        text = Path(tmp).read_text(encoding="utf-8", errors="replace") if proc.returncode == 0 else None
        if proc.returncode != 0:
            return None, "pdftotext-failed"
        return text, None
    except (OSError, subprocess.SubprocessError):
        return None, "pdftotext-failed"
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def run_pypdf(path):
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        return None, None
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return None, "encrypted"
        return "\n".join((page.extract_text() or "") for page in reader.pages), None
    except Exception as exc:  # noqa: BLE001
        return None, "pypdf-failed: %s" % type(exc).__name__


def extract_pdf(path, raw, workdir):
    result = {"pages": None, "extractor": None, "text": "", "status": "ok", "problem": None, "pdf_meta": {}}
    if not raw.startswith(b"%PDF-"):
        result.update(status="corrupt", problem="missing %PDF header")
        return result
    result["pdf_meta"] = pdf_metadata(raw)
    result["pages"] = pdf_pages(raw) or None
    encrypted = bool(re.search(rb"/Encrypt\b", raw[:8 * CHUNK]))
    text = problem = None
    for extractor in ("pdftotext", "pypdf", "stdlib-fallback"):
        if extractor == "pdftotext":
            text, problem = run_pdftotext(path, workdir)
        elif extractor == "pypdf":
            text, problem = run_pypdf(path)
        else:
            try:
                text, problem = pdf_fallback_text(raw), None
            except Exception as exc:  # noqa: BLE001
                text, problem = None, "stdlib-fallback-failed: %s" % type(exc).__name__
        if text is not None:
            result["extractor"] = extractor
            break
    if text is None:
        result.update(status="encrypted" if encrypted else "unreadable", problem=problem)
        return result
    letters = sum(1 for ch in text if ch.isalnum())
    pages = result["pages"] or 1
    if letters == 0:
        result.update(text="", status="encrypted" if encrypted else "no_text_layer",
                      problem="encrypted PDF; no password was supplied" if encrypted else "no characters extracted; OCR is required")
    elif letters < 15 * pages:
        result.update(text=text, status="little_text", problem="few characters per page (%d / %d pages); possibly scanned" % (letters, pages))
    else:
        result["text"] = text
    if encrypted and result["status"] == "ok":
        result["problem"] = "opened with an empty user password"
    if not raw.rstrip().endswith(b"%%EOF") and b"%%EOF" not in raw[-4096:]:
        result["status"] = "damaged" if result["status"] == "ok" else result["status"]
        result["problem"] = "file is truncated (no %%EOF); extracted text may be incomplete" + ("; " + result["problem"] if result.get("problem") else "")
    return result


# ---------------------------------------------------------------- structured text

def parse_bib(text):
    entries = []
    for match in re.finditer(r"@(\w+)\s*[{(]\s*([^,\s{}()]+)\s*,(.*?)\n\}", text, re.S):
        fields = {}
        for field in re.finditer(r"(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|\d+|[^\s,]+)", match.group(3)):
            value = field.group(2).strip().strip("{}\"")
            fields.setdefault(field.group(1).lower(), value)
        entries.append({"entry_type": match.group(1).lower(), "key": match.group(2), "fields": fields})
    return entries


def parse_ris(text):
    rec = {}
    tagmap = {"TI": "title", "T1": "title", "AU": "authors", "A1": "authors", "PY": "year", "Y1": "year",
              "JO": "venue", "T2": "venue", "JF": "venue", "DO": "doi", "UR": "url", "TY": "type"}
    for line in text.splitlines():
        match = re.match(r"\s*([A-Z][A-Z0-9])\s{0,2}-\s?(.*)$", line)
        if not match:
            continue
        key = tagmap.get(match.group(1), match.group(1).lower())
        rec.setdefault(key, []).append(match.group(2).strip())
    return {k: (v if k in ("authors",) else v[0] if len(v) == 1 else v) for k, v in rec.items()}


def parse_flat(text, ext):
    if ext in (".json", ".jsonl"):
        try:
            data = json.loads(text)
        except ValueError:
            try:
                data = [json.loads(line) for line in text.splitlines() if line.strip()]
            except ValueError:
                return {"_parse_error": "invalid JSON"}
        if isinstance(data, list):
            return {"_list_length": len(data), "_items": data[:20]} if len(json.dumps(data[:20])) < 6000 else {"_list_length": len(data)}
        return data if isinstance(data, dict) else {"_value": data}
    flat = {}
    if ext in (".yaml", ".yml"):
        parents = []
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip())
            match = re.match(r"\s*([^\s:#][^:]*):\s*(.*)$", line)
            if not match:
                continue
            while parents and parents[-1][0] >= indent:
                parents.pop()
            key = ".".join([p[1] for p in parents] + [match.group(1).strip()])
            value = match.group(2).strip()
            if value:
                flat.setdefault(key, value[:300])
            else:
                parents.append((indent, match.group(1).strip()))
        return flat
    if ext in (".csv", ".tsv"):
        sep = "\t" if ext == ".tsv" else ","
        rows = list(csv.reader(text.splitlines(), delimiter=sep))
        return {"_header": rows[0] if rows else [], "_rows": max(len(rows) - 1, 0), "_first_rows": rows[1:4]}
    return {}


def office_text(path, ext):
    try:
        with zipfile.ZipFile(str(path)) as zf:
            names = zf.namelist()
            targets = OFFICE_MAP.get(ext)
            if targets is None:
                targets = sorted(n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n))
            chunks = []
            for name in targets:
                if name in names:
                    xml = zf.read(name).decode("utf-8", "replace")
                    if name.endswith("sharedStrings.xml") or name.endswith("document.xml") or "slide" in name:
                        chunks.append(" ".join(re.findall(r"<(?:w:t|t)(?:\s[^>]*)?>([^<]*)<", xml)))
            if ext == ".xlsx" and "xl/sharedStrings.xml" not in names:
                return names, ""
            return names, "\n".join(chunks)
    except (zipfile.BadZipFile, OSError) as exc:
        return [], "zip-error: %s" % exc


# ---------------------------------------------------------------- scan

def sniff(raw):
    if raw.startswith(b"%PDF-"):
        return "pdf"
    if raw[:4] == b"\x89PNG" or raw[:3] == b"\xff\xd8\xff" or raw[:4] in (b"II*\x00", b"MM\x00*") or raw.startswith(b"GIF8"):
        return "image"
    if raw.startswith(b"%!PS"):
        return "postscript"
    if raw.startswith(b"PK\x03\x04"):
        return "zip"
    if raw[:2] == b"\x1f\x8b":
        return "gzip"
    if b"\x00" in raw[:4096]:
        return "binary"
    return "text"


def cmd_scan(args):
    root = Path(args.input).resolve()
    if not root.is_dir():
        die("input directory not found: %s" % args.input)
    work = Path(args.work)
    text_dir = work / "text"
    text_dir.mkdir(parents=True, exist_ok=True)
    entries, errors = [], []
    walk_errors = []
    for dirpath, dirnames, filenames in os.walk(str(root), followlinks=False, onerror=lambda e: walk_errors.append(str(e))):
        dirnames.sort()
        filenames.sort()
        for name in dirnames:
            full = Path(dirpath) / name
            if full.is_symlink():
                filenames.append(name)
            else:
                try:
                    st = full.lstat()
                except OSError as exc:
                    errors.append({"path": rel(full, root), "error": str(exc)})
                    continue
                entries.append({"path": rel(full, root), "kind": "dir", "size": 0, "mtime": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(st.st_mtime)),
                                "mode": oct(stat.S_IMODE(st.st_mode)), "readable": os.access(str(full), os.R_OK),
                                "writable": os.access(str(full), os.W_OK), "executable": os.access(str(full), os.X_OK)})
        for name in filenames:
            full = Path(dirpath) / name
            path = rel(full, root)
            entry = {"path": path, "name": name, "ext": Path(name).suffix.lower()}
            try:
                st = full.lstat()
            except OSError as exc:
                errors.append({"path": path, "error": str(exc)})
                continue
            entry.update(size=st.st_size, mtime=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(st.st_mtime)),
                         mode=oct(stat.S_IMODE(st.st_mode)), inode="%s:%s" % (st.st_dev, st.st_ino),
                         nlink=getattr(st, "st_nlink", 1), owner=str(getattr(st, "st_uid", "")), group=str(getattr(st, "st_gid", "")))
            if full.is_symlink():
                try:
                    target = os.readlink(str(full))
                except OSError as exc:
                    target = None
                    errors.append({"path": path, "error": "readlink failed: %s" % exc})
                resolved = full.resolve()
                inside = str(resolved).startswith(str(root) + os.sep) or resolved == root
                entry.update(kind="symlink", symlink_target=target, readable=resolved.is_file() and os.access(str(resolved), os.R_OK),
                             writable=False, executable=False, broken=not resolved.exists(),
                             resolves_to=rel(resolved, root) if inside else str(resolved))
                if resolved.is_file() and os.access(str(resolved), os.R_OK):
                    entry["sha256"] = sha256_file(str(resolved))
                entries.append(entry)
                continue
            if not stat.S_ISREG(st.st_mode):
                entry.update(kind="other", readable=False, writable=False, executable=False)
                entries.append(entry)
                continue
            entry["kind"] = "file"
            entry["readable"] = os.access(str(full), os.R_OK)
            entry["writable"] = os.access(str(full), os.W_OK)
            entry["executable"] = os.access(str(full), os.X_OK)
            if not entry["readable"]:
                entry.update(sha256=None, media="unknown", text={"status": "permission_denied", "chars": 0})
                entries.append(entry)
                continue
            if st.st_size == 0:
                entry.update(sha256=hashlib.sha256(b"").hexdigest(), media="empty", text={"status": "empty", "chars": 0})
                entries.append(entry)
                continue
            try:
                with open(str(full), "rb") as fh:
                    head = fh.read(CHUNK)
            except OSError as exc:
                errors.append({"path": path, "error": str(exc)})
                entry.update(sha256=None, media="unknown", text={"status": "permission_denied", "chars": 0})
                entries.append(entry)
                continue
            entry["sha256"] = sha256_file(str(full))
            media = sniff(head)
            if entry["ext"] in OFFICE_MAP:
                media = "office"
            entry["media"] = media
            text_info = {"status": "ok", "chars": 0, "encoding": None, "extractor": None, "pages": None, "problem": None, "mojibake_fixed": False}
            text, structured = "", {}
            if media == "pdf" or entry["ext"] == ".pdf":
                with open(str(full), "rb") as fh:
                    raw = fh.read()
                pdf = extract_pdf(full, raw, work)
                text = pdf["text"]
                text_info.update(status=pdf["status"], extractor=pdf["extractor"], pages=pdf["pages"], problem=pdf["problem"], chars=len(text))
                structured["pdf_meta"] = pdf["pdf_meta"]
            elif media == "office":
                names, otext = office_text(full, entry["ext"])
                text = otext
                structured["zip_members"] = names[:50]
                text_info.update(extractor="zip-xml", chars=len(text), status="ok" if text.strip() else "no_text_layer",
                                 problem=None if text.strip() else "no text in document parts; may contain only images")
            elif media == "zip" or media == "gzip":
                text_info.update(status="binary", problem="archive; members listed, contents not extracted")
                try:
                    with zipfile.ZipFile(str(full)) as zf:
                        structured["zip_members"] = zf.namelist()[:200]
                except Exception:  # noqa: BLE001
                    structured["zip_members"] = []
            elif entry["ext"] in IMAGE_EXTS or entry["ext"] in AUDIO_VIDEO_EXTS:
                text_info.update(status="no_text_layer", problem="image/audio/video file; OCR or transcription would be required")
            elif media == "binary" and entry["ext"] not in TEXT_EXTS:
                text_info.update(status="binary", problem="binary file without a supported parser")
            else:
                with open(str(full), "rb") as fh:
                    raw = fh.read()
                text, enc, conf = decode_bytes(raw)
                text, fixed = fix_mojibake(text)
                text_info.update(encoding=enc, encoding_confidence=conf, mojibake_fixed=fixed, extractor="text", chars=len(text))
                if entry["ext"] == ".bib":
                    structured["bib_entries"] = parse_bib(text)
                elif entry["ext"] in (".ris", ".enw", ".nbib"):
                    structured["ris"] = parse_ris(text)
                elif entry["ext"] in TEXT_EXTS:
                    structured.update(parse_flat(text, entry["ext"]))
            text_info["chars"] = len(text)
            entry["text"] = text_info
            if text.strip():
                digest = entry["sha256"] or hashlib.sha256(path.encode("utf-8")).hexdigest()
                ref = "text/%s.txt" % digest
                (work / ref).write_text(text, encoding="utf-8")
                entry["text_ref"] = ref
                ids = {"doi": sorted({m.rstrip(".,;:)" + "'\"") for m in DOI_RE.findall(text)}),
                       "arxiv": sorted({m.lower() for m in ARXIV_RE.findall(text)}),
                       "isbn": sorted({m.replace(" ", "") for m in ISBN_RE.findall(text)})}
                years = {}
                for year in YEAR_RE.findall(text):
                    years[year] = years.get(year, 0) + 1
                ids["year"] = [y for y, _ in sorted(years.items(), key=lambda kv: -kv[1])[:6]]
                entry["identifiers"] = ids
                entry["sample"] = re.sub(r"\s+", " ", text)[: args.sample]
            else:
                entry["identifiers"] = {}
            entry["structured"] = structured
            entries.append(entry)
    files = [e for e in entries if e["kind"] == "file"]
    by_sha = {}
    for entry in files:
        if entry.get("sha256"):
            by_sha.setdefault(entry["sha256"], []).append(entry["path"])
    dup_groups = [g for g in by_sha.values() if len(g) > 1]
    by_inode = {}
    for entry in files:
        by_inode.setdefault(entry.get("inode"), []).append(entry["path"])
    hardlink_groups = [g for g in by_inode.values() if len(g) > 1]
    summary = {
        "generated_at": now(), "libtool_version": VERSION, "input_root": str(root),
        "counts": {"entries": len(entries), "files": len(files), "dirs": sum(1 for e in entries if e["kind"] == "dir"),
                   "symlinks": sum(1 for e in entries if e["kind"] == "symlink"), "other": sum(1 for e in entries if e["kind"] == "other"),
                   "unreadable": sum(1 for e in files if not e.get("readable")),
                   "text_status": _count_by([e["text"]["status"] for e in files if "text" in e]),
                   "media": _count_by([e.get("media") for e in files]), "ext": _count_by([e["ext"] or "(none)" for e in files])},
        "byte_duplicate_groups": dup_groups, "hardlink_groups": hardlink_groups,
        "not_writable": [e["path"] for e in entries if e.get("writable") is False],
        "errors": errors + [{"path": "(walk)", "error": e} for e in walk_errors],
        "empty_dirs": sorted(e["path"] for e in entries if e["kind"] == "dir" and not any(x["path"].startswith(e["path"] + "/") for x in entries)),
    }
    scan = {"summary": summary, "entries": entries}
    out = Path(args.out) if args.out else work / "scan.json"
    dump_json(scan, out)
    info("scan written to %s" % out)
    info(json.dumps(summary["counts"], ensure_ascii=False))
    for problem in summary["errors"]:
        info("ERROR  %s: %s" % (problem["path"], problem["problem"] if "problem" in problem else problem["error"]))
    if dup_groups:
        info("byte-identical groups: %d" % len(dup_groups))
        for group in dup_groups[:20]:
            info("  DUP %s" % " = ".join(group))
    for group in hardlink_groups[:20]:
        info("  HARDLINK %s" % " = ".join(group))
    shown = 0
    for entry in files:
        text = entry.get("text", {})
        if args.only and (args.only not in (text.get("status"), entry.get("media"), entry["ext"])):
            continue
        if shown >= args.max_lines:
            info("... %d more files are listed only in scan.json (use --only <status|ext> or --max-lines)" % (len(files) - shown))
            break
        shown += 1
        ids = entry.get("identifiers", {})
        flags = [k for k in ("doi", "arxiv", "isbn") if ids.get(k)]
        info(" | ".join([
            entry["path"], str(entry.get("media")), "%s B" % entry["size"], str(text.get("status")),
            str(text.get("extractor") or "no-extractor"), str(text.get("problem") or "no-problem"),
            " ".join("%s=%s" % (k, ";".join(ids[k][:2])) for k in flags) or "no-identifier",
            (entry.get("sample") or "")[: args.brief]]))
    return 1 if summary["errors"] else 0


def _count_by(values):
    out = {}
    for value in values:
        out[value] = out.get(value, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


# ---------------------------------------------------------------- naming rules

def surname(author):
    author = str(author).strip()
    if not author:
        return "unknown"
    if re.fullmatch(r"[\u4e00-\u9fff·]{2,4}", author):
        return author
    if "," in author:
        return author.split(",")[0].strip()
    parts = author.split()
    return parts[-1] if len(parts) > 1 else parts[0]


def slug(value, maxlen):
    text = unicodedata.normalize("NFKC", str(value)).lower().replace("&", " and ")
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text, flags=re.UNICODE)
    text = re.sub(r"-{2,}", "-", text).strip("-_")
    if len(text) > maxlen:
        cut = text[:maxlen].rsplit("-", 1)[0] if "-" in text[:maxlen] else text[:maxlen]
        text = cut.rstrip("-") or text[:maxlen]
    return text


def safe_filename(value, maxlen=150):
    text = unicodedata.normalize("NFKC", str(value))
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > maxlen:
        text = text[:maxlen].rsplit(" ", 1)[0].rstrip(" .-_") or text[:maxlen].rstrip()
    while len(text.encode("utf-8")) > 200:  # keep the name below common 255-byte path limits
        text = text[:-1].rstrip(" .-_")
    if text.split(".")[0].upper() in RESERVED:
        text = "_" + text
    return text or "unnamed"


def build_name(record, versioned):
    authors = record["fields"]["authors"]["value"] or []
    if isinstance(authors, str):
        authors = [authors]
    first = surname(authors[0]) if authors else "unknown-author"
    first_slug = slug(first, 40)
    if len(authors) > 1:
        first_slug += "-et_al"
    year = record["fields"]["year"]["value"] or "undated"
    title = record["fields"]["title"]["value"]
    record["name_basis"] = "title" if title else "original-file-name"
    if not title and not authors:
        return safe_filename(Path(record["original_path"]).stem + ("__" + slug(record["version"], 20) if record.get("version") and versioned else ""), 170)
    base = "%s_%s_%s" % (first_slug, year, slug(title, 70) if title else "untitled")
    if record.get("version") and versioned:
        base += "__" + slug(record["version"], 20)
    return safe_filename(base, 170)


# ---------------------------------------------------------------- plan

def as_field(value):
    if isinstance(value, dict):
        return value.get("value"), value.get("status"), value.get("source")
    return value, None, None


def field_evidence(value, entry):
    """Return (status, note) for a value against the file's own evidence."""
    if value in (None, "", []):
        return "missing", "not present in file; left empty"
    haystack = entry["_haystack"]
    name_hay = norm(entry["name"])
    values = value if isinstance(value, list) else [value]
    hits = sum(1 for v in values if norm(v) and norm(v) in haystack)
    if values and hits == len(values):
        return "verified", "found in the file's own content"
    if values and hits and isinstance(value, list):
        return "partial", "%d of %d entries found in the file" % (hits, len(values))
    if values and all(norm(v) in name_hay for v in values if norm(v)):
        return "from_filename", "only found in the file name"
    return "unverified", "not found in the extracted text (may be a parsing gap or an unsupported claim)"


def cmd_plan(args):
    scan = load_json(args.scan)
    if not scan:
        die("scan file missing: %s" % args.scan)
    decisions = {"items": [], "unprocessed": [], "root": ""}
    for path in (args.decisions if isinstance(args.decisions, list) else [args.decisions]):
        part = load_json(path)
        if part is None:
            die("decisions file missing or invalid: %s" % path)
        if part.get("root"):
            decisions["root"] = part["root"]
        decisions["items"].extend(part.get("items", []))
        decisions["unprocessed"].extend(part.get("unprocessed", []))
    root = decisions.get("root", "").strip("/")
    by_path = {}
    for entry in scan["entries"]:
        if entry["kind"] == "file":
            if root and not (entry["path"] == root or entry["path"].startswith(root + "/")):
                continue
            text = ""
            if entry.get("text_ref") and Path(args.work, entry["text_ref"]).exists():
                text = Path(args.work, entry["text_ref"]).read_text(encoding="utf-8", errors="replace")
            entry["_haystack"] = norm(text) + "|" + norm(json.dumps(entry.get("structured", {}), ensure_ascii=False))
            by_path[entry["path"]] = entry
    items = decisions.get("items", [])
    records, warnings, errors = [], [], []
    seen = {}
    for index, item in enumerate(items, 1):
        path = item.get("path")
        entry = by_path.get(path)
        if entry is None:
            errors.append("decision %d: path not found in the scan: %s" % (index, path))
            continue
        if path in seen:
            warnings.append("%s: listed more than once; only the first entry is used" % path)
            continue
        seen[path] = True
        if item.get("sha256") and item["sha256"] != entry.get("sha256"):
            errors.append("%s: sha256 in decisions does not match the file" % path)
            continue
        record = {"id": item.get("id") or "R%03d" % index, "original_path": path, "sha256": entry.get("sha256"),
                  "size": entry.get("size"), "mtime": entry.get("mtime"), "text_status": entry.get("text", {}).get("status"),
                  "extractor": entry.get("text", {}).get("extractor"), "text_ref": entry.get("text_ref"), "fields": {}}
        for name in FIELDS:
            if name == "type":
                continue
            value, declared, source = as_field(item.get(name))
            if declared in (None, "verified", "auto"):
                status, note = field_evidence(value, entry)
                if declared == "verified" and status not in ("verified", "partial", "missing"):
                    status = "unverified"
                    warnings.append("%s: %s declared verified but not found in the file's text" % (path, name))
            else:
                status, note = declared, "status set by the agent: %s" % (source or "no source given")
                if status != "missing":
                    warnings.append("%s: %s is '%s' (%s)" % (path, name, status, source or "no source"))
            if status == "missing" and name == "authors":
                value = []
            record["fields"][name] = {"value": value, "status": status, "evidence": note, "source": source}
        record["type"] = item.get("type") or "other"
        if record["type"] not in TYPE_DIRS:
            warnings.append("%s: unknown type '%s'; filed under other/" % (path, record["type"]))
            record["type"] = "other"
        tags = []
        for tag in item.get("tags") or []:
            value, evidence = (tag.get("value"), tag.get("evidence")) if isinstance(tag, dict) else (tag, None)
            probe = evidence or value
            status, note = field_evidence(probe, entry)
            if status in ("unverified", "from_filename"):
                warnings.append("%s: tag '%s' is %s" % (path, value, status))
            tags.append({"value": value, "status": status if status != "missing" else "unverified", "evidence": evidence or note})
        record["tags"] = tags
        for name in ("topic", "project", "version", "notes", "duplicate_of", "version_of", "language"):
            if item.get(name) not in (None, ""):
                record[name] = item[name]
        record["action"] = item.get("action") or "move"
        if record["action"] not in ("move", "keep", "duplicate", "archive", "exclude"):
                errors.append("%s: unknown action '%s'" % (path, record["action"]))
        record["target"] = item.get("target")
        records.append(record)
    unprocessed = []
    for item in decisions.get("unprocessed", []) or []:
        path = item.get("path")
        if path in by_path:
            unprocessed.append({"path": path, "reason": item.get("reason") or "no reason given", "sha256": by_path[path].get("sha256"),
                                "text_status": by_path[path].get("text", {}).get("status")})
        else:
            warnings.append("unprocessed entry not in scan: %s" % path)
    covered = set(seen) | {u["path"] for u in unprocessed}
    sha_keeper = {}
    for record in records:
        if record.get("sha256"):
            sha_keeper.setdefault(record["sha256"], record)
    for path, entry in by_path.items():
        keeper = sha_keeper.get(entry.get("sha256"))
        if path not in covered and keeper and entry["sha256"]:
            record = {"id": "R%03d" % (len(records) + 1), "original_path": path, "sha256": entry["sha256"], "size": entry.get("size"),
                      "mtime": entry.get("mtime"), "text_status": entry.get("text", {}).get("status"), "extractor": entry.get("text", {}).get("extractor"),
                      "text_ref": entry.get("text_ref"), "type": keeper["type"],
                      "fields": {name: dict(keeper["fields"][name], evidence="byte-identical copy of %s; values taken from that record" % keeper["original_path"]) for name in FIELDS if name != "type"},
                      "tags": list(keeper["tags"]), "topic": keeper.get("topic"), "action": "duplicate", "duplicate_of": keeper["original_path"],
                      "notes": "auto-detected: sha256 identical to %s" % keeper["original_path"]}
            records.append(record)
            covered.add(path)
    for path in by_path:
        if path not in covered:
            entry = by_path[path]
            if args.autofile:
                records.append(autofile_record(entry, len(records) + 1, args.work))
                warnings.append("%s: not covered by decisions; auto-filed as %s with missing fields left empty" % (path, records[-1]["type"]))
            else:
                errors.append("file not covered by any decision or unprocessed entry: %s" % path)
    if errors:
        for error in errors:
            info("ERROR  " + error)
        dump_json({"records": records, "unprocessed": unprocessed, "warnings": warnings, "errors": errors}, args.work and Path(args.work, "plan.errors.json") or "plan.errors.json")
        return 1
    # version clusters: records sharing a DOI or a normalised title (>= 15 chars) belong to one work
    parent = {r["id"]: r["id"] for r in records}

    def find(node):
        while parent[node] != node:
            node = parent[node]
        return node

    buckets = {}
    for record in records:
        doi = record["fields"]["doi"]["value"]
        title = norm(record["fields"]["title"]["value"])
        keys = ["doi:" + norm(doi)] if doi else []
        if len(title) >= 15:
            keys.append("title:" + title)
        for key in keys:
            buckets.setdefault(key, []).append(record["id"])
    for key, members in buckets.items():
        for member in members[1:]:
            parent[find(member)] = find(members[0])
    groups = {}
    for record in records:
        groups.setdefault(find(record["id"]), []).append(record)
    for key, members in groups.items():
        if len(members) < 2:
            continue
        primary = max(members, key=lambda r: (VERSION_RANK.get(r.get("version"), 1), r.get("size") or 0))
        for member in members:
            if member is not primary:
                member["version_of"] = member.get("version_of") or primary["original_path"]
                member["work_group"] = primary["id"]
        if len({m.get("version") for m in members}) < len(members):
            warnings.append("version cluster %s: %d files share a work; version labels are %s - state each version explicitly" % (
                key[:50], len(members), [m.get("version") for m in members]))
    # byte-identical files
    sha_index = {}
    for record in records:
        if record["sha256"]:
            sha_index.setdefault(record["sha256"], []).append(record)
    for sha, members in sha_index.items():
        if len(members) < 2:
            continue
        keeper = next((m for m in members if m["action"] != "duplicate"), members[0])
        for member in members:
            if member is not keeper:
                member["duplicate_of"] = member.get("duplicate_of") or keeper["original_path"]
                member["action"] = "duplicate"
    targets = {}
    for record in records:
        if record["action"] == "exclude":
            record["final_path"] = None
            continue
        if record["action"] == "duplicate":
            folder = "_duplicates/%s" % (record["sha256"] or "0")[:12]
            record["final_path"] = "%s/%s" % (folder, safe_filename(Path(record["original_path"]).name))
        elif record["action"] == "archive" and not record.get("target"):
            record["final_path"] = "_archive/" + record["original_path"]
        elif record["action"] == "keep" and not record.get("target"):
            record["final_path"] = record["original_path"]
        elif record.get("target"):
            try:
                record["final_path"] = safe_rel("", record["target"]).as_posix()
            except ValueError as exc:
                errors.append(str(exc))
        else:
            versioned = bool(record.get("version") or record.get("work_group"))
            name = build_name(record, versioned)
            ext = Path(record["original_path"]).suffix
            group_dir = ""
            primary = next((r for r in records if r["id"] == record.get("work_group")), None)
            folder_type = primary["type"] if primary else record["type"]
            year = (primary or record)["fields"]["year"]["value"] or "undated"
            top = args.layout or "type"
            if top == "topic":
                group_dir = "%s/%s" % (safe_filename(record.get("topic") or "unassigned"), safe_filename(record.get("project") or "general"))
            elif top == "type":
                group_dir = TYPE_DIRS.get(folder_type, "other")
            record["final_path"] = ("%s/%s/%s%s" % (group_dir, year, name, ext)) if group_dir else ("%s/%s%s" % (year, name, ext))
        if record.get("final_path"):
            if record["final_path"].lower() in targets:
                other = targets[record["final_path"].lower()]
                for rec in (record, other):
                    rec["final_path"] = re.sub(r"(\.[^./]+)$", r"~%s\1" % ((rec["sha256"] or "0")[:8]), rec["final_path"])
                warnings.append("target collision resolved with a hash suffix: %s" % record["final_path"])
            targets[record["final_path"].lower()] = record
    ops = []
    for record in records:
        if record["action"] == "exclude" or not record.get("final_path"):
            continue
        ops.append({"op": "place", "src": record["original_path"], "dst": record["final_path"], "sha256": record["sha256"], "id": record["id"]})
    plan = {"created_at": now(), "libtool_version": VERSION, "root": root, "records": records, "unprocessed": unprocessed,
            "ops": ops, "warnings": sorted(set(warnings)), "errors": errors, "layout": args.layout or "type",
            "naming_rule": "<first-author-surname>[-et_al]_<year|undated>_<title-slug>[__<version>].<ext>", "hierarchy_rule": "<type-dir>/<year|undated>/ (layout=type) | <topic>/<project>/ (layout=topic); duplicates -> _duplicates/<sha12>/; versions of one work stay in the primary version's folder"}
    out = Path(args.out) if args.out else Path(args.work, "plan.json")
    dump_json(plan, out)
    info("plan written to %s: %d records, %d operations, %d unprocessed, %d warnings" % (out, len(records), len(ops), len(unprocessed), len(warnings)))
    for record in records:
        f = record["fields"]
        info("%s | %s | %s | %s | title:%s doi:%s year:%s | %s | %s" % (
            record["id"], record["action"], record["type"], record["original_path"], f["title"]["status"], f["doi"]["status"],
            f["year"]["status"], ",".join(t["value"] for t in record["tags"]) or "-", record.get("final_path") or "(not placed)"))
    for warning in sorted(set(warnings))[:60]:
        info("WARN  " + warning)
    return 0


def autofile_record(entry, index, work):
    """Conservative default for files the decisions did not mention: nothing is invented."""
    name = Path(entry["path"]).stem
    ids = entry.get("identifiers") or {}
    doi = (ids.get("doi") or [None])[0]
    record = {"id": "R%03d" % index, "original_path": entry["path"], "sha256": entry.get("sha256"), "size": entry.get("size"),
              "mtime": entry.get("mtime"), "text_status": entry.get("text", {}).get("status"), "extractor": entry.get("text", {}).get("extractor"),
              "text_ref": entry.get("text_ref"), "fields": {}, "tags": [], "action": "move"}
    for field in FIELDS:
        if field == "type":
            continue
        value = {"title": None, "authors": [], "year": None, "venue": None, "doi": doi}[field]
        status = "verified" if value else "missing"
        record["fields"][field] = {"value": value, "status": status, "evidence": "DOI found by regex in the file text" if doi else "left empty; not extracted"}
    media = entry.get("media")
    ext = entry["ext"]
    if entry["path"].lower().endswith((".py", ".r", ".sh", ".ipynb")):
        record["type"] = "code"
    elif "supplement" in name.lower() or "supporting" in name.lower() or "si" == name.lower():
        record["type"] = "supplement"
    elif media == "pdf" or ext == ".pdf":
        record["type"] = "other"
    elif ext in (".csv", ".tsv", ".xlsx", ".xls") or media in ("zip", "gzip"):
        record["type"] = "dataset"
    else:
        record["type"] = "note"
    record["notes"] = "auto-filed by type only; bibliographic fields were not established"
    return record


# ---------------------------------------------------------------- apply / rollback

def journal_append(journal, event):
    journal["seq"] += 1
    event = dict(event, seq=journal["seq"], time=now())
    with open(journal["path"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    journal["events"].append(event)


def journal_load(path):
    events = []
    if Path(path).exists():
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        continue
    return {"path": str(path), "events": events, "seq": events[-1]["seq"] if events else 0}


def place(src_root, dst_root, op, journal, execute):
    src = Path(src_root, op["src"])
    dst = Path(dst_root, op["dst"])
    done = {(e.get("src"), e.get("dst")): e for e in journal["events"] if e.get("event") == "done" and e.get("op") == "place"}
    undone = {e.get("rollback_of") for e in journal["events"] if e.get("event") == "rolled_back"}
    prior = done.get((op["src"], op["dst"]))
    same_tree = Path(src_root).resolve() == Path(dst_root).resolve()
    opname = "move" if same_tree else "copy"
    base = {"op": "place", "kind": opname, "src": op["src"], "dst": op["dst"], "id": op.get("id")}
    if same_tree and src == dst:
        return "kept_in_place", "source and target are the same path; nothing to do"
    if not src.exists() or not src.is_file():
        if prior and prior["seq"] not in undone and dst.is_file():
            return "skipped", "already applied (journal seq %d)" % prior["seq"]
        return "missing_source", "source file is absent"
    digest = sha256_file(str(src))
    if dst.exists():
        if dst.is_file() and sha256_file(str(dst)) == digest:
            if prior and prior["seq"] not in undone:
                return "skipped", "already applied (journal seq %d)" % prior["seq"]
            return "conflict", "an unjournaled file with the same content already exists at the target; left untouched"
        return "conflict", "a different file already exists at the target; nothing was overwritten"
    if not execute:
        return "planned", "%s -> %s" % (opname, op["dst"])
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        journal_append(journal, dict(base, event="started", sha256=digest))
        tmp = dst.with_name(dst.name + ".part")
        if opname == "copy":
            shutil.copy2(str(src), str(tmp))
            shutil.copystat(str(src), str(tmp), follow_symlinks=True)
            os.replace(str(tmp), str(dst))
        else:
            os.replace(str(src), str(tmp))
            os.replace(str(tmp), str(dst))
        journal_append(journal, dict(base, event="done", sha256=digest, dst_sha256=sha256_file(str(dst))))
        return "done", opname
    except OSError as exc:
        journal_append(journal, dict(base, event="failed", error=str(exc)))
        return "failed", str(exc)


def cmd_apply(args):
    plan = load_json(args.plan)
    if not plan:
        die("plan file missing: %s" % args.plan)
    src_root, dst_root = Path(args.src).resolve(), Path(args.dst).resolve()
    if not src_root.is_dir():
        die("source root is not a directory: %s" % args.src)
    journal = journal_load(args.journal)
    tally = {}
    lines = []
    for op in plan["ops"]:
        status, note = place(src_root, dst_root, op, journal, args.execute)
        tally[status] = tally.get(status, 0) + 1
        lines.append((op["src"], op["dst"], status, note))
    for record in plan.get("records", []):
        for src, dst, status, note in lines:
            if dst == record.get("final_path"):
                record["status"], record["status_note"] = status, note
    plan["apply"] = {"time": now(), "mode": "execute" if args.execute else "dry-run", "src_root": str(src_root),
                     "dst_root": str(dst_root), "tally": tally, "journal": str(args.journal)}
    dump_json(plan, args.plan)
    info("%s: %s" % ("EXECUTED" if args.execute else "DRY-RUN", json.dumps(tally)))
    for src, dst, status, note in lines:
        if status not in ("planned", "done", "skipped", "kept_in_place"):
            info("%-15s %s -> %s | %s" % (status, src, dst, note))
    return 0 if not (tally.get("failed") or tally.get("missing_source") or tally.get("conflict")) else 1


def cmd_rollback(args):
    journal = journal_load(args.journal)
    root = Path(args.dst).resolve()
    undone = {e.get("rollback_of") for e in journal["events"] if e.get("event") == "rolled_back"}
    done = [e for e in journal["events"] if e.get("event") == "done" and e.get("seq") not in undone]
    tally = {}
    for event in reversed(done):
        if event.get("op") != "place":
            continue
        dst, src = Path(root, event["dst"]), Path(args.src, event["src"])
        if event["kind"] == "move":
            if src.exists():
                status, note = "skipped", "original location is occupied; nothing moved"
            elif not dst.exists():
                status, note = "missing", "target file no longer exists"
            else:
                try:
                    src.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(str(dst), str(src))
                    status, note = "restored", "moved back to the original location"
                except OSError as exc:
                    status, note = "failed", str(exc)
        else:
            if dst.exists() and sha256_file(str(dst)) == event.get("dst_sha256"):
                try:
                    os.remove(str(dst))
                    status, note = "removed", "tool-created copy deleted (hash verified first)"
                except OSError as exc:
                    status, note = "failed", str(exc)
            elif dst.exists():
                status, note = "kept", "target changed after the copy; left in place"
            else:
                status, note = "missing", "copy already absent"
        if status in ("restored", "removed"):
            parent = dst.parent
            while parent != root and parent.exists() and parent != Path(args.dst).resolve() and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
        journal_append(journal, {"event": "rolled_back" if status in ("restored", "removed") else "rollback_" + status,
                                 "rollback_of": event["seq"], "src": event["src"], "dst": event["dst"], "note": note})
        tally[status] = tally.get(status, 0) + 1
    info("rollback: %s" % json.dumps(tally))
    return 0 if not tally.get("failed") else 1


# ---------------------------------------------------------------- verify / catalog

def write_catalog(plan, out_dir, journal_events, scan=None):
    scan = scan or {"entries": []}
    records = plan["records"]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cat = {"generated_at": now(), "libtool_version": VERSION, "naming_rule": plan.get("naming_rule"), "hierarchy_rule": plan.get("hierarchy_rule"),
           "layout": plan.get("layout"), "records": records, "unprocessed": plan.get("unprocessed", []),
           "aliases": [], "directory_rules": plan.get("directory_rules")}
    cat["aliases"] = [{"alias": e["path"], "target": e.get("symlink_target"), "resolves_to": e.get("resolves_to"), "broken": e.get("broken"),
                       "sha256": e.get("sha256")} for e in scan["entries"] if e["kind"] == "symlink"]
    cat["hardlink_groups"] = [g for g in (scan.get("summary") or {}).get("hardlink_groups", []) if len(g) > 1]
    cat["input_counts"] = (scan.get("summary") or {}).get("counts")
    dump_json(cat, out_dir / "catalog.json")
    index = [{"id": r["id"], "path": r.get("final_path"), "original_path": r["original_path"], "type": r["type"],
              "title": r["fields"]["title"]["value"], "year": r["fields"]["year"]["value"], "doi": r["fields"]["doi"]["value"],
              "tags": [t["value"] for t in r["tags"]], "version": r.get("version"), "version_of": r.get("version_of"),
              "duplicate_of": r.get("duplicate_of"), "topic": r.get("topic")} for r in records]
    dump_json({"generated_at": now(), "note": "one entry per original file; search with: libtool.py search --index index.json --query '...'", "records": index}, out_dir / "index.json")
    with open(out_dir / "catalog.csv", "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["id", "original_path", "final_path", "status", "action", "type", "title", "title_status", "authors", "author_status",
                         "year", "year_status", "venue", "venue_status", "doi", "doi_status", "version", "version_of", "duplicate_of",
                         "tags", "topic", "project", "text_status", "sha256", "notes"])
        for r in records:
            f = r["fields"]
            writer.writerow([r["id"], r["original_path"], r.get("final_path"), r.get("status"), r["action"], r["type"],
                             f["title"]["value"], f["title"]["status"], "; ".join(f["authors"]["value"] or []), f["authors"]["status"],
                             f["year"]["value"], f["year"]["status"], f["venue"]["value"], f["venue"]["status"],
                             f["doi"]["value"], f["doi"]["status"], r.get("version"), r.get("version_of"), r.get("duplicate_of"),
                             "; ".join(t["value"] for t in r["tags"]), r.get("topic"), r.get("project"), r.get("text_status"), r.get("sha256"), r.get("notes")])
    lines = ["# 资料清单 / Catalog", "", "生成时间：%s；规则：`%s`；层级：`%s`" % (cat["generated_at"], cat["naming_rule"], cat["hierarchy_rule"]), "",
             "| ID | 原路径 | 现路径 | 状态 | 类型 | 标题（字段状态） | 年份 | DOI | 版本 | 标签 |", "|---|---|---|---|---|---|---|---|---|---|"]
    for r in records:
        f = r["fields"]
        title = (f["title"]["value"] or "（缺失）") + "（%s）" % f["title"]["status"]
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["id"], r["original_path"], r.get("final_path") or "—", r.get("status"), r["type"], title.replace("|", "/"),
            f["year"]["value"] or "（缺失）", f["doi"]["value"] or "—", r.get("version") or "—", ", ".join(t["value"] for t in r["tags"]) or "—"))
    if plan.get("unprocessed"):
        lines += ["", "## 未处理项", "", "| 原路径 | 原因 | 文本状态 |", "|---|---|---|"]
        lines += ["| %s | %s | %s |" % (u["path"], u["reason"], u.get("text_status")) for u in plan["unprocessed"]]
    lines += ["", "## 操作记录（journal）", "", "| seq | 事件 | 动作 | 源 | 目标 | 哈希前 12 位 | 时间 |", "|---|---|---|---|---|---|---|"]
    lines += ["| %s | %s | %s | %s | %s | %s | %s |" % (e.get("seq"), e.get("event"), e.get("kind", ""), e.get("src"), e.get("dst"), (e.get("sha256") or "")[:12], e.get("time"))
              for e in journal_events]
    (out_dir / "catalog.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cat


def cmd_verify(args):
    plan = load_json(args.plan)
    if not plan:
        die("plan file missing: %s" % args.plan)
    scan = load_json(args.scan) or {"entries": []}
    journal = journal_load(args.journal)
    scan_files = {e["path"]: e for e in scan["entries"] if e["kind"] == "file"}
    root = plan.get("root", "")
    if root:
        scan_files = {p: e for p, e in scan_files.items() if p.startswith(root + "/")}
    records = plan["records"]
    covered = {r["original_path"] for r in records} | {u["path"] for u in plan.get("unprocessed", [])}
    problems = []
    for path in scan_files:
        if path not in covered:
            problems.append("input file absent from the catalog: %s" % path)
    dst_root = Path(args.dst).resolve() if args.dst else None
    placed = 0
    for r in records:
        if r.get("final_path") and dst_root:
            target = dst_root / r["final_path"]
            if not target.is_file():
                if r.get("status") in ("done", "skipped"):
                    problems.append("%s: recorded as %s but the target is missing" % (r["id"], r["status"]))
            elif r.get("sha256") and sha256_file(str(target)) != r["sha256"]:
                problems.append("%s: target hash differs from the input hash" % r["id"])
            else:
                placed += 1
        for name in ("title", "authors", "year", "venue", "doi"):
            field = r["fields"][name]
            if field["status"] == "missing" and field["value"] not in (None, "", []):
                problems.append("%s: %s has a value but is marked missing" % (r["id"], name))
    dsts = [e["dst"] for e in journal["events"] if e.get("event") == "done" and e.get("op") == "place"]
    if len(dsts) != len(set(dsts)):
        problems.append("journal contains repeated target paths")
    conflicts = [e for e in journal["events"] if e.get("event") == "failed"]
    cat = write_catalog(plan, args.out, journal["events"], scan)
    tag_count = {}
    for r in records:
        for t in r["tags"]:
            tag_count[t["value"]] = tag_count.get(t["value"], 0) + 1
    status_fields = {name: _count_by([r["fields"][name]["status"] for r in records]) for name in FIELDS if name != "type"}
    report = {"generated_at": now(), "input_files": len(scan_files), "catalog_records": len(records), "unprocessed": len(plan.get("unprocessed", [])),
              "placed_with_matching_hash": placed, "field_status": status_fields,
              "tag_stats": {"distinct": len(tag_count), "singletons": sorted(t for t, c in tag_count.items() if c == 1), "unverified": sorted({t["value"] for r in records for t in r["tags"] if t["status"] != "verified"})},
              "journal_events": len(journal["events"]), "journal_failed": len(conflicts), "problems": problems, "warnings": plan.get("warnings", []), "passed": not problems}
    dump_json(report, Path(args.out, "verify.json"))
    info(json.dumps({k: report[k] for k in ("input_files", "catalog_records", "unprocessed", "placed_with_matching_hash", "journal_events", "passed")}, ensure_ascii=False))
    info("field status: %s" % json.dumps(status_fields, ensure_ascii=False))
    info("tags: %d distinct, %d singletons, unverified=%s" % (len(tag_count), len(report["tag_stats"]["singletons"]), report["tag_stats"]["unverified"]))
    for problem in problems:
        info("FAIL  " + problem)
    return 0 if not problems else 1


# ---------------------------------------------------------------- search

def cmd_search(args):
    data = load_json(args.index)
    if not data:
        die("index file missing: %s" % args.index)
    records = data["records"] if isinstance(data, dict) else data
    terms = []
    for token in args.query.split():
        if ":" in token and token.split(":")[0] in ("id", "type", "year", "doi", "tag", "title", "path", "version", "topic"):
            key, value = token.split(":", 1)
            terms.append(({"tag": "tags", "path": "path"}.get(key, key), value))
        else:
            terms.append((None, token))
    hits = []
    for rec in records:
        score = 0
        matched = []
        for key, value in terms:
            if key:
                pool = rec.get(key) if rec.get(key) is not None else ""
                pool = pool if isinstance(pool, list) else [pool]
                ok = any(norm(value) in norm(p) or norm(value) == norm(p) for p in pool)
            else:
                ok = norm(value) in norm(json.dumps(rec, ensure_ascii=False))
            score += 1 if ok else 0
            if ok:
                matched.append(value)
        need = len(terms) if args.mode == "all" else 1
        if score >= need:
            hits.append((score, rec))
    hits.sort(key=lambda h: (-h[0], h[1].get("id", "")))
    for score, rec in hits[: args.limit]:
        info("%s | %s | %s | %s | %s | tags=%s | file=%s" % (rec.get("id"), rec.get("type"), rec.get("year"), (rec.get("title") or "")[:80], rec.get("doi") or "-", ",".join(rec.get("tags") or []), rec.get("path")))
    info("%d hit(s)" % len(hits))
    return 0


def cmd_audit(args):
    """Compare an existing catalog (CSV or JSON) with the actual files found by scan."""
    scan = load_json(args.scan)
    if not scan:
        die("scan file missing: %s" % args.scan)
    files = {e["path"]: e for e in scan["entries"] if e["kind"] == "file"}
    by_name = {}
    for path, entry in files.items():
        by_name.setdefault(Path(path).name, []).append(path)
    catalog_path = Path(args.catalog)
    rows = []
    if catalog_path.suffix.lower() == ".csv":
        with open(str(catalog_path), "r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
    else:
        data = load_json(str(catalog_path))
        if data is None:
            die("cannot read catalog: %s" % catalog_path)
        rows = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)), [])
    report = {"generated_at": now(), "catalog": str(catalog_path), "rows": len(rows), "row_status": [], "problems": [], "uncatalogued": []}
    if not rows:
        report["problems"].append("catalog has no rows")
    columns = list(rows[0].keys()) if rows else []
    path_col = next((c for c in columns if sum(1 for r in rows if str(r.get(c, "")).replace("\\", "/") in files) >= max(1, len(rows) // 2)), None)
    sha_col = next((c for c in columns if sum(1 for r in rows if re.fullmatch(r"[0-9a-f]{64}", str(r.get(c, "")).strip().lower())) >= max(1, len(rows) // 2)), None)
    report["path_column"], report["sha_column"] = path_col, sha_col
    seen = set()
    seen_paths = set()
    for index, row in enumerate(rows, 1):
        status, note = "ok", ""
        raw = str(row.get(path_col, "")).strip().replace("\\", "/") if path_col else ""
        path = raw[len(args.strip_prefix):] if args.strip_prefix and raw.startswith(args.strip_prefix) else raw
        if not path_col:
            status, note = "no_path_column", "could not identify a path column"
        elif path in seen_paths:
            status, note = "duplicate_row", "the same path is listed more than once"
        elif path in files:
            actual = files[path].get("sha256")
            if sha_col and str(row.get(sha_col, "")).strip().lower() not in ("", actual):
                status, note = "hash_mismatch", "catalog %s... but file is %s..." % (str(row[sha_col])[:12], (actual or "")[:12])
        elif Path(path).name in by_name:
            status, note = "missing_file", "path not found; same file name exists at %s" % by_name[Path(path).name]
        elif raw:
            status, note = "missing_file", "no file with this path or name"
        else:
            status, note = "empty_path", "row has an empty path"
        seen_paths.add(path)
        report["row_status"].append({"row": index, "path": path, "status": status, "note": note})
        if status != "ok":
            report["problems"].append("row %d (%s): %s - %s" % (index, path, status, note))
    if path_col:
        report["uncatalogued"] = sorted(p for p in files if p not in seen_paths)
    dump_json(report, args.out or Path(args.scan).with_name("catalog_audit.json"))
    tally = _count_by([r["status"] for r in report["row_status"]])
    info("catalog audit: %d rows, %s; uncatalogued files: %d" % (len(rows), json.dumps(tally), len(report["uncatalogued"])))
    for problem in report["problems"][: args.limit]:
        info("PROBLEM  " + problem)
    for path in report["uncatalogued"][: args.limit]:
        info("UNCATALOGUED  " + path)
    return 0 if not report["problems"] and not report["uncatalogued"] else 1


def cmd_show(args):
    """Print the compact evidence of one scanned file (identifiers, structured fields, text head)."""
    scan = load_json(args.scan)
    if not scan:
        die("scan file missing: %s" % args.scan)
    matches = [e for e in scan["entries"] if e["kind"] == "file" and (e["path"] == args.path or e["path"].endswith(args.path))]
    if not matches:
        die("no scanned file matches %s" % args.path)
    for entry in matches[: args.limit]:
        text = ""
        if entry.get("text_ref") and Path(args.work, entry["text_ref"]).exists():
            text = Path(args.work, entry["text_ref"]).read_text(encoding="utf-8", errors="replace")
        if args.grep:
            pattern = re.compile(args.grep, re.I)
            lines = [m.group(0) for m in pattern.finditer(text)][: args.chars]
            body = "\n".join(lines)
        else:
            body = re.sub(r"[ \t]+", " ", text[: args.chars])
        info("== %s | sha256=%s | %s | %s | %s" % (entry["path"], (entry.get("sha256") or "")[:16], entry.get("text", {}).get("status"),
                                                  entry.get("text", {}).get("extractor"), entry.get("text", {}).get("problem") or "no problem"))
        info("identifiers: %s" % json.dumps(entry.get("identifiers", {}), ensure_ascii=False))
        if entry.get("structured"):
            info("structured: %s" % json.dumps(entry["structured"], ensure_ascii=False)[: args.chars])
        info("text: %s" % body)
    return 0


# ---------------------------------------------------------------- result contract

def find_contract(obj, depth=0):
    if depth > 5:
        return None
    if isinstance(obj, dict):
        for key in ("output_contract", "outputContract", "contract"):
            if key in obj and isinstance(obj[key], (list, dict)) and obj[key]:
                return obj[key]
        for value in obj.values():
            found = find_contract(value, depth + 1)
            if found is not None:
                return found
    return None


def contract_fields(contract):
    fields = []
    if isinstance(contract, dict):
        if "properties" in contract and isinstance(contract["properties"], dict):
            required = set(contract.get("required") or [])
            for name, spec in contract["properties"].items():
                fields.append({"name": name, "description": spec.get("description") if isinstance(spec, dict) else None, "required": name in required})
            return fields
        for name, spec in contract.items():
            fields.append({"name": name, "description": spec if isinstance(spec, str) else (spec.get("description") if isinstance(spec, dict) else None),
                           "required": bool(spec.get("required")) if isinstance(spec, dict) else True})
    elif isinstance(contract, list):
        for spec in contract:
            if isinstance(spec, str):
                fields.append({"name": spec, "description": None, "required": True})
            elif isinstance(spec, dict):
                name = spec.get("name") or spec.get("key") or spec.get("field") or spec.get("id")
                if name:
                    fields.append({"name": name, "description": spec.get("description"), "required": bool(spec.get("required", True))})
    return fields


def cmd_result(args):
    case = load_json(args.case)
    if case is None:
        die("case file missing or invalid: %s" % args.case)
    contract = find_contract(case)
    fields = contract_fields(contract) if contract else []
    if not fields:
        info("WARN  no output contract found in %s; every key of the supplied values file is written verbatim" % args.case)
    values = load_json(args.fields, {}) or {}
    case_id = case.get("case_id") or case.get("id") or case.get("caseId") or args.case_id or Path(args.case).parent.name
    result = {"case_id": case_id}
    missing = []
    for field in fields:
        name = field["name"]
        if name in values:
            result[name] = values[name]
        else:
            result[name] = None
            missing.append(name)
    for name, value in values.items():
        if name not in result:
            result[name] = value
    run = values.get("run_status") if isinstance(values.get("run_status"), dict) else {}
    extra = load_json(args.run, {}) or {}
    events = journal_load(args.journal)["events"] if args.journal else []
    block = {
        "status": run.get("status") or extra.get("status") or ("complete" if not missing else "partial"),
        "summary": run.get("summary") or extra.get("summary"),
        "incomplete_fields": missing,
        "uncertainty": run.get("uncertainty") or extra.get("uncertainty"),
        "failures": run.get("failures") or extra.get("failures") or [],
        "skipped": run.get("skipped") or extra.get("skipped") or plan_unprocessed(args.plan),
        "recovery": run.get("recovery") or extra.get("recovery") or "every placement is recorded in the journal; reverse it with: python3 libtool.py rollback --journal <journal> --src <src> --dst <dst>",
        "change_records": "journal: %s (%d events)" % (args.journal, len(events)) if args.journal else None,
        "generated_at": now(),
    }
    names = {f["name"] for f in fields}
    for key in ("status", "sources", "uncertainty", "changes", "change_records", "failures", "recovery"):
        if key in names and key not in values:
            src_key = {"status": "status", "sources": None, "uncertainty": "uncertainty", "changes": "change_records", "change_records": "change_records", "failures": "failures", "recovery": "recovery"}[key]
            if src_key and block.get(src_key) is not None:
                result[key] = block[src_key]
                if key in missing:
                    missing.remove(key)
    block["incomplete_fields"] = [m for m in missing if m in result and result[m] in (None, "", [], {})]
    if "run_status" not in names:
        result["run_status"] = block
    out = Path(args.out)
    dump_json(result, out)
    info("result written to %s (case_id=%s, %d contract fields, status=%s)" % (out, case_id, len(fields), block["status"]))
    for name in block["incomplete_fields"]:
        info("EMPTY  %s" % name)
    return 0 if not block["incomplete_fields"] or args.allow_partial else 1


def plan_unprocessed(path):
    plan = load_json(path) if path else None
    if not plan:
        return []
    return [{"path": u["path"], "reason": u["reason"]} for u in plan.get("unprocessed", [])]


# ---------------------------------------------------------------- main

def main(argv=None):
    parser = argparse.ArgumentParser(prog="libtool.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version="libtool " + VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("scan", help="inventory + evidence (read-only)")
    p.add_argument("--input", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--out")
    p.add_argument("--sample", type=int, default=800)
    p.add_argument("--brief", type=int, default=120)
    p.add_argument("--max-lines", type=int, default=60, help="maximum per-file lines printed")
    p.add_argument("--only", help="print only files whose text status, media or extension equals this value")
    p.set_defaults(func=cmd_scan)
    p = sub.add_parser("plan", help="validate decisions and build a plan")
    p.add_argument("--scan", required=True)
    p.add_argument("--decisions", action="append", required=True, help="decisions JSON; repeat to load several parts")
    p.add_argument("--work", required=True)
    p.add_argument("--out")
    p.add_argument("--layout", choices=["type", "topic"], help="default directory dimension when the task gives no rule")
    p.add_argument("--autofile", action="store_true", help="file uncovered inputs by type instead of failing")
    p.set_defaults(func=cmd_plan)
    p = sub.add_parser("apply", help="execute a plan (dry-run unless --execute)")
    p.add_argument("--plan", required=True)
    p.add_argument("--src", required=True, help="root that original paths are relative to")
    p.add_argument("--dst", required=True, help="root that final paths are relative to")
    p.add_argument("--journal", required=True)
    p.add_argument("--execute", action="store_true")
    p.set_defaults(func=cmd_apply)
    p = sub.add_parser("rollback", help="undo journaled placements")
    p.add_argument("--journal", required=True)
    p.add_argument("--src", required=True)
    p.add_argument("--dst", required=True)
    p.set_defaults(func=cmd_rollback)
    p = sub.add_parser("verify", help="audit and write catalog / index / report")
    p.add_argument("--plan", required=True)
    p.add_argument("--scan", required=True)
    p.add_argument("--journal", required=True)
    p.add_argument("--dst", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_verify)
    p = sub.add_parser("search", help="query the catalog index")
    p.add_argument("--index", required=True)
    p.add_argument("--query", required=True)
    p.add_argument("--mode", choices=["all", "any"], default="all")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_search)
    p = sub.add_parser("audit", help="compare an existing catalog with the scanned files")
    p.add_argument("--scan", required=True)
    p.add_argument("--catalog", required=True, help="existing catalog (.csv or .json)")
    p.add_argument("--strip-prefix", help="remove this leading path from catalog paths before matching")
    p.add_argument("--out")
    p.add_argument("--limit", type=int, default=60)
    p.set_defaults(func=cmd_audit)
    p = sub.add_parser("show", help="print compact evidence for one file")
    p.add_argument("--scan", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--path", required=True)
    p.add_argument("--chars", type=int, default=900)
    p.add_argument("--grep", help="regular expression; print matching lines of the extracted text instead of its head")
    p.add_argument("--limit", type=int, default=3)
    p.set_defaults(func=cmd_show)
    p = sub.add_parser("result", help="assemble result.json from the output contract")
    p.add_argument("--case", required=True)
    p.add_argument("--fields", required=True, help="JSON object: contract field name -> value")
    p.add_argument("--out", required=True)
    p.add_argument("--case-id")
    p.add_argument("--journal")
    p.add_argument("--plan")
    p.add_argument("--run", help="JSON with status / uncertainty / failures / recovery")
    p.add_argument("--allow-partial", action="store_true")
    p.set_defaults(func=cmd_result)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
