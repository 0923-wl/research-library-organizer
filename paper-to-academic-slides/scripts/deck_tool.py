#!/usr/bin/env python3
"""Assemble and validate editable PPTX decks without python-pptx.

Only the Python standard library is required.  The build command operates on a
real template package: masters, layouts, themes, and unrelated package parts
are retained, while slide-level shapes are created from layout placeholders.
"""

import argparse
import copy
import hashlib
import json
import math
import os
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from datetime import datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
NS = {"p": P_NS, "a": A_NS, "r": R_NS, "rel": REL_NS, "ct": CT_NS}
REL_SLIDE = R_NS + "/slide"
REL_LAYOUT = R_NS + "/slideLayout"
REL_MASTER = R_NS + "/slideMaster"
REL_NOTES = R_NS + "/notesSlide"
REL_NOTES_MASTER = R_NS + "/notesMaster"
REL_IMAGE = R_NS + "/image"
REL_THEME = R_NS + "/theme"
SLIDE_CT = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
NOTES_CT = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"
NOTES_MASTER_CT = "application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"
EMU_PER_PT = 12700
SKIP_CONTENT_TYPES = {"dt", "ftr", "sldNum", "hdr"}

ET.register_namespace("a", A_NS)
ET.register_namespace("r", R_NS)
ET.register_namespace("p", P_NS)


def qn(prefix, name):
    return "{%s}%s" % (NS[prefix], name)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path, value):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def xml_bytes(root):
    body = ET.tostring(root, encoding="utf-8", xml_declaration=False)
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + body


def parse_xml(data):
    return ET.fromstring(data)


def rels_part(part):
    directory, name = posixpath.split(part)
    return posixpath.join(directory, "_rels", name + ".rels")


def resolve_target(source_part, target):
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(posixpath.dirname(source_part), target))


def relative_target(source_part, target_part):
    return posixpath.relpath(target_part, posixpath.dirname(source_part))


def natural_key(value):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", value)]


class Package(object):
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.entries = {}
        self.duplicates = []
        with zipfile.ZipFile(self.path, "r") as zf:
            for info in zf.infolist():
                if info.filename in self.entries:
                    self.duplicates.append(info.filename)
                self.entries[info.filename] = zf.read(info.filename)
        if "ppt/presentation.xml" not in self.entries:
            raise ValueError("Not a presentation package: ppt/presentation.xml is missing")

    def xml(self, part):
        return parse_xml(self.entries[part])

    def set_xml(self, part, root):
        self.entries[part] = xml_bytes(root)

    def remove(self, part):
        self.entries.pop(part, None)
        self.entries.pop(rels_part(part), None)

    def rels(self, part):
        rp = rels_part(part)
        if rp in self.entries:
            return self.xml(rp)
        return ET.Element("{%s}Relationships" % REL_NS)

    def set_rels(self, part, root):
        self.entries[rels_part(part)] = xml_bytes(root)

    def save(self, output):
        output = os.path.abspath(output)
        parent = os.path.dirname(output)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for name in sorted(self.entries, key=natural_key):
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                info.create_system = 3
                zf.writestr(info, self.entries[name])
        return output


def rel_list(root):
    return list(root.findall("rel:Relationship", NS))


def rel_by_id(root, rid):
    for rel in rel_list(root):
        if rel.get("Id") == rid:
            return rel
    return None


def next_rid(root):
    used = {r.get("Id") for r in rel_list(root)}
    number = 1
    while "rId%d" % number in used:
        number += 1
    return "rId%d" % number


def add_rel(root, rel_type, target, external=False):
    rid = next_rid(root)
    rel = ET.SubElement(root, "{%s}Relationship" % REL_NS)
    rel.set("Id", rid)
    rel.set("Type", rel_type)
    rel.set("Target", target)
    if external:
        rel.set("TargetMode", "External")
    return rid


def remove_rel(root, rid):
    for rel in list(rel_list(root)):
        if rel.get("Id") == rid:
            root.remove(rel)


def relationship_map(pkg, source_part):
    result = {}
    for rel in rel_list(pkg.rels(source_part)):
        target = rel.get("Target", "")
        result[rel.get("Id")] = {
            "type": rel.get("Type"),
            "target": target if rel.get("TargetMode") == "External" else resolve_target(source_part, target),
            "external": rel.get("TargetMode") == "External",
        }
    return result


def slide_paths(pkg):
    pres = pkg.xml("ppt/presentation.xml")
    rels = relationship_map(pkg, "ppt/presentation.xml")
    paths = []
    for node in pres.findall("p:sldIdLst/p:sldId", NS):
        rid = node.get(qn("r", "id"))
        rel = rels.get(rid)
        if rel and rel["type"] == REL_SLIDE and not rel["external"]:
            paths.append(rel["target"])
    return paths


def shape_name(shape):
    node = shape.find("./p:nvSpPr/p:cNvPr", NS)
    if node is None:
        node = shape.find("./p:nvPicPr/p:cNvPr", NS)
    return node.get("name", "") if node is not None else ""


def shape_id(shape):
    node = shape.find("./p:nvSpPr/p:cNvPr", NS)
    if node is None:
        node = shape.find("./p:nvPicPr/p:cNvPr", NS)
    try:
        return int(node.get("id")) if node is not None else None
    except (TypeError, ValueError):
        return None


def placeholder(shape):
    node = shape.find("./p:nvSpPr/p:nvPr/p:ph", NS)
    if node is None:
        node = shape.find("./p:nvPicPr/p:nvPr/p:ph", NS)
    if node is None:
        return None
    try:
        idx = int(node.get("idx", "0"))
    except ValueError:
        idx = 0
    return {"idx": idx, "type": node.get("type", "body"), "name": shape_name(shape)}


def direct_xfrm(shape):
    node = shape.find("p:spPr/a:xfrm", NS)
    if node is None:
        node = shape.find("p:spPr/a:xfrm", NS)
    if node is None:
        return None
    off = node.find("a:off", NS)
    ext = node.find("a:ext", NS)
    if off is None or ext is None:
        return None
    try:
        return {"x": int(off.get("x")), "y": int(off.get("y")),
                "cx": int(ext.get("cx")), "cy": int(ext.get("cy"))}
    except (TypeError, ValueError):
        return None


def set_xfrm(shape, box):
    sppr = shape.find("p:spPr", NS)
    if sppr is None:
        sppr = ET.SubElement(shape, qn("p", "spPr"))
    xfrm = sppr.find("a:xfrm", NS)
    if xfrm is None:
        xfrm = ET.Element(qn("a", "xfrm"))
        sppr.insert(0, xfrm)
    off = xfrm.find("a:off", NS)
    if off is None:
        off = ET.SubElement(xfrm, qn("a", "off"))
    ext = xfrm.find("a:ext", NS)
    if ext is None:
        ext = ET.SubElement(xfrm, qn("a", "ext"))
    off.set("x", str(int(round(box["x"]))))
    off.set("y", str(int(round(box["y"]))))
    ext.set("cx", str(int(round(box["cx"]))))
    ext.set("cy", str(int(round(box["cy"]))))


def all_shapes(root):
    tree = root.find("p:cSld/p:spTree", NS)
    if tree is None:
        return []
    return [x for x in list(tree) if x.tag in (qn("p", "sp"), qn("p", "pic"), qn("p", "graphicFrame"), qn("p", "grpSp"))]


def placeholder_shapes(root):
    return [s for s in all_shapes(root) if placeholder(s) is not None]


def same_placeholder(a, b):
    if a is None or b is None:
        return False
    if a["idx"] and b["idx"] and a["idx"] == b["idx"] and a["type"] == b["type"]:
        return True
    return not a["idx"] and not b["idx"] and a["type"] == b["type"]


def effective_xfrm(shape, layout_root=None, master_root=None):
    box = direct_xfrm(shape)
    if box:
        return box
    ph = placeholder(shape)
    for root in (layout_root, master_root):
        if root is None:
            continue
        for candidate in placeholder_shapes(root):
            if same_placeholder(ph, placeholder(candidate)):
                box = direct_xfrm(candidate)
                if box:
                    return box
    return None


def shape_text(shape):
    return "\n".join(t.text or "" for t in shape.findall(".//a:t", NS))


def root_text(root):
    return "\n".join(t.text or "" for t in root.findall(".//a:t", NS))


def default_box(ph, slide_size):
    width, height = slide_size
    kind = (ph or {}).get("type", "body")
    if kind in ("title", "ctrTitle"):
        return {"x": width * .06, "y": height * .05, "cx": width * .88, "cy": height * .14}
    if kind == "subTitle":
        return {"x": width * .10, "y": height * .40, "cx": width * .80, "cy": height * .24}
    if kind == "pic":
        return {"x": width * .10, "y": height * .23, "cx": width * .80, "cy": height * .57}
    return {"x": width * .08, "y": height * .23, "cx": width * .84, "cy": height * .65}


def geometry(shape, layout_root, master_root, slide_size):
    return effective_xfrm(shape, layout_root, master_root) or default_box(placeholder(shape), slide_size)


def inspect_placeholder(shape, layout_root, master_root):
    ph = placeholder(shape)
    result = dict(ph)
    box = effective_xfrm(shape, layout_root, master_root)
    for key in ("x", "y", "cx", "cy"):
        result[key] = box[key] if box else None
    return result


def layout_path_for_slide(pkg, slide_path):
    for rel in relationship_map(pkg, slide_path).values():
        if rel["type"] == REL_LAYOUT and not rel["external"]:
            return rel["target"]
    return None


