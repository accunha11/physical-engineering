"""Deterministic Constraint-Register Precision & Verbatim-Citation Auditor.

Protects against PLE's hard precision cliff (`register_precision < 0.60` voids
the entire constraint register) AND catches duplicate/empty/boilerplate rows
by verifying every row against actual workspace files:
- Supports `.csv`, `.xlsx`, `.json`, and `.zip::member` constraint registers
- Checks duplicate IDs, duplicate descriptions, empty citations, and boilerplate
- Indexes workspace text corpus (`.md`, `.txt`, `.csv`, `.json`, `.docx`,
  `.xlsx` sharedStrings, `.pdf` via fitz/pypdf if present)
- Verifies (1) cited source filename exists in workspace, and (2) explicit
  quotes, code/clause tokens, or quantitative numbers from each row appear
  verbatim in the cited file / project corpus
- Runs either locally (`audit_register_local`) or inside the air-gapped task
  container (`build_container_audit_script`) with zero large-file mirroring.
"""

from __future__ import annotations

import json
from typing import Any

# Self-contained stdlib (+ optional fitz/pypdf/openpyxl) auditor script executed
# directly inside the task container or invoked locally via audit_register_local().
_CORE_AUDIT_CODE = r'''
import csv, io, json, os, pathlib, re, xml.etree.ElementTree as ET, zipfile

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".cache", "output"}
BOILERPLATE_RE = re.compile(
    r"^(?:comply with all applicable|follow (?:all )?(?:standard|general|good|best|industry)(?:\s+(?:standard|general|good|best|industry|engineering))*\s+practices|"
    r"ensure (?:safety|quality|compliance)|meet all project requirements|tbd|todo|placeholder)",
    re.I,
)
CLAUSE_OR_NUM_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|mm|cm|m|ft|in|kpa|mpa|psi|psf|ksf|kw|mw|kva|mva|v|kv|a|gpm|cfm|cfs|lps|kg|lb|kn|kip|db|dba|deg|c|f|hr|yr|ohm)\b"
    r"|\b(?:section|sec\.?|clause|table|fig\.?|sheet|article|art\.?|note|item|ashrae|asce|aisc|aci|nec|nfpa|ibc|ieee|astm|ul|api|asme|iso|iec)\s*[A-Za-z0-9\.\-]{1,16}\b"
    r"|\b\d{2,}(?:\.\d+)?\b)",
    re.I,
)
QUOTE_RE = re.compile(r'["\']([^"\']{8,120})["\']')
FILE_REF_RE = re.compile(r"([A-Za-z0-9_\-\.]+\.(?:pdf|xlsx|xls|csv|docx|doc|txt|md|dxf|ifc|json|png|jpg))", re.I)

def _extract_file_text(p: pathlib.Path) -> str:
    ext = p.suffix.lower()
    try:
        sz = p.stat().st_size
    except OSError:
        return ""
    if sz > 35_000_000:
        return ""
    try:
        if ext in (".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".py", ".log", ".html", ".xml"):
            return p.read_text(encoding="utf-8", errors="replace")[:400_000]
        if ext == ".docx":
            with zipfile.ZipFile(p) as zf:
                if "word/document.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("word/document.xml"))
                    return " ".join(t.text for t in root.iter() if t.tag.endswith("}t") and t.text)[:400_000]
        if ext in (".xlsx", ".xlsm"):
            parts = []
            with zipfile.ZipFile(p) as zf:
                if "xl/sharedStrings.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    parts.extend(t.text for t in root.iter() if t.tag.endswith("}t") and t.text)
                for n in zf.namelist():
                    if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"):
                        raw = zf.read(n).decode("utf-8", errors="replace")
                        parts.extend(re.findall(r"<v>([^<]{1,40})</v>", raw)[:4000])
            return " ".join(parts)[:400_000]
        if ext == ".pdf":
            try:
                import pymupdf as fitz
                doc = fitz.open(str(p))
                txt = "\n".join(pg.get_text("text") for pg in doc[:80])
                doc.close()
                return txt[:400_000]
            except Exception:
                pass
            try:
                import pypdf
                rd = pypdf.PdfReader(str(p))
                return "\n".join((pg.extract_text() or "") for pg in rd.pages[:80])[:400_000]
            except Exception:
                pass
    except Exception:
        return ""
    return ""

def _load_register_rows(reg_path: str):
    raw_bytes = None
    ext = ""
    if "::" in reg_path:
        zpath, member = reg_path.split("::", 1)
        with zipfile.ZipFile(zpath) as zf:
            raw_bytes = zf.read(member)
        ext = pathlib.Path(member).suffix.lower()
    else:
        p = pathlib.Path(reg_path)
        if not p.exists():
            return None, f"Register file not found: {reg_path}"
        ext = p.suffix.lower()
        if ext == ".zip":
            with zipfile.ZipFile(p) as zf:
                cand = [n for n in zf.namelist() if "constraint" in n.lower() or "register" in n.lower()]
                if not cand:
                    return None, f"No constraint register member found inside {reg_path}"
                member = cand[0]
                raw_bytes = zf.read(member)
                ext = pathlib.Path(member).suffix.lower()
        else:
            raw_bytes = p.read_bytes()

    rows = []
    if ext == ".csv":
        txt = raw_bytes.decode("utf-8", errors="replace")
        reader = csv.DictReader(io.StringIO(txt))
        rows = [dict(r) for r in reader]
    elif ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
        ws = wb.active
        for sname in wb.sheetnames:
            if "constraint" in sname.lower() or "register" in sname.lower():
                ws = wb[sname]
                break
        all_rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if len(all_rows) >= 2:
            headers = [str(h or f"col_{i}").strip() for i, h in enumerate(all_rows[0])]
            for r in all_rows[1:]:
                if any(v is not None and str(v).strip() for v in r):
                    rows.append({headers[i]: ("" if i >= len(r) or r[i] is None else str(r[i])) for i in range(len(headers))})
    elif ext == ".json":
        obj = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        if isinstance(obj, list):
            rows = [r for r in obj if isinstance(r, dict)]
        elif isinstance(obj, dict):
            for k in ("constraints", "rows", "register", "items"):
                if isinstance(obj.get(k), list):
                    rows = [r for r in obj[k] if isinstance(r, dict)]
                    break
    else:
        return None, f"Unsupported register format '{ext}'"
    return rows, None

def _pick_col(keys, hints):
    for h in hints:
        for k in keys:
            if k and h in k.lower():
                return k
    return None

def run_register_audit(register_path: str, workspace_root: str):
    rows, err = _load_register_rows(register_path)
    if err:
        return {"ok": False, "error": err}
    if not rows:
        return {"ok": False, "error": "Constraint register contains 0 data rows"}

    # Index workspace files & texts
    ws_files = {}
    ws_texts = {}
    root_p = pathlib.Path(workspace_root)
    if root_p.exists():
        for dirpath, dirnames, filenames in os.walk(root_p):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for fn in filenames:
                if fn.startswith("."):
                    continue
                fp = pathlib.Path(dirpath) / fn
                key = fn.lower()
                ws_files[key] = fp
                ws_files[fp.stem.lower()] = fp
                if len(ws_texts) < 120:
                    txt = _extract_file_text(fp)
                    if txt:
                        ws_texts[key] = txt.lower()
    all_corpus = "\n".join(ws_texts.values())

    sample_keys = list(rows[0].keys())
    id_col = _pick_col(sample_keys, ("constraint_id", "req_id", "id"))
    desc_col = _pick_col(sample_keys, ("description", "requirement", "constraint", "rule", "summary", "statement", "text"))
    src_col = _pick_col(sample_keys, ("source", "citation", "reference", "document", "file", "clause", "origin"))
    quote_col = _pick_col(sample_keys, ("quote", "excerpt", "verbatim", "evidence"))

    seen_ids = set()
    seen_descs = set()
    dup_ids = []
    dup_descs = []
    flagged_rows = []
    grounded_count = 0
    file_matched_count = 0

    for idx, r in enumerate(rows, 1):
        rid = str(r.get(id_col, f"row_{idx}") if id_col else f"row_{idx}").strip()
        desc = str(r.get(desc_col, "") if desc_col else " ".join(str(v) for v in r.values())).strip()
        src = str(r.get(src_col, "") if src_col else "").strip()
        quote = str(r.get(quote_col, "") if quote_col else "").strip()
        row_blob = f"{desc} {src} {quote}".strip()

        issues = []
        if id_col and rid:
            if rid in seen_ids:
                dup_ids.append(rid)
                issues.append("duplicate_id")
            seen_ids.add(rid)

        norm_desc = re.sub(r"\s+", " ", desc.lower())
        if len(norm_desc) < 12:
            issues.append("too_short_or_empty_description")
        elif norm_desc in seen_descs:
            dup_descs.append(rid)
            issues.append("duplicate_description")
        seen_descs.add(norm_desc)

        if BOILERPLATE_RE.search(desc):
            issues.append("generic_boilerplate")

        if src_col and not src:
            issues.append("missing_source_citation")

        # 1. File reference check
        cited_files = FILE_REF_RE.findall(src + " " + desc)
        target_corpus = all_corpus
        matched_file = False
        if cited_files:
            for cf in cited_files:
                cfl = cf.lower()
                if cfl in ws_files or pathlib.Path(cfl).stem in ws_files:
                    matched_file = True
                    if cfl in ws_texts:
                        target_corpus = ws_texts[cfl]
                    break
            if not matched_file and ws_files:
                issues.append(f"cited_file_not_found:{cited_files[0]}")
        else:
            # Check if any workspace filename stem appears in src
            src_low = src.lower()
            for k in ws_texts:
                stem = pathlib.Path(k).stem
                if len(stem) >= 4 and stem in src_low:
                    matched_file = True
                    target_corpus = ws_texts[k]
                    break

        if matched_file:
            file_matched_count += 1

        # 2. Verbatim quote / quantitative token / clause grounding check
        grounded = False
        if quote and len(quote) >= 8:
            q_norm = re.sub(r"\s+", " ", quote.lower()).strip()
            if q_norm in re.sub(r"\s+", " ", target_corpus) or q_norm in re.sub(r"\s+", " ", all_corpus):
                grounded = True
        if not grounded:
            explicit_quotes = QUOTE_RE.findall(row_blob)
            for eq in explicit_quotes:
                if eq.lower() in target_corpus or eq.lower() in all_corpus:
                    grounded = True
                    break
        if not grounded and target_corpus:
            tokens = [t.lower().strip() for t in CLAUSE_OR_NUM_RE.findall(row_blob)]
            tokens = [t for t in dict.fromkeys(tokens) if len(t) >= 2]
            if tokens:
                hits = sum(1 for t in tokens if t in target_corpus or t in all_corpus)
                if hits >= 1:
                    grounded = True
            elif matched_file:
                # Qualitative rule citing an existing real file: check significant content words
                words = [w for w in re.findall(r"[a-z]{5,}", desc.lower()) if w not in ("shall", "should", "must", "where", "which", "their", "about", "under", "above")]
                if words and sum(1 for w in words[:8] if w in target_corpus) >= min(2, len(words)):
                    grounded = True

        if grounded and "generic_boilerplate" not in issues and "duplicate_description" not in issues:
            grounded_count += 1
        elif not grounded and all_corpus:
            issues.append("unverified_in_corpus")

        if issues:
            flagged_rows.append({"row": idx, "id": rid, "issues": issues, "source": src[:80], "desc": desc[:100]})

    total = len(rows)
    est_precision = round(grounded_count / float(total), 4) if total else 0.0
    return {
        "ok": True,
        "register_path": register_path,
        "total_rows": total,
        "indexed_corpus_files": len(ws_texts),
        "detected_columns": {"id": id_col, "description": desc_col, "source": src_col, "quote": quote_col},
        "grounded_rows": grounded_count,
        "file_matched_rows": file_matched_count,
        "estimated_precision": est_precision,
        "precision_risk": est_precision < 0.75,
        "duplicate_ids": dup_ids[:20],
        "duplicate_descriptions_count": len(dup_descs),
        "flagged_rows_count": len(flagged_rows),
        "flagged_rows": flagged_rows[:25],
    }
'''


def build_container_audit_script(register_path: str, workspace_root: str = ".") -> str:
  """Returns a self-contained Python script to run verbatim register QA in the task container."""
  return (
      _CORE_AUDIT_CODE
      + f"\nprint(json.dumps(run_register_audit({json.dumps(register_path)}, {json.dumps(workspace_root)}), indent=2, ensure_ascii=False))\n"
  )


def audit_register_local(register_path: str, workspace_root: str = ".") -> dict[str, Any]:
  """Runs the verbatim constraint-register auditor locally in-process (for testing)."""
  ns: dict[str, Any] = {}
  exec(_CORE_AUDIT_CODE, ns)
  return ns["run_register_audit"](register_path, workspace_root)