def notes_path_for_slide(pkg, slide_path):
    for rel in relationship_map(pkg, slide_path).values():
        if rel["type"] == REL_NOTES and not rel["external"]:
            return rel["target"]
    return None


def collect_fonts(pkg):
    fonts = set()
    for name, data in pkg.entries.items():
        if not name.endswith(".xml"):
            continue
        try:
            root = parse_xml(data)
        except ET.ParseError:
            continue
        for node in root.iter():
            if node.tag in (qn("a", "latin"), qn("a", "ea"), qn("a", "cs"), qn("a", "font")):
                face = node.get("typeface")
                if face:
                    fonts.add(face)
    return sorted(fonts)


def inspect_deck(path):
    pkg = Package(path)
    pres = pkg.xml("ppt/presentation.xml")
    size_node = pres.find("p:sldSz", NS)
    slide_size = None
    if size_node is not None:
        slide_size = {"cx": int(size_node.get("cx")), "cy": int(size_node.get("cy")),
                      "type": size_node.get("type")}
    masters = []
    master_paths = set()
    for name in pkg.entries:
        if re.match(r"ppt/slideMasters/slideMaster\d+\.xml$", name):
            master_paths.add(name)
    for master_path in sorted(master_paths, key=natural_key):
        root = pkg.xml(master_path)
        masters.append({"part": master_path, "name": (root.find("p:cSld", NS).get("name", "")
                        if root.find("p:cSld", NS) is not None else ""),
                        "placeholders": [inspect_placeholder(s, None, None) for s in placeholder_shapes(root)]})
    layouts = []
    layout_paths = [n for n in pkg.entries if re.match(r"ppt/slideLayouts/slideLayout\d+\.xml$", n)]
    for layout_path in sorted(layout_paths, key=natural_key):
        root = pkg.xml(layout_path)
        c_sld = root.find("p:cSld", NS)
        master_root = master_for_layout(pkg, layout_path)
        layouts.append({"part": layout_path, "name": c_sld.get("name", "") if c_sld is not None else "",
                        "type": root.get("type"), "matchingName": root.get("matchingName"),
                        "placeholders": [inspect_placeholder(s, root, master_root) for s in placeholder_shapes(root)]})
    slides = []
    for position, slide_path in enumerate(slide_paths(pkg), 1):
        root = pkg.xml(slide_path)
        layout_path = layout_path_for_slide(pkg, slide_path)
        layout_root = pkg.xml(layout_path) if layout_path in pkg.entries else None
        master_root = master_for_layout(pkg, layout_path) if layout_path else None
        notes_path = notes_path_for_slide(pkg, slide_path)
        notes_text = root_text(pkg.xml(notes_path)) if notes_path in pkg.entries else None
        slides.append({
            "index": position, "part": slide_path, "layout": layout_path,
            "text": root_text(root),
            "placeholders": [inspect_placeholder(s, layout_root, master_root) for s in placeholder_shapes(root)],
            "pictures": len(root.findall(".//p:pic", NS)),
            "notes_part": notes_path, "notes": notes_text,
        })
    notes_masters = sorted([n for n in pkg.entries if re.match(r"ppt/notesMasters/notesMaster\d+\.xml$", n)], key=natural_key)
    return {
        "pptx": os.path.abspath(path), "sha256": sha256_file(path),
        "slide_size": slide_size, "slide_count": len(slides), "slides": slides,
        "masters": masters, "layouts": layouts,
        "notesMaster": {"available": bool(notes_masters), "parts": notes_masters},
        "fonts": collect_fonts(pkg), "duplicate_zip_entries": pkg.duplicates,
    }


def presentation_context(pkg):
    pres = pkg.xml("ppt/presentation.xml")
    size = pres.find("p:sldSz", NS)
    if size is None:
        raise ValueError("Template has no slide size")
    return pres, (int(size.get("cx")), int(size.get("cy")))


def layout_records(pkg):
    records = []
    paths = sorted([n for n in pkg.entries if re.match(r"ppt/slideLayouts/slideLayout\d+\.xml$", n)], key=natural_key)
    for i, path in enumerate(paths, 1):
        root = pkg.xml(path)
        c_sld = root.find("p:cSld", NS)
        phs = [placeholder(s) for s in placeholder_shapes(root)]
        records.append({"index": i, "part": path, "root": root,
                        "name": c_sld.get("name", "") if c_sld is not None else "",
                        "type": root.get("type", ""), "placeholders": phs})
    return records


def master_for_layout(pkg, layout_path):
    for rel in relationship_map(pkg, layout_path).values():
        if rel["type"] == REL_MASTER and rel["target"] in pkg.entries:
            return pkg.xml(rel["target"])
    masters = sorted([n for n in pkg.entries if re.match(r"ppt/slideMasters/slideMaster\d+\.xml$", n)], key=natural_key)
    return pkg.xml(masters[0]) if masters else None


def usable_body(ph):
    return ph and ph["type"] in ("body", "obj") and ph["type"] not in SKIP_CONTENT_TYPES


def select_layout(records, role, override, warnings, slide_label):
    selected = None
    if override is not None:
        text = str(override)
        for rec in records:
            if text in (str(rec["index"]), rec["part"], rec["name"], posixpath.basename(rec["part"])):
                selected = rec
                break
        if selected is None:
            warnings.append("Slide %s: layout override %r not found; using role fallback" % (slide_label, override))
    if selected is not None:
        return selected
    def score(rec):
        types = [p["type"] for p in rec["placeholders"]]
        bodies = sum(t in ("body", "obj") for t in types)
        name = (rec["name"] + " " + rec["type"]).lower()
        value = 0
        if role == "title":
            value = (20 if "ctrTitle" in types else 0) + (20 if "subTitle" in types else 0) + (8 if "title" in name else 0)
        elif role == "figure":
            value = (30 if "pic" in types else 0) + (8 if "picture" in name else 0) + (4 if bodies else 0)
        elif role == "two_column":
            value = (30 if bodies >= 2 else 0) + (8 if "two" in name or "column" in name else 0)
        elif role == "section":
            value = (20 if "section" in name else 0) + (6 if any(t in ("title", "ctrTitle") for t in types) else 0)
        else:
            value = (20 if any(t in ("title", "ctrTitle") for t in types) else 0) + (20 if bodies else 0)
            value += 5 if "object" in name or "content" in name else 0
        return value
    if not records:
        raise ValueError("Template contains no slide layouts")
    ranked = sorted(records, key=lambda r: (-score(r), r["index"]))
    if score(ranked[0]) <= 0:
        warnings.append("Slide %s: no layout matched role %s; using %s" % (slide_label, role, ranked[0]["part"]))
    elif override is None:
        warnings.append("Slide %s: no explicit layout; selected %s for role %s" % (slide_label, ranked[0]["part"], role))
    return ranked[0]


def layout_supports_role(layout, role):
    types = [ph["type"] for ph in layout["placeholders"]]
    bodies = sum(t in ("body", "obj") for t in types)
    if role == "title":
        return "ctrTitle" in types and "subTitle" in types
    if role == "two_column":
        return bodies >= 2
    if role == "figure":
        return "pic" in types or (any(t in ("title", "ctrTitle") for t in types) and bodies >= 1)
    if role == "section":
        return any(t in ("title", "ctrTitle") for t in types)
    return any(t in ("title", "ctrTitle") for t in types) and bodies >= 1


def empty_group_tree():
    tree = ET.Element(qn("p", "spTree"))
    nv = ET.SubElement(tree, qn("p", "nvGrpSpPr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": "1", "name": ""})
    ET.SubElement(nv, qn("p", "cNvGrpSpPr"))
    ET.SubElement(nv, qn("p", "nvPr"))
    grp = ET.SubElement(tree, qn("p", "grpSpPr"))
    xfrm = ET.SubElement(grp, qn("a", "xfrm"))
    ET.SubElement(xfrm, qn("a", "off"), {"x": "0", "y": "0"})
    ET.SubElement(xfrm, qn("a", "ext"), {"cx": "0", "cy": "0"})
    ET.SubElement(xfrm, qn("a", "chOff"), {"x": "0", "y": "0"})
    ET.SubElement(xfrm, qn("a", "chExt"), {"cx": "0", "cy": "0"})
    return tree


def new_slide_root():
    root = ET.Element(qn("p", "sld"))
    c_sld = ET.SubElement(root, qn("p", "cSld"))
    c_sld.append(empty_group_tree())
    timing = ET.SubElement(root, qn("p", "clrMapOvr"))
    ET.SubElement(timing, qn("a", "masterClrMapping"))
    return root


def clear_shape_text(shape):
    tx = shape.find("p:txBody", NS)
    if tx is None:
        tx = ET.SubElement(shape, qn("p", "txBody"))
        ET.SubElement(tx, qn("a", "bodyPr"))
        ET.SubElement(tx, qn("a", "lstStyle"))
    for para in list(tx.findall("a:p", NS)):
        tx.remove(para)
    ET.SubElement(tx, qn("a", "p"))


def clone_layout_placeholders(slide_root, layout_root):
    tree = slide_root.find("p:cSld/p:spTree", NS)
    existing = [placeholder(s) for s in placeholder_shapes(slide_root)]
    next_id = max([shape_id(s) or 1 for s in all_shapes(slide_root)] + [1]) + 1
    for source in placeholder_shapes(layout_root):
        ph = placeholder(source)
        if ph["type"] in SKIP_CONTENT_TYPES or ph["type"] == "sldImg":
            continue
        if any(same_placeholder(ph, old) for old in existing):
            continue
        clone = copy.deepcopy(source)
        c_nv_pr = clone.find("p:nvSpPr/p:cNvPr", NS)
        if c_nv_pr is not None:
            c_nv_pr.set("id", str(next_id))
            next_id += 1
        clear_shape_text(clone)
        tree.append(clone)
        existing.append(ph)


def set_slide_layout(pkg, slide_path, layout_path):
    rels = pkg.rels(slide_path)
    found = False
    for rel in rel_list(rels):
        if rel.get("Type") == REL_LAYOUT:
            rel.set("Target", relative_target(slide_path, layout_path))
            rel.attrib.pop("TargetMode", None)
            found = True
    if not found:
        add_rel(rels, REL_LAYOUT, relative_target(slide_path, layout_path))
    pkg.set_rels(slide_path, rels)


def char_width(text):
    width = 0.0
    for char in text:
        if char == "\t":
            width += 2.0
        elif unicodedata.east_asian_width(char) in ("W", "F"):
            width += 1.0
        else:
            width += 0.53
    return width


def estimate_text_layout(paragraphs, box, font_size):
    width_pt = max(12.0, box["cx"] / EMU_PER_PT - 14.4)
    height_pt = max(1.0, box["cy"] / EMU_PER_PT - 10.8)
    lines = 0
    for item in paragraphs:
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        level = int(item.get("level", 0)) if isinstance(item, dict) else 0
        usable = max(8.0, width_pt - level * font_size * 1.2)
        capacity = max(1.0, usable / font_size)
        logical = text.split("\n")
        for piece in logical:
            lines += max(1, int(math.ceil(char_width(piece) / capacity)))
    required = lines * font_size * 1.22 + max(0, len(paragraphs) - 1) * font_size * .18
    return {"lines": lines, "required_height_pt": round(required, 2),
            "available_height_pt": round(height_pt, 2), "overflow": required > height_pt + .5}


def run_font_size(shape, default):
    explicit = []
    inherited = []
    for node in shape.findall(".//a:rPr", NS):
        try:
            explicit.append(int(node.get("sz")) / 100.0)
        except (TypeError, ValueError):
            pass
    for node in shape.findall(".//a:defRPr", NS):
        try:
            inherited.append(int(node.get("sz")) / 100.0)
        except (TypeError, ValueError):
            pass
    if explicit:
        return max(explicit)
    return max(inherited) if inherited else default


def write_paragraphs(shape, paragraphs, font_size):
    tx = shape.find("p:txBody", NS)
    if tx is None:
        raise ValueError("Placeholder has no text body")
    body_pr = tx.find("a:bodyPr", NS)
    if body_pr is None:
        body_pr = ET.Element(qn("a", "bodyPr"))
        tx.insert(0, body_pr)
    body_pr.set("wrap", "square")
    for para in list(tx.findall("a:p", NS)):
        tx.remove(para)
    if not paragraphs:
        ET.SubElement(tx, qn("a", "p"))
        return
    for item in paragraphs:
        para = ET.SubElement(tx, qn("a", "p"))
        level = max(0, min(8, int(item.get("level", 0))))
        ppr = ET.SubElement(para, qn("a", "pPr"), {"lvl": str(level)})
        if item.get("bullet"):
            ppr.set("marL", str(285750 + level * 285750))
            ppr.set("indent", "-171450")
            ET.SubElement(ppr, qn("a", "buChar"), {"char": "•"})
        else:
            ET.SubElement(ppr, qn("a", "buNone"))
        run = ET.SubElement(para, qn("a", "r"))
        ET.SubElement(run, qn("a", "rPr"), {"lang": "en-US", "sz": str(int(round(font_size * 100))), "dirty": "0"})
        text = ET.SubElement(run, qn("a", "t"))
        text.text = str(item.get("text", ""))
        ET.SubElement(para, qn("a", "endParaRPr"), {"lang": "en-US", "sz": str(int(round(font_size * 100)))})


def fit_and_write(shape, paragraphs, box, start_size, min_size, report, slide_label, shape_kind):
    size = int(start_size)
    minimum = int(min_size)
    while size > minimum and estimate_text_layout(paragraphs, box, size)["overflow"]:
        size -= 1
    estimate = estimate_text_layout(paragraphs, box, size)
    write_paragraphs(shape, paragraphs, size)
    entry = {"shape": shape_name(shape), "kind": shape_kind, "font_size_pt": size,
             "estimated": estimate}
    report.append(entry)
    if estimate["overflow"]:
        return "Slide %s: residual %s overflow in %s at %dpt (%.1fpt needed, %.1fpt available)" % (
            slide_label, shape_kind, shape_name(shape), size,
            estimate["required_height_pt"], estimate["available_height_pt"])
    return None


def split_bullets(bullets):
    result = []
    for bullet in bullets or []:
        if isinstance(bullet, dict):
            result.append({"text": str(bullet.get("text", "")), "level": int(bullet.get("level", 0)), "bullet": True,
                           "evidence": bullet.get("evidence")})
        else:
            result.append({"text": str(bullet), "level": 0, "bullet": True})
    return result


def add_textbox(slide_root, name, paragraphs, box, slide_size, font_report, slide_label):
    tree = slide_root.find("p:cSld/p:spTree", NS)
    next_id = max([shape_id(s) or 1 for s in all_shapes(slide_root)] + [1]) + 1
    sp = ET.SubElement(tree, qn("p", "sp"))
    nv = ET.SubElement(sp, qn("p", "nvSpPr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": str(next_id), "name": name})
    ET.SubElement(nv, qn("p", "cNvSpPr"), {"txBox": "1"})
    ET.SubElement(nv, qn("p", "nvPr"))
    ET.SubElement(sp, qn("p", "spPr"))
    set_xfrm(sp, box)
    tx = ET.SubElement(sp, qn("p", "txBody"))
    ET.SubElement(tx, qn("a", "bodyPr"), {"wrap": "square"})
    ET.SubElement(tx, qn("a", "lstStyle"))
    return fit_and_write(sp, paragraphs, box, 12, 10, font_report, slide_label, "caption")


def image_dimensions(data, extension):
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            return struct.unpack(">II", data[16:24])
        if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
            return struct.unpack("<HH", data[6:10])
        if data.startswith(b"BM") and len(data) >= 26:
            return struct.unpack("<ii", data[18:26])
        if data.startswith(b"\xff\xd8"):
            pos = 2
            while pos + 9 < len(data):
                if data[pos] != 0xFF:
                    pos += 1
                    continue
                marker = data[pos + 1]
                pos += 2
                if marker in (0xD8, 0xD9):
                    continue
                length = struct.unpack(">H", data[pos:pos + 2])[0]
                if marker in list(range(0xC0, 0xC4)) + list(range(0xC5, 0xC8)) + list(range(0xC9, 0xCC)) + list(range(0xCD, 0xD0)):
                    h, w = struct.unpack(">HH", data[pos + 3:pos + 7])
                    return w, h
                pos += length
        if extension == ".svg":
            root = ET.fromstring(data)
            width = root.get("width")
            height = root.get("height")
            if width and height:
                nums = [float(re.sub(r"[^0-9.+-]", "", x)) for x in (width, height)]
                return nums[0], nums[1]
            view_box = root.get("viewBox")
            if view_box:
                values = [float(x) for x in re.split(r"[ ,]+", view_box.strip())]
                return values[2], values[3]
    except (ValueError, TypeError, struct.error, ET.ParseError, IndexError):
        pass
    return None


def normalized_image_extension(name, data):
    ext = Path(name).suffix.lower()
    if ext == ".jpg":
        ext = ".jpeg"
    allowed = {".png", ".jpeg", ".gif", ".bmp", ".svg", ".tiff", ".tif", ".emf", ".wmf"}
    if ext not in allowed:
        if data.startswith(b"\x89PNG"):
            return ".png"
        if data.startswith(b"\xff\xd8"):
            return ".jpeg"
        raise ValueError("Unsupported or unknown image extension: %s" % name)
    return ext


def image_content_type(ext):
    return {".png": "image/png", ".jpeg": "image/jpeg", ".gif": "image/gif", ".bmp": "image/bmp",
            ".svg": "image/svg+xml", ".tiff": "image/tiff", ".tif": "image/tiff",
            ".emf": "image/x-emf", ".wmf": "image/x-wmf"}[ext]


def ensure_content_default(pkg, ext, content_type):
    ct_path = "[Content_Types].xml"
    root = pkg.xml(ct_path)
    extension = ext.lstrip(".").lower()
    for node in root.findall("ct:Default", NS):
        if node.get("Extension", "").lower() == extension:
            return
    ET.SubElement(root, "{%s}Default" % CT_NS, {"Extension": extension, "ContentType": content_type})
    pkg.set_xml(ct_path, root)


def ensure_content_override(pkg, part, content_type):
    root = pkg.xml("[Content_Types].xml")
    part_name = "/" + part
    for node in root.findall("ct:Override", NS):
        if node.get("PartName") == part_name:
            node.set("ContentType", content_type)
            pkg.set_xml("[Content_Types].xml", root)
            return
    ET.SubElement(root, "{%s}Override" % CT_NS, {"PartName": part_name, "ContentType": content_type})
    pkg.set_xml("[Content_Types].xml", root)


def remove_content_override(pkg, part):
    root = pkg.xml("[Content_Types].xml")
    part_name = "/" + part
    changed = False
    for node in list(root.findall("ct:Override", NS)):
        if node.get("PartName") == part_name:
            root.remove(node)
            changed = True
    if changed:
        pkg.set_xml("[Content_Types].xml", root)


def fit_image(intrinsic, area):
    if intrinsic and intrinsic[0] > 0 and intrinsic[1] > 0:
        ratio = float(intrinsic[0]) / float(intrinsic[1])
    else:
        ratio = 4.0 / 3.0
    box_ratio = area["cx"] / area["cy"]
    if ratio >= box_ratio:
        cx = area["cx"]
        cy = cx / ratio
    else:
        cy = area["cy"]
        cx = cy * ratio
    return {"x": area["x"] + (area["cx"] - cx) / 2, "y": area["y"] + (area["cy"] - cy) / 2,
            "cx": cx, "cy": cy}


def split_area(area, count):
    if count <= 1:
        return [area]
    columns = int(math.ceil(math.sqrt(count)))
    rows = int(math.ceil(float(count) / columns))
    gap_x = area["cx"] * .025
    gap_y = area["cy"] * .035
    cell_w = (area["cx"] - gap_x * (columns - 1)) / columns
    cell_h = (area["cy"] - gap_y * (rows - 1)) / rows
    result = []
    for i in range(count):
        row, col = divmod(i, columns)
        result.append({"x": area["x"] + col * (cell_w + gap_x), "y": area["y"] + row * (cell_h + gap_y),
                       "cx": cell_w, "cy": cell_h})
    return result


def add_picture(pkg, slide_root, slide_path, image_path, area, figure, warnings, slide_label):
    with open(image_path, "rb") as f:
        data = f.read()
    ext = normalized_image_extension(image_path, data)
    ensure_content_default(pkg, ext, image_content_type(ext))
    existing_numbers = []
    for name in pkg.entries:
        match = re.match(r"ppt/media/image(\d+)\.", name)
        if match:
            existing_numbers.append(int(match.group(1)))
    media_path = "ppt/media/image%d%s" % (max(existing_numbers or [0]) + 1, ext)
    pkg.entries[media_path] = data
    rels = pkg.rels(slide_path)
    rid = add_rel(rels, REL_IMAGE, relative_target(slide_path, media_path))
    pkg.set_rels(slide_path, rels)
    intrinsic = image_dimensions(data, ext)
    if intrinsic is None:
        warnings.append("Slide %s: intrinsic dimensions unavailable for %s; assumed 4:3" % (slide_label, image_path))
    box = fit_image(intrinsic, area)
    tree = slide_root.find("p:cSld/p:spTree", NS)
    next_id = max([shape_id(s) or 1 for s in all_shapes(slide_root)] + [1]) + 1
    pic = ET.SubElement(tree, qn("p", "pic"))
    nv = ET.SubElement(pic, qn("p", "nvPicPr"))
    ET.SubElement(nv, qn("p", "cNvPr"), {"id": str(next_id), "name": "Figure %d" % next_id,
                                         "descr": str(figure.get("caption_note", ""))})
    c_nv = ET.SubElement(nv, qn("p", "cNvPicPr"))
    ET.SubElement(c_nv, qn("a", "picLocks"), {"noChangeAspect": "1"})
    ET.SubElement(nv, qn("p", "nvPr"))
    blip_fill = ET.SubElement(pic, qn("p", "blipFill"))
    ET.SubElement(blip_fill, qn("a", "blip"), {qn("r", "embed"): rid})
    stretch = ET.SubElement(blip_fill, qn("a", "stretch"))
    ET.SubElement(stretch, qn("a", "fillRect"))
    ET.SubElement(pic, qn("p", "spPr"))
    set_xfrm(pic, box)
    sppr = pic.find("p:spPr", NS)
    geom = ET.SubElement(sppr, qn("a", "prstGeom"), {"prst": "rect"})
    ET.SubElement(geom, qn("a", "avLst"))
    return {"image": os.path.abspath(image_path), "media_part": media_path, "relationship_id": rid,
            "sha256": sha256_bytes(data), "intrinsic_size": intrinsic, "box": {k: round(v, 2) for k, v in box.items()}}


def ensure_notes_master(pkg, pres, pres_rels):
    existing = None
    existing_rid = None
    for rel in rel_list(pres_rels):
        if rel.get("Type") == REL_NOTES_MASTER:
            target = resolve_target("ppt/presentation.xml", rel.get("Target"))
            if target in pkg.entries:
                existing, existing_rid = target, rel.get("Id")
                break
    if existing is None:
        candidates = sorted([n for n in pkg.entries if re.match(r"ppt/notesMasters/notesMaster\d+\.xml$", n)], key=natural_key)
        if candidates:
            existing = candidates[0]
            existing_rid = add_rel(pres_rels, REL_NOTES_MASTER, relative_target("ppt/presentation.xml", existing))
        else:
            number = 1
            existing = "ppt/notesMasters/notesMaster1.xml"
            root = ET.Element(qn("p", "notesMaster"))
            c_sld = ET.SubElement(root, qn("p", "cSld"))
            tree = empty_group_tree()
            c_sld.append(tree)
            body = ET.SubElement(tree, qn("p", "sp"))
            nv = ET.SubElement(body, qn("p", "nvSpPr"))
            ET.SubElement(nv, qn("p", "cNvPr"), {"id": "2", "name": "Notes Placeholder 1"})
            ET.SubElement(nv, qn("p", "cNvSpPr"))
            nvpr = ET.SubElement(nv, qn("p", "nvPr"))
            ET.SubElement(nvpr, qn("p", "ph"), {"type": "body", "idx": "1"})
            ET.SubElement(body, qn("p", "spPr"))
            tx = ET.SubElement(body, qn("p", "txBody"))
            ET.SubElement(tx, qn("a", "bodyPr"))
            ET.SubElement(tx, qn("a", "lstStyle"))
            ET.SubElement(tx, qn("a", "p"))
            ET.SubElement(root, qn("p", "clrMap"), {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2",
                                                       "accent1": "accent1", "accent2": "accent2", "accent3": "accent3",
                                                       "accent4": "accent4", "accent5": "accent5", "accent6": "accent6",
                                                       "hlink": "hlink", "folHlink": "folHlink"})
            pkg.set_xml(existing, root)
            nm_rels = ET.Element("{%s}Relationships" % REL_NS)
            themes = sorted([n for n in pkg.entries if re.match(r"ppt/theme/theme\d+\.xml$", n)], key=natural_key)
            if themes:
                add_rel(nm_rels, REL_THEME, relative_target(existing, themes[0]))
            pkg.set_rels(existing, nm_rels)
            ensure_content_override(pkg, existing, NOTES_MASTER_CT)
            existing_rid = add_rel(pres_rels, REL_NOTES_MASTER, relative_target("ppt/presentation.xml", existing))
    id_list = pres.find("p:notesMasterIdLst", NS)
    if id_list is None:
        id_list = ET.Element(qn("p", "notesMasterIdLst"))
        master_list = pres.find("p:sldMasterIdLst", NS)
        insert_at = list(pres).index(master_list) + 1 if master_list is not None else 0
        pres.insert(insert_at, id_list)
    if not id_list.findall("p:notesMasterId", NS):
        ET.SubElement(id_list, qn("p", "notesMasterId"), {qn("r", "id"): existing_rid})
    return existing


def new_notes_root(notes_text, notes_master_root=None):
    root = ET.Element(qn("p", "notes"))
    c_sld = ET.SubElement(root, qn("p", "cSld"))
    tree = empty_group_tree()
    c_sld.append(tree)
    source_body = None
    if notes_master_root is not None:
        for shape in placeholder_shapes(notes_master_root):
            if placeholder(shape)["type"] == "body":
                source_body = shape
                break
    if source_body is not None:
        body = copy.deepcopy(source_body)
        c_nv_pr = body.find("p:nvSpPr/p:cNvPr", NS)
        if c_nv_pr is not None:
            c_nv_pr.set("id", "3")
        tree.append(body)
    else:
        body = ET.SubElement(tree, qn("p", "sp"))
        nv = ET.SubElement(body, qn("p", "nvSpPr"))
        ET.SubElement(nv, qn("p", "cNvPr"), {"id": "3", "name": "Notes Placeholder 1"})
        ET.SubElement(nv, qn("p", "cNvSpPr"))
        nvpr = ET.SubElement(nv, qn("p", "nvPr"))
        ET.SubElement(nvpr, qn("p", "ph"), {"type": "body", "idx": "1"})
        ET.SubElement(body, qn("p", "spPr"))
        tx = ET.SubElement(body, qn("p", "txBody"))
        ET.SubElement(tx, qn("a", "bodyPr"))
        ET.SubElement(tx, qn("a", "lstStyle"))
    paragraphs = [{"text": p, "level": 0, "bullet": False} for p in notes_text.split("\n") if p.strip()]
    write_paragraphs(body, paragraphs or [{"text": "Presenter notes", "level": 0}], 12)
    override = ET.SubElement(root, qn("p", "clrMapOvr"))
    ET.SubElement(override, qn("a", "masterClrMapping"))
    return root


def allocate_part(pkg, pattern):
    number = 1
    while pattern % number in pkg.entries:
        number += 1
    return pattern % number


def write_notes(pkg, slide_path, notes_text, notes_master_path, existing_notes_path=None):
    notes_path = existing_notes_path
    if not notes_path or notes_path not in pkg.entries:
        notes_path = allocate_part(pkg, "ppt/notesSlides/notesSlide%d.xml")
    master_root = pkg.xml(notes_master_path)
    pkg.set_xml(notes_path, new_notes_root(notes_text, master_root))
    rels = ET.Element("{%s}Relationships" % REL_NS)
    add_rel(rels, REL_NOTES_MASTER, relative_target(notes_path, notes_master_path))
    add_rel(rels, REL_SLIDE, relative_target(notes_path, slide_path))
    pkg.set_rels(notes_path, rels)
    slide_rels = pkg.rels(slide_path)
    found = False
    for rel in rel_list(slide_rels):
        if rel.get("Type") == REL_NOTES:
            rel.set("Target", relative_target(slide_path, notes_path))
            found = True
    if not found:
        add_rel(slide_rels, REL_NOTES, relative_target(slide_path, notes_path))
    pkg.set_rels(slide_path, slide_rels)
    ensure_content_override(pkg, notes_path, NOTES_CT)
    return notes_path


def notes_for_plan(plan_slide):
    pieces = []
    if str(plan_slide.get("notes", "")).strip():
        pieces.append(str(plan_slide.get("notes")).strip())
    else:
        pieces.append("Presenter notes for slide %s: discuss the claim and its supporting evidence." % plan_slide.get("index", ""))
    evidence = plan_slide.get("evidence")
    if evidence:
        locators = []
        for item in evidence:
            if isinstance(item, dict):
                locators.append("%s, p. %s" % (item.get("locator", "source"), item.get("page", "?")))
        if locators:
            pieces.append("Evidence for Q&A: " + "; ".join(locators))
    bullet_evidence = [b.get("evidence") for b in plan_slide.get("bullets", []) if isinstance(b, dict) and b.get("evidence")]
    if bullet_evidence:
        pieces.append("Bullet evidence: " + json.dumps(bullet_evidence, ensure_ascii=False))
    figure_notes = [f.get("caption_note") for f in plan_slide.get("figures", []) if f.get("caption_note")]
    if figure_notes:
        pieces.append("Figure source/caption notes: " + " | ".join(str(x) for x in figure_notes))
    return "\n".join(pieces)


def remove_new_mode_slides(pkg, pres, pres_rels):
    old_paths = slide_paths(pkg)
    old_set = set(old_paths)
    for path in old_paths:
        notes_path = notes_path_for_slide(pkg, path)
        if notes_path:
            pkg.remove(notes_path)
            remove_content_override(pkg, notes_path)
        pkg.remove(path)
        remove_content_override(pkg, path)
    for name in list(pkg.entries):
        if re.match(r"ppt/slides/slide\d+\.xml$", name) or re.match(r"ppt/notesSlides/notesSlide\d+\.xml$", name):
            old_set.add(name)
            pkg.remove(name)
            remove_content_override(pkg, name)
    for rel in list(rel_list(pres_rels)):
        if rel.get("Type") == REL_SLIDE:
            pres_rels.remove(rel)
    slide_list = pres.find("p:sldIdLst", NS)
    if slide_list is None:
        slide_list = ET.Element(qn("p", "sldIdLst"))
        notes_list = pres.find("p:notesMasterIdLst", NS)
        pres.insert(list(pres).index(notes_list) + 1 if notes_list is not None else 0, slide_list)
    for node in list(slide_list):
        slide_list.remove(node)
    return sorted(old_set)


def append_presentation_slide(pres, pres_rels, slide_path):
    rid = add_rel(pres_rels, REL_SLIDE, relative_target("ppt/presentation.xml", slide_path))
    slide_list = pres.find("p:sldIdLst", NS)
    if slide_list is None:
        slide_list = ET.SubElement(pres, qn("p", "sldIdLst"))
    used = []
    for node in slide_list.findall("p:sldId", NS):
        try:
            used.append(int(node.get("id")))
        except (TypeError, ValueError):
            pass
    slide_id = max(used + [255]) + 1
    ET.SubElement(slide_list, qn("p", "sldId"), {"id": str(slide_id), qn("r", "id"): rid})


def populate_slide(pkg, slide_root, slide_path, plan_slide, layout, master_root, slide_size,
                   font_report, warnings, images_report, plan_dir):
    clone_layout_placeholders(slide_root, layout["root"])
    label = str(plan_slide.get("index", slide_path))
    placeholders = [s for s in placeholder_shapes(slide_root) if placeholder(s)["type"] not in SKIP_CONTENT_TYPES]
    title_shapes = [s for s in placeholders if placeholder(s)["type"] in ("title", "ctrTitle")]
    subtitle_shapes = [s for s in placeholders if placeholder(s)["type"] == "subTitle"]
    body_shapes = [s for s in placeholders if usable_body(placeholder(s))]
    picture_shapes = [s for s in placeholders if placeholder(s)["type"] == "pic"]
    for shape in placeholders:
        clear_shape_text(shape)
    title = str(plan_slide.get("title", ""))
    if title_shapes:
        box = geometry(title_shapes[0], layout["root"], master_root, slide_size)
        warning = fit_and_write(title_shapes[0], [{"text": title, "level": 0}], box, 36, 22,
                                font_report, label, "title")
        if warning:
            warnings.append(warning)
    elif title:
        warnings.append("Slide %s: selected layout has no title placeholder" % label)
    claim = str(plan_slide.get("claim", ""))
    subtitle = str(plan_slide.get("subtitle", ""))
    bullets = split_bullets(plan_slide.get("bullets", []))
    if subtitle_shapes:
        sub_paragraphs = ([{"text": subtitle, "level": 0}] if subtitle else [])
        if claim:
            sub_paragraphs.append({"text": claim, "level": 0})
        box = geometry(subtitle_shapes[0], layout["root"], master_root, slide_size)
        warning = fit_and_write(subtitle_shapes[0], sub_paragraphs, box, 20, 12, font_report, label, "subtitle")
        if warning:
            warnings.append(warning)
        claim_for_body = None if plan_slide.get("role") == "title" else claim
    else:
        claim_for_body = claim
        if subtitle:
            bullets.insert(0, {"text": subtitle, "level": 0, "bullet": False})
    if body_shapes:
        if plan_slide.get("role") == "two_column" and len(body_shapes) >= 2:
            midpoint = (len(bullets) + 1) // 2
            groups = [bullets[:midpoint], bullets[midpoint:]]
            if claim_for_body:
                groups[0].insert(0, {"text": claim_for_body, "level": 0, "bullet": False})
        else:
            groups = [([] if not claim_for_body else [{"text": claim_for_body, "level": 0, "bullet": False}]) + bullets]
            groups += [[] for _ in body_shapes[1:]]
        for shape, paragraphs in zip(body_shapes, groups):
            box = geometry(shape, layout["root"], master_root, slide_size)
            warning = fit_and_write(shape, paragraphs, box, 20, 12, font_report, label, "body")
            if warning:
                warnings.append(warning)
    elif claim_for_body or bullets:
        warnings.append("Slide %s: selected layout has no body/object placeholder for claim/bullets" % label)
    figures = plan_slide.get("figures", []) or []
    caption_parts = []
    if plan_slide.get("caption"):
        caption_parts.append(str(plan_slide.get("caption")))
    caption_parts.extend(str(f.get("caption_note")) for f in figures if f.get("caption_note"))
    caption = " | ".join(caption_parts)
    if caption:
        caption_paras = [{"text": "Caption: " + caption, "level": 0, "bullet": False}]
        if len(body_shapes) >= 2:
            shape = body_shapes[1]
            existing_paras = []
            # Rebuild the second body with its current text followed by the caption.
            for para in shape.findall("p:txBody/a:p", NS):
                text = "".join(t.text or "" for t in para.findall(".//a:t", NS))
                if text:
                    existing_paras.append({"text": text, "level": 0, "bullet": True})
            box = geometry(shape, layout["root"], master_root, slide_size)
            warning = fit_and_write(shape, existing_paras + caption_paras, box, 20, 12, font_report, label, "caption/body")
            if warning:
                warnings.append(warning)
        else:
            width, height = slide_size
            box = {"x": width * .10, "y": height * .86, "cx": width * .80, "cy": height * .09}
            warning = add_textbox(slide_root, "Caption " + label, caption_paras, box, slide_size, font_report, label)
            if warning:
                warnings.append(warning)
    if figures:
        if picture_shapes:
            areas = [geometry(s, layout["root"], master_root, slide_size) for s in picture_shapes]
            if len(areas) < len(figures):
                areas = split_area(areas[0], len(figures))
        else:
            width, height = slide_size
            base = {"x": width * .10, "y": height * .22, "cx": width * .80, "cy": height * .60 if caption else height * .66}
            areas = split_area(base, len(figures))
        for shape in picture_shapes:
            parent = slide_root.find("p:cSld/p:spTree", NS)
            parent.remove(shape)
        for figure, area in zip(figures, areas):
            image_name = figure.get("image")
            if not image_name:
                warnings.append("Slide %s: figure without an image path was not rendered" % label)
                continue
            image_path = image_name if os.path.isabs(image_name) else os.path.join(plan_dir, image_name)
            if not os.path.isfile(image_path):
                raise ValueError("Slide %s: image not found: %s" % (label, image_path))
            images_report.append(add_picture(pkg, slide_root, slide_path, image_path, area, figure, warnings, label))


def build_deck(plan_path, template_path, output_path, report_path, mode):
    if mode not in ("new", "adapt"):
        raise ValueError("mode must be new or adapt")
    plan = read_json(plan_path)
    if not isinstance(plan.get("slides"), list) or not plan["slides"]:
        raise ValueError("Plan must contain a non-empty slides array")
    ordered = sorted(plan["slides"], key=lambda s: (int(s.get("index", 0)), str(s.get("title", ""))))
    maximum = plan.get("meta", {}).get("constraints", {}).get("max_slides")
    exact = plan.get("meta", {}).get("constraints", {}).get("slide_count")
    if mode == "new" and exact is not None and len(ordered) != int(exact):
        raise ValueError("Plan has %d slides but slide_count=%s" % (len(ordered), exact))
    if mode == "new" and maximum is not None and len(ordered) > int(maximum):
        raise ValueError("Plan has %d slides, exceeding max_slides=%s" % (len(ordered), maximum))
    input_hash = sha256_file(template_path)
    plan_hash = sha256_file(plan_path)
    pkg = Package(template_path)
    pres, slide_size = presentation_context(pkg)
    pres_rels = pkg.rels("ppt/presentation.xml")
    warnings = []
    if pkg.duplicates:
        warnings.append("Template had duplicate zip entries; only the last copy of each was retained")
    records = layout_records(pkg)
    if not records:
        raise ValueError("Template has no slide layouts")
    existing = slide_paths(pkg)
    removed = remove_new_mode_slides(pkg, pres, pres_rels) if mode == "new" else []
    if mode == "adapt":
        existing = slide_paths(pkg)
    else:
        existing = []
    notes_master = ensure_notes_master(pkg, pres, pres_rels)
    layouts_used = []
    fonts = {}
    images_by_slide = {}
    notes_report = []
    current_paths = list(existing)
    for plan_slide in ordered:
        label = str(plan_slide.get("index", ""))
        edit_index = plan_slide.get("edit_slide_index")
        editing = False
        if mode == "adapt" and edit_index is not None:
            try:
                edit_index = int(edit_index)
                if 1 <= edit_index <= len(existing):
                    slide_path = existing[edit_index - 1]
                    editing = True
                else:
                    warnings.append("Slide %s: edit_slide_index %s is out of range; appending a new slide" % (label, edit_index))
            except (TypeError, ValueError):
                warnings.append("Slide %s: invalid edit_slide_index; appending a new slide" % label)
        if not editing:
            slide_path = allocate_part(pkg, "ppt/slides/slide%d.xml")
            slide_root = new_slide_root()
            current_paths.append(slide_path)
            append_presentation_slide(pres, pres_rels, slide_path)
        else:
            slide_root = pkg.xml(slide_path)
        override = plan_slide.get("layout")
        if editing and override is None:
            existing_layout = layout_path_for_slide(pkg, slide_path)
            layout = next((r for r in records if r["part"] == existing_layout), None)
        else:
            layout = None
        role = str(plan_slide.get("role", "content"))
        if layout is None:
            layout = select_layout(records, role, override, warnings, label)
        elif editing and not layout_supports_role(layout, role):
            warnings.append("Slide %s: existing layout %s does not support role %s; using a role fallback" %
                            (label, layout["part"], role))
            layout = select_layout(records, role, None, warnings, label)
        set_slide_layout(pkg, slide_path, layout["part"])
        master_root = master_for_layout(pkg, layout["part"])
        font_report = []
        image_report = []
        populate_slide(pkg, slide_root, slide_path, plan_slide, layout, master_root, slide_size,
                       font_report, warnings, image_report, os.path.dirname(os.path.abspath(plan_path)))
        pkg.set_xml(slide_path, slide_root)
        ensure_content_override(pkg, slide_path, SLIDE_CT)
        notes_text = notes_for_plan(plan_slide)
        if normalized_text(notes_text) == normalized_text(root_text(slide_root)):
            notes_text += "\nPresenter note: use this slide as a speaking prompt rather than reading it verbatim."
            warnings.append("Slide %s: supplied notes duplicated slide text; a presenter-only sentence was added" % label)
        notes_path = write_notes(pkg, slide_path, notes_text, notes_master,
                                 notes_path_for_slide(pkg, slide_path) if editing else None)
        layouts_used.append({"plan_index": plan_slide.get("index"), "slide_part": slide_path,
                             "layout": layout["part"], "layout_name": layout["name"], "edited_existing": editing})
        fonts[slide_path] = font_report
        images_by_slide[slide_path] = image_report
        notes_report.append({"slide_part": slide_path, "notes_part": notes_path, "characters": len(notes_text)})
    pkg.set_xml("ppt/presentation.xml", pres)
    pkg.set_rels("ppt/presentation.xml", pres_rels)
    if maximum is not None and len(slide_paths(pkg)) > int(maximum):
        warnings.append("Built deck has %d slides, exceeding max_slides=%s" % (len(slide_paths(pkg)), maximum))
    if exact is not None and len(slide_paths(pkg)) != int(exact):
        warnings.append("Built deck has %d slides but slide_count=%s" % (len(slide_paths(pkg)), exact))
    pkg.save(output_path)
    evidence_path = os.path.splitext(os.path.abspath(output_path))[0] + ".evidence.json"
    evidence_map = {
        "format": "page-evidence-map-v1",
        "case_id": plan.get("case_id"),
        "meta": plan.get("meta", {}),
        "narrative": plan.get("meta", {}).get("narrative", plan.get("narrative")),
        "slides": [{"index": s.get("index"), "title": s.get("title"), "claim": s.get("claim"),
                    "evidence": s.get("evidence", []), "figures": s.get("figures", []),
                    "notes": s.get("notes"), "open_issues": s.get("open_issues", [])}
                   for s in ordered],
        "open_issues": plan.get("open_issues", []),
        "deck_sha256": sha256_file(output_path),
    }
    write_json(evidence_path, evidence_map)
    # Re-open to detect packaging mistakes before reporting success.
    check = Package(output_path)
    actual_count = len(slide_paths(check))
    report = {
        "mode": mode, "plan": os.path.abspath(plan_path), "template": os.path.abspath(template_path),
        "output": os.path.abspath(output_path), "evidence_map": evidence_path, "input_sha256": input_hash, "plan_sha256": plan_hash,
        "output_sha256": sha256_file(output_path), "slide_count": actual_count,
        "planned_slide_count": len(ordered), "removed_template_slides": removed,
        "layouts_used": layouts_used, "warnings": warnings, "font_sizes": fonts,
        "images": images_by_slide, "notes": notes_report,
        "preserved_masters": sorted(n for n in check.entries if re.match(r"ppt/slideMasters/", n)),
        "preserved_layouts": sorted(n for n in check.entries if re.match(r"ppt/slideLayouts/slideLayout\d+\.xml$", n)),
        "preserved_themes": sorted(n for n in check.entries if re.match(r"ppt/theme/theme\d+\.xml$", n)),
        "duplicate_zip_entries": check.duplicates,
    }
    write_json(report_path, report)
    return report


def normalized_text(text):
    return re.sub(r"\s+", " ", text or "").strip().casefold()


def verify_deck(pptx_path, plan_path, report_path, render_report_path=None):
    failures = []
    warnings = []
    checks = []
    slide_reports = []
    try:
        pkg = Package(pptx_path)
        plan = read_json(plan_path)
        pres, slide_size = presentation_context(pkg)
        paths = slide_paths(pkg)
        plan_count = len(plan.get("slides", []))
        maximum = plan.get("meta", {}).get("constraints", {}).get("max_slides")
        exact = plan.get("meta", {}).get("constraints", {}).get("slide_count")
        count_ok = len(paths) >= plan_count
        if not any("edit_slide_index" in s for s in plan.get("slides", [])):
            count_ok = count_ok and len(paths) == plan_count
        if maximum is not None:
            count_ok = count_ok and len(paths) <= int(maximum)
        if exact is not None:
            count_ok = count_ok and len(paths) == int(exact)
        checks.append({"name": "slide_count", "passed": count_ok,
                       "actual": len(paths), "planned": plan_count, "max_slides": maximum, "required_exact": exact})
        if not count_ok:
            failures.append("Slide count %d is inconsistent with plan (%d) or max_slides (%s)" % (len(paths), plan_count, maximum))
        for position, slide_path in enumerate(paths, 1):
            root = pkg.xml(slide_path)
            layout_path = layout_path_for_slide(pkg, slide_path)
            layout_root = pkg.xml(layout_path) if layout_path in pkg.entries else None
            master_root = master_for_layout(pkg, layout_path) if layout_path else None
            text_shapes = [s for s in all_shapes(root) if s.tag == qn("p", "sp") and shape_text(s).strip()]
            placeholder_chars = sum(len(shape_text(s).strip()) for s in text_shapes if placeholder(s) is not None)
            all_chars = sum(len(shape_text(s).strip()) for s in text_shapes)
            ratio = float(placeholder_chars) / all_chars if all_chars else 0.0
            off_slide = []
            overflow = []
            for shape in all_shapes(root):
                box = effective_xfrm(shape, layout_root, master_root)
                if box:
                    if box["x"] < -1000 or box["y"] < -1000 or box["cx"] <= 0 or box["cy"] <= 0 or \
                       box["x"] + box["cx"] > slide_size[0] + 1000 or box["y"] + box["cy"] > slide_size[1] + 1000:
                        off_slide.append({"shape": shape_name(shape), "box": box})
                if shape.tag == qn("p", "sp") and shape_text(shape).strip():
                    ph = placeholder(shape)
                    is_title = ph and ph["type"] in ("title", "ctrTitle")
                    default_size = 36 if is_title else 20
                    size = run_font_size(shape, default_size)
                    paragraphs = []
                    for para in shape.findall("p:txBody/a:p", NS):
                        text = "".join(t.text or "" for t in para.findall(".//a:t", NS))
                        ppr = para.find("a:pPr", NS)
                        try:
                            level = int(ppr.get("lvl", "0")) if ppr is not None else 0
                        except ValueError:
                            level = 0
                        paragraphs.append({"text": text, "level": level})
                    estimate = estimate_text_layout(paragraphs, box or default_box(ph, slide_size), size)
                    if estimate["overflow"]:
                        overflow.append({"shape": shape_name(shape), "font_size_pt": size, "estimate": estimate})
            distortion = []
            rels = relationship_map(pkg, slide_path)
            for pic in root.findall(".//p:pic", NS):
                blip = pic.find("p:blipFill/a:blip", NS)
                rid = blip.get(qn("r", "embed")) if blip is not None else None
                rel = rels.get(rid)
                box = direct_xfrm(pic)
                if not rel or rel["target"] not in pkg.entries or not box:
                    continue
                data = pkg.entries[rel["target"]]
                ext = posixpath.splitext(rel["target"])[1]
                intrinsic = image_dimensions(data, ext)
                if intrinsic and intrinsic[0] and intrinsic[1]:
                    intrinsic_ratio = float(intrinsic[0]) / intrinsic[1]
                    shown_ratio = box["cx"] / box["cy"]
                    error = abs(shown_ratio / intrinsic_ratio - 1.0)
                    if error > .02:
                        distortion.append({"shape": shape_name(pic), "relative_error": error,
                                           "intrinsic_ratio": intrinsic_ratio, "shown_ratio": shown_ratio})
            notes_path = notes_path_for_slide(pkg, slide_path)
            notes_text = root_text(pkg.xml(notes_path)) if notes_path in pkg.entries else ""
            slide_text = root_text(root)
            notes_present = bool(notes_text.strip())
            notes_distinct = notes_present and normalized_text(notes_text) != normalized_text(slide_text)
            editable = bool(text_shapes)
            prompts = [text for text in (shape_text(s) for s in text_shapes)
                       if re.search(r"Click to (add|edit) (Master )?(title|text|subtitle)", text, re.I)]
            slide_reports.append({"index": position, "part": slide_path, "layout": layout_path,
                                  "placeholder_text_ratio": round(ratio, 4), "editable_text": editable,
                                  "off_slide": off_slide, "estimated_overflow": overflow,
                                  "picture_aspect_distortion": distortion,
                                  "notes_part": notes_path, "notes_present": notes_present,
                                  "notes_distinct": notes_distinct, "layout_prompt_text": prompts})
            if off_slide:
                failures.append("Slide %d has off-slide or invalid geometry" % position)
            if overflow:
                failures.append("Slide %d has estimated text overflow" % position)
            if distortion:
                failures.append("Slide %d has distorted pictures" % position)
            if not notes_present:
                failures.append("Slide %d has no notesSlide text" % position)
            elif not notes_distinct:
                failures.append("Slide %d notes are not distinct from slide text" % position)
            if not editable:
                failures.append("Slide %d has no editable slide text" % position)
            if prompts:
                failures.append("Slide %d retains layout prompt text" % position)
            if all_chars and ratio < .5:
                warnings.append("Slide %d has a low placeholder text ratio (%.2f)" % (position, ratio))
        checks.append({"name": "slides_structural_quality", "passed": not any(
            s["off_slide"] or s["estimated_overflow"] or s["picture_aspect_distortion"] or
            not s["notes_present"] or not s["notes_distinct"] or not s["editable_text"] or s["layout_prompt_text"]
            for s in slide_reports)})
        content_fidelity = []
        if len(paths) == plan_count:
            for position, plan_slide in enumerate(sorted(plan.get("slides", []), key=lambda s: int(s.get("index", 0)))):
                actual_text = normalized_text(root_text(pkg.xml(paths[position])))
                expected = [plan_slide.get("title", ""), plan_slide.get("claim", ""), plan_slide.get("subtitle", ""),
                            plan_slide.get("caption", "")]
                expected += [b.get("text", "") if isinstance(b, dict) else str(b) for b in plan_slide.get("bullets", [])]
                expected += [f.get("caption_note", "") for f in plan_slide.get("figures", []) if isinstance(f, dict)]
                missing = [str(text) for text in expected if str(text).strip() and normalized_text(str(text)) not in actual_text]
                content_fidelity.append({"slide": plan_slide.get("index", position + 1), "missing_text": missing})
                if missing:
                    failures.append("Slide %s is missing planned visible text" % plan_slide.get("index", position + 1))
        checks.append({"name": "content_fidelity", "passed": not any(x["missing_text"] for x in content_fidelity),
                       "slides": content_fidelity, "applicable": len(paths) == plan_count})
        if pkg.duplicates:
            failures.append("PPTX contains duplicate zip entries")
        checks.append({"name": "unique_zip_entries", "passed": not pkg.duplicates, "duplicates": pkg.duplicates})
        missing_targets = []
        for rels_name in sorted(n for n in pkg.entries if n.endswith(".rels")):
            if rels_name == "_rels/.rels":
                source_part = ""
            else:
                source_part = posixpath.join(posixpath.dirname(posixpath.dirname(rels_name)), posixpath.basename(rels_name)[:-5])
            for rel in rel_list(pkg.xml(rels_name)):
                if rel.get("TargetMode") == "External":
                    continue
                target = resolve_target(source_part, rel.get("Target", ""))
                if target not in pkg.entries:
                    missing_targets.append({"rels": rels_name, "id": rel.get("Id"), "target": target})
        checks.append({"name": "relationship_targets", "passed": not missing_targets, "missing": missing_targets})
        if missing_targets:
            failures.append("PPTX has %d internal relationships with missing targets" % len(missing_targets))
    except (ValueError, KeyError, ET.ParseError, zipfile.BadZipFile, OSError) as exc:
        failures.append("Unable to parse PPTX: %s" % exc)
        slide_reports = []
    render_info = None
    if render_report_path:
        try:
            render_info = read_json(render_report_path)
            pages = render_info.get("pdf_pages")
            if pages is None:
                failures.append("Render report has no pdf_pages")
                checks.append({"name": "pdf_page_count", "passed": False, "pdf_pages": None})
            else:
                actual = len(slide_reports)
                ok = int(pages) == actual
                checks.append({"name": "pdf_page_count", "passed": ok, "pdf_pages": pages, "slides": actual})
                if not ok:
                    failures.append("PDF page count %s differs from slide count %d" % (pages, actual))
            pngs = render_info.get("png", render_info.get("pngs", [])) or []
            existing_pngs = [p for p in pngs if os.path.isfile(p)]
            preview_ok = bool(pngs) and len(existing_pngs) == len(pngs)
            if pages is not None:
                preview_ok = preview_ok and len(existing_pngs) == int(pages) == len(slide_reports)
            checks.append({"name": "preview_presence", "passed": preview_ok,
                           "listed": len(pngs), "existing": len(existing_pngs), "required": len(slide_reports)})
            if not preview_ok:
                failures.append("Rendered PNG previews are missing")
        except (OSError, ValueError) as exc:
            failures.append("Unable to read render report: %s" % exc)
    else:
        warnings.append("No render report supplied; PDF pages and PNG previews were not tested")
        checks.append({"name": "preview_presence", "passed": None, "reason": "render report not supplied"})
    report = {"pptx": os.path.abspath(pptx_path), "plan": os.path.abspath(plan_path),
              "sha256": sha256_file(pptx_path) if os.path.isfile(pptx_path) else None,
              "passed": not failures, "checks": checks, "failures": failures,
              "warnings": warnings, "slides": slide_reports, "render_report": render_info}
    write_json(report_path, report)
    return report


def command_output(command, timeout=20):
    try:
        proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=timeout)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def pdf_page_count(pdf_path):
    pdfinfo = shutil.which("pdfinfo")
    if pdfinfo:
        code, out, err = command_output([pdfinfo, pdf_path], 30)
        if code == 0:
            match = re.search(r"^Pages:\s+(\d+)", out, re.M)
            if match:
                return int(match.group(1))
    return None


def render_deck(pptx_path, outdir, report_path, timeout_seconds=90):
    outdir = os.path.abspath(outdir)
    os.makedirs(outdir, exist_ok=True)
    report = {"pptx": os.path.abspath(pptx_path), "outdir": outdir, "renderer": None,
              "renderer_version": None, "pdf": None, "pdf_pages": None, "png": [],
              "failures": [], "font_substitution_warnings": [], "render_gap": None}
    pdf_path = os.path.join(outdir, Path(pptx_path).stem + ".pdf")
    # Do not mistake products of an earlier run for a successful render.
    if os.path.isfile(pdf_path):
        os.remove(pdf_path)
    for name in os.listdir(outdir):
        candidate = os.path.join(outdir, name)
        if os.path.isfile(candidate) and re.match(r"slide-\d+\.png$", name, re.I):
            os.remove(candidate)
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    completed = False
    if soffice:
        report["renderer"] = "libreoffice"
        code, version, err = command_output([soffice, "--version"], 15)
        report["renderer_version"] = version or err or None
        try:
            proc = subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", outdir,
                                   os.path.abspath(pptx_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  universal_newlines=True, timeout=timeout_seconds)
            output_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
            if proc.returncode != 0:
                report["failures"].append("LibreOffice exited %d: %s" % (proc.returncode, output_text.strip()))
        except subprocess.TimeoutExpired:
            report["failures"].append("LibreOffice conversion timed out after %ss" % timeout_seconds)
            output_text = "timeout"
        except OSError as exc:
            report["failures"].append("LibreOffice could not start: %s" % exc)
            output_text = str(exc)
        report["font_substitution_warnings"] = sorted(set(re.findall(r"[^\n]*(?:font|substitut)[^\n]*", output_text, re.I)))
        completed = os.path.isfile(pdf_path)
    elif os.name == "nt" and shutil.which("powershell.exe"):
        report["renderer"] = "powerpoint_com"
        ps1_path = None
        try:
            fd, ps1_path = tempfile.mkstemp(prefix="deck_render_", suffix=".ps1", dir=outdir)
            os.close(fd)
            # Paths are passed as arguments, avoiding interpolation/escaping in script source.
            script = r'''param([string]$InputPptx, [string]$OutputPdf, [string]$PngDirectory)
$ErrorActionPreference = "Stop"
$app = $null
$pres = $null
try {
  $app = New-Object -ComObject PowerPoint.Application
  Write-Output ("PowerPointVersion=" + $app.Version)
  $pres = $app.Presentations.Open($InputPptx, $true, $false, $false)
  $pres.SaveAs($OutputPdf, 32)
  New-Item -ItemType Directory -Force -Path $PngDirectory | Out-Null
  $pres.Export($PngDirectory, "PNG")
  $pres.Close()
  $pres = $null
  $app.Quit()
  $app = $null
  Write-Output "PowerPointExport=OK"
} finally {
  if ($pres -ne $null) { try { $pres.Close() } catch {} }
  if ($app -ne $null) { try { $app.Quit() } catch {} }
  if ($pres -ne $null) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($pres) }
  if ($app -ne $null) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($app) }
  [GC]::Collect()
  [GC]::WaitForPendingFinalizers()
}
'''
            with open(ps1_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
                f.write(script)
            png_dir = os.path.join(outdir, "png")
            if os.path.isdir(png_dir):
                for name in os.listdir(png_dir):
                    candidate = os.path.join(png_dir, name)
                    if os.path.isfile(candidate) and name.lower().endswith(".png"):
                        os.remove(candidate)
            proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                   "-File", ps1_path, os.path.abspath(pptx_path), pdf_path, png_dir],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                                  timeout=timeout_seconds)
            output_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
            match = re.search(r"PowerPointVersion=(.+)", output_text)
            report["renderer_version"] = match.group(1).strip() if match else None
            if proc.returncode != 0:
                report["failures"].append("PowerPoint COM exited %d: %s" % (proc.returncode, output_text.strip()))
            report["font_substitution_warnings"] = sorted(set(re.findall(r"[^\n]*(?:font|substitut)[^\n]*", output_text, re.I)))
            completed = os.path.isfile(pdf_path)
        except subprocess.TimeoutExpired:
            report["failures"].append("PowerPoint COM timed out after %ss" % timeout_seconds)
        except OSError as exc:
            report["failures"].append("PowerPoint COM could not start: %s" % exc)
        finally:
            if ps1_path and os.path.isfile(ps1_path):
                try:
                    os.remove(ps1_path)
                except OSError:
                    pass
    else:
        report["render_gap"] = "No soffice/libreoffice or Windows PowerPoint COM renderer is available"
        report["failures"].append(report["render_gap"])
    if completed:
        report["pdf"] = pdf_path
        pdftoppm = shutil.which("pdftoppm")
        if pdftoppm:
            prefix = os.path.join(outdir, "slide")
            try:
                proc = subprocess.run([pdftoppm, "-png", pdf_path, prefix], stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout_seconds)
                if proc.returncode != 0:
                    report["failures"].append("pdftoppm exited %d: %s" % (proc.returncode, proc.stderr.strip()))
            except subprocess.TimeoutExpired:
                report["failures"].append("pdftoppm timed out after %ss" % timeout_seconds)
            pngs = sorted([os.path.join(outdir, n) for n in os.listdir(outdir)
                           if re.match(r"slide-\d+\.png$", n, re.I)], key=natural_key)
            report["png"] = pngs
        elif os.path.isdir(os.path.join(outdir, "png")):
            report["png"] = sorted([os.path.join(outdir, "png", n) for n in os.listdir(os.path.join(outdir, "png"))
                                    if n.lower().endswith(".png")], key=natural_key)
        else:
            report["failures"].append("pdftoppm is unavailable; PDF was created but PNG pages were not")
        report["pdf_pages"] = pdf_page_count(pdf_path)
        if report["pdf_pages"] is None and report["png"]:
            report["pdf_pages"] = len(report["png"])
        if report["pdf_pages"] is None:
            report["failures"].append("PDF page count could not be determined")
    elif not report["render_gap"]:
        if report["renderer"] == "powerpoint_com" and not report["renderer_version"]:
            report["render_gap"] = "PowerPoint COM did not initialize; no renderer completed the job"
        report["failures"].append("Renderer did not create the expected PDF")
    report["passed"] = completed and not report["failures"]
    write_json(report_path, report)
    return report


def contract_fields(contract):
    fields = []
    if isinstance(contract, dict):
        if isinstance(contract.get("properties"), dict):
            fields = list(contract["properties"].keys())
            required = contract.get("required")
            if isinstance(required, list):
                for name in required:
                    if name not in fields:
                        fields.append(name)
        else:
            fields = list(contract.keys())
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                fields.append(item)
            elif isinstance(item, dict):
                name = item.get("name", item.get("field", item.get("key", item.get("id"))))
                if name is None and len(item) == 1:
                    name = next(iter(item))
                if name is not None:
                    fields.append(str(name))
    return list(dict.fromkeys(fields))


def find_output_contract(value, depth=0):
    if depth > 5 or not isinstance(value, dict):
        return None
    contract = value.get("output_contract")
    if isinstance(contract, (dict, list)):
        return contract
    for child in value.values():
        found = find_output_contract(child, depth + 1)
        if found is not None:
            return found
    return None


def emit_result(case_path, fields_path, output_path, status=None, reasons=None):
    case = read_json(case_path)
    supplied = read_json(fields_path)
    if not isinstance(supplied, dict):
        raise ValueError("FIELDS.json must be a JSON object")
    if isinstance(supplied.get("fields"), dict):
        supplied = supplied["fields"]
    existing = {}
    if os.path.isfile(output_path):
        old = read_json(output_path)
        if isinstance(old, dict):
            existing = old
    result = dict(existing)
    result.update(supplied)
    if "case_id" in case:
        result["case_id"] = case["case_id"]
    elif "id" in case:
        result["case_id"] = case["id"]
    contract = find_output_contract(case) or supplied.get("output_contract")
    required_fields = contract_fields(contract)
    if not required_fields:
        required_fields = [k for k in supplied if k not in ("output_contract", "run_status")]
    reasons = reasons or []
    null_reasons = dict(existing.get("run_status", {}).get("null_reasons", {}))
    for field in required_fields:
        if field not in result or result[field] is None:
            result[field] = None
            null_reasons[field] = reasons[:] or ["No value was supplied for this contract field"]
        elif field in supplied and supplied[field] is not None:
            null_reasons.pop(field, None)
    actual_status = status or ("partial" if null_reasons else "complete")
    if "status" in required_fields and "status" not in supplied:
        result["status"] = actual_status
    old_status = existing.get("run_status", {}) if isinstance(existing.get("run_status"), dict) else {}
    changes = sorted(set(old_status.get("changes", [])) | set(supplied.keys()))
    uncertainty = list(old_status.get("uncertainty", []))
    for reason in reasons:
        if reason not in uncertainty:
            uncertainty.append(reason)
    result["run_status"] = {
        "status": actual_status, "null_reasons": null_reasons,
        "uncertainty": uncertainty, "changes": changes,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    write_json(output_path, result)
    return result


def make_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("inspect", help="Inspect a PPTX package")
    p.add_argument("--pptx", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("build", help="Build a deck from a JSON plan")
    p.add_argument("--plan", required=True)
    p.add_argument("--template", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--report", required=True)
    p.add_argument("--mode", required=True, choices=("new", "adapt"))
    p = sub.add_parser("verify", help="Verify PPTX structure and quality")
    p.add_argument("--pptx", required=True)
    p.add_argument("--plan", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--render-report")
    p = sub.add_parser("render", help="Render PDF and PNG previews")
    p.add_argument("--pptx", required=True)
    p.add_argument("--outdir", required=True)
    p.add_argument("--report", required=True)
    p = sub.add_parser("result", help="Emit a contract-complete result JSON")
    p.add_argument("--case", required=True)
    p.add_argument("--fields", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--status", choices=("complete", "partial", "failed"))
    p.add_argument("--reason", action="append", default=[])
    return parser


def main(argv=None):
    args = make_parser().parse_args(argv)
    try:
        if args.command == "inspect":
            report = inspect_deck(args.pptx)
            write_json(args.out, report)
            print(json.dumps({"slide_count": report["slide_count"], "out": os.path.abspath(args.out)}))
            return 0
        if args.command == "build":
            report = build_deck(args.plan, args.template, args.out, args.report, args.mode)
            print(json.dumps({"slide_count": report["slide_count"], "output_sha256": report["output_sha256"]}))
            return 0
        if args.command == "verify":
            report = verify_deck(args.pptx, args.plan, args.out, args.render_report)
            print(json.dumps({"passed": report["passed"], "failures": len(report["failures"])}))
            return 0 if report["passed"] else 1
        if args.command == "render":
            report = render_deck(args.pptx, args.outdir, args.report)
            print(json.dumps({"passed": report["passed"], "renderer": report["renderer"],
                              "pdf_pages": report["pdf_pages"], "png_count": len(report["png"])}))
            return 0 if report["passed"] else 1
        if args.command == "result":
            report = emit_result(args.case, args.fields, args.out, args.status, args.reason)
            print(json.dumps({"status": report["run_status"]["status"], "out": os.path.abspath(args.out)}))
            return 0
    except (OSError, ValueError, KeyError, ET.ParseError, zipfile.BadZipFile) as exc:
        print("deck_tool: %s" % exc, file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
