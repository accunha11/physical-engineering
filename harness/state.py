"""Externalized verified state, constraint register, and checkpointed promotion.

Implements Pillar 1 (Externalized Constraint Register & Artifact Ledger) and
Pillar 6 (Checkpointed Artifact Promotion) inside the serve container's
writable `/tmp` directory so zero scratch files leak into task deliverables.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import pathlib
import shutil
import time
from typing import Any

import taskbridge

# Cap total /tmp checkpoint storage per session well below the 1 GB /tmp limit.
MAX_CHECKPOINT_BYTES = 250 * 1024 * 1024
MAX_SINGLE_CHECKPOINT_BYTES = 50 * 1024 * 1024

VALID_CATEGORIES = frozenset({
    "hard_constraint",
    "soft_constraint",
    "optimization_objective",
})
VALID_STATUSES = frozenset({"pending", "failed", "audited_pass"})


@dataclasses.dataclass
class ConstraintItem:
  """Single engineering requirement tracked outside model context."""

  id: str
  category: str  # hard_constraint | soft_constraint | optimization_objective
  description: str
  source_citation: str = ""
  deliverable_path: str = ""
  verification_method: str = ""
  status: str = "pending"  # pending | failed | audited_pass
  last_audit_evidence: str = ""
  failure_coordinates: str = ""

  def to_dict(self) -> dict[str, Any]:
    return dataclasses.asdict(self)

  @classmethod
  def from_dict(cls, data: dict[str, Any]) -> ConstraintItem:
    cat = str(data.get("category") or "hard_constraint").strip().lower()
    if cat not in VALID_CATEGORIES:
      cat = "hard_constraint"
    status = str(data.get("status") or "pending").strip().lower()
    if status not in VALID_STATUSES:
      status = "pending"
    return cls(
        id=str(data.get("id") or "C000"),
        category=cat,
        description=str(data.get("description") or "").strip(),
        source_citation=str(data.get("source_citation") or "").strip(),
        deliverable_path=str(data.get("deliverable_path") or "").strip(),
        verification_method=str(data.get("verification_method") or "").strip(),
        status=status,
        last_audit_evidence=str(data.get("last_audit_evidence") or "").strip(),
        failure_coordinates=str(data.get("failure_coordinates") or "").strip(),
    )


@dataclasses.dataclass
class ArtifactRecord:
  """Metadata and checkpoint status for a declared deliverable file."""

  path: str
  expected_format: str = ""
  exists: bool = False
  size_bytes: int = 0
  sha256: str = ""
  audit_status: str = "pending"  # pending | failed | audited_pass
  checkpoint_relpath: str = ""

  def to_dict(self) -> dict[str, Any]:
    return dataclasses.asdict(self)


class ExternalState:
  """Persistent JSON state & verified-artifact store in serve-container `/tmp`."""

  def __init__(self, session_id: str, base_dir: pathlib.Path | None = None):
    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[:48]
    root = (base_dir or pathlib.Path("/tmp")) / f"ple_state_{safe_id}_{int(time.time())}"
    self.root = root
    self.checkpoint_dir = root / "best_verified"
    self.scratch_dir = root / "scratch"
    self.root.mkdir(parents=True, exist_ok=True)
    self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
    self.scratch_dir.mkdir(parents=True, exist_ok=True)

    self.regime: str = "hybrid"  # programmatic-optimization | rubric-deliverable | hybrid
    self.regime_rationale: str = ""
    self.constraints: dict[str, ConstraintItem] = {}
    self.artifacts: dict[str, ArtifactRecord] = {}
    self.audit_history: list[dict[str, Any]] = []
    self.subtask_history: list[dict[str, Any]] = []
    self.best_verified_round: int = 0
    self.best_objective_cost: float | None = None
    self.best_final_summary: str = ""
    self.checkpoint_manifest: dict[str, dict[str, Any]] = {}
    self.initial_output_hashes: dict[str, str] = {}
    self.save()

  def cleanup(self) -> None:
    """Removes all temporary state and checkpoints from `/tmp`."""
    shutil.rmtree(self.root, ignore_errors=True)

  def save(self) -> None:
    """Atomically persists `constraint_register.json` to `/tmp`."""
    payload = {
        "regime": self.regime,
        "regime_rationale": self.regime_rationale,
        "best_verified_round": self.best_verified_round,
        "best_objective_cost": self.best_objective_cost,
        "constraints": [c.to_dict() for c in self.constraints.values()],
        "artifacts": [a.to_dict() for a in self.artifacts.values()],
        "audit_history": self.audit_history[-12:],
        "subtask_history": self.subtask_history[-16:],
        "checkpoint_manifest": self.checkpoint_manifest,
    }
    tmp = self.root / "constraint_register.json.tmp"
    target = self.root / "constraint_register.json"
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(target)

  def register_constraints(self, items: list[dict[str, Any]]) -> int:
    """Registers or updates constraint definitions (never promotes to audited_pass)."""
    added = 0
    for raw in items:
      if not isinstance(raw, dict):
        continue
      cid = str(raw.get("id") or f"C{len(self.constraints) + 1:03d}").strip()
      existing = self.constraints.get(cid)
      item = ConstraintItem.from_dict({**raw, "id": cid})
      # Only the Blind Auditor may promote status to audited_pass.
      item.status = existing.status if existing else "pending"
      if existing:
        item.last_audit_evidence = existing.last_audit_evidence
        item.failure_coordinates = existing.failure_coordinates
      self.constraints[cid] = item
      added += 1
    self.save()
    return added

  def register_artifacts(self, specs: list[dict[str, Any]]) -> None:
    """Registers expected deliverable paths from the task brief / Manager."""
    for raw in specs:
      if not isinstance(raw, dict):
        continue
      raw_path = str(raw.get("path") or "").strip()
      if not raw_path:
        continue
      # Strip parenthetical prose annotations e.g. "calc_book.xlsx (inside submission.zip)"
      note = ""
      if " (" in raw_path and raw_path.endswith(")"):
        base_part, note_part = raw_path.split(" (", 1)
        path = base_part.strip()
        note = note_part[:-1].strip()
      else:
        path = raw_path
      # Reject obvious prose sentences that are not file paths
      if not path or len(path) > 260 or "\n" in path or "  " in path:
        continue
      fmt = str(raw.get("expected_format") or "").strip()
      if note and note.lower() not in fmt.lower():
        fmt = f"{fmt} ({note})".strip() if fmt else note
      if path not in self.artifacts:
        self.artifacts[path] = ArtifactRecord(
            path=path,
            expected_format=fmt,
        )
      elif fmt:
        self.artifacts[path].expected_format = fmt
    self.save()

  def apply_audit_report(
      self,
      round_num: int,
      report: dict[str, Any],
  ) -> dict[str, Any]:
    """Applies a Blind Read-Only Auditor report — sole authority for status updates."""
    verdicts = report.get("constraint_verdicts") or []
    passed_count, failed_count = 0, 0
    for v in verdicts:
      if not isinstance(v, dict):
        continue
      cid = str(v.get("id") or "").strip()
      status = str(v.get("status") or "failed").strip().lower()
      if status not in VALID_STATUSES:
        status = "failed"
      if cid not in self.constraints:
        # Auditor discovered an additional implicit requirement from corpus!
        self.constraints[cid] = ConstraintItem(
            id=cid,
            category=str(v.get("category") or "hard_constraint"),
            description=str(v.get("description") or "Auditor-identified requirement"),
            source_citation=str(v.get("source_citation") or ""),
            deliverable_path=str(v.get("deliverable_path") or ""),
        )
      item = self.constraints[cid]
      item.status = status
      item.last_audit_evidence = str(v.get("evidence") or "")[:800]
      item.failure_coordinates = str(v.get("failure_coordinates") or "")[:500]
      if status == "audited_pass":
        passed_count += 1
      elif status == "failed":
        failed_count += 1

    for a in report.get("artifact_checks") or []:
      if not isinstance(a, dict):
        continue
      path = str(a.get("path") or "").strip()
      if not path:
        continue
      # Never pollute registered deliverable ledger with input project/ files or
      # internal OOXML fragments (e.g. word/document.xml, docProps/...).
      if path not in self.artifacts:
        if not path.startswith("/") or any(
            seg in path.lower()
            for seg in ("/project/", "/library/", "docprops/", "word/", "xl/")
        ):
          continue
      rec = self.artifacts.setdefault(path, ArtifactRecord(path=path))
      rec.exists = bool(a.get("exists", rec.exists))
      rec.audit_status = str(a.get("status") or "failed").strip().lower()
      if rec.audit_status not in VALID_STATUSES:
        rec.audit_status = "failed"

    summary_entry = {
        "round": round_num,
        "overall_pass": bool(report.get("overall_pass", False)),
        "passed": passed_count,
        "failed": failed_count,
        "objective_cost": report.get("objective_cost"),
        "pe_rubric_gates": report.get("pe_rubric_gates") or {},
        "critical_gaps": (report.get("critical_gaps") or [])[:15],
        "summary": str(report.get("summary") or "")[:1200],
    }
    self.audit_history.append(summary_entry)
    self.save()
    return summary_entry

  def unmet_hard_constraints(self) -> list[ConstraintItem]:
    """Returns all hard_constraint items not yet marked `audited_pass`."""
    return [
        c
        for c in self.constraints.values()
        if c.category == "hard_constraint" and c.status != "audited_pass"
    ]

  def failed_or_pending_artifacts(self) -> list[ArtifactRecord]:
    """Returns registered deliverable artifacts not yet verified."""
    return [
        a for a in self.artifacts.values() if a.audit_status != "audited_pass"
    ]

  def all_hard_gates_cleared(self) -> bool:
    """True iff at least one constraint/artifact exists and every hard gate passed."""
    if not self.constraints and not self.artifacts:
      return False
    return not self.unmet_hard_constraints() and not self.failed_or_pending_artifacts()

  async def promote_verified_checkpoints(
      self,
      session: taskbridge.Session,
      round_num: int,
      objective_cost: float | None = None,
      final_summary: str = "",
      extra_paths: list[str] | None = None,
  ) -> list[str]:
    """Backs up Auditor-verified deliverables from task container into `/tmp/best_verified/`."""
    paths = list(dict.fromkeys([*self.artifacts.keys(), *(extra_paths or [])]))
    if not paths:
      return []

    stage_dir = self.root / f"stage_r{round_num}"
    shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged_manifest: dict[str, dict[str, Any]] = {}
    total_bytes = 0

    for container_path in paths:
      try:
        raw = await session.read_file(container_path)
      except (taskbridge.TaskError, OSError):
        continue
      if len(raw) > MAX_SINGLE_CHECKPOINT_BYTES:
        continue
      if total_bytes + len(raw) > MAX_CHECKPOINT_BYTES:
        continue
      digest = hashlib.sha256(raw).hexdigest()
      rel = f"file_{len(staged_manifest):03d}_{digest[:12]}.bin"
      (stage_dir / rel).write_bytes(raw)
      total_bytes += len(raw)
      staged_manifest[container_path] = {
          "relpath": rel,
          "size": len(raw),
          "sha256": digest,
      }
      if container_path in self.artifacts:
        rec = self.artifacts[container_path]
        rec.exists = True
        rec.size_bytes = len(raw)
        rec.sha256 = digest
        rec.checkpoint_relpath = rel

    if not staged_manifest:
      shutil.rmtree(stage_dir, ignore_errors=True)
      return []

    # Atomically swap staged checkpoints into best_verified/
    old_dir = self.root / "best_verified_old"
    shutil.rmtree(old_dir, ignore_errors=True)
    if self.checkpoint_dir.exists():
      self.checkpoint_dir.replace(old_dir)
    stage_dir.replace(self.checkpoint_dir)
    shutil.rmtree(old_dir, ignore_errors=True)

    self.checkpoint_manifest = staged_manifest
    self.best_verified_round = round_num
    if objective_cost is not None:
      self.best_objective_cost = objective_cost
    if final_summary and (
        not self.best_final_summary
        or objective_cost is not None
        or len(final_summary) >= int(len(self.best_final_summary) * 0.65)
    ):
      self.best_final_summary = final_summary
    self.save()
    return list(staged_manifest.keys())

  async def restore_best_checkpoints(self, session: taskbridge.Session) -> list[str]:
    """Restores the last Auditor-verified deliverable set into the task container."""
    restored: list[str] = []
    for container_path, meta in self.checkpoint_manifest.items():
      local_file = self.checkpoint_dir / meta["relpath"]
      if not local_file.exists():
        continue
      try:
        data = local_file.read_bytes()
        await session.write_file(container_path, data)
        restored.append(container_path)
      except (taskbridge.TaskError, OSError):
        continue
    return restored

  def compact_summary(self) -> str:
    """Renders a compact, bounded state summary for the Manager (zero raw tool dumps)."""
    hard = [c for c in self.constraints.values() if c.category == "hard_constraint"]
    soft = [c for c in self.constraints.values() if c.category == "soft_constraint"]
    obj = [c for c in self.constraints.values() if c.category == "optimization_objective"]
    hard_pass = sum(c.status == "audited_pass" for c in hard)
    lines = [
        f"Regime: {self.regime} ({self.regime_rationale})",
        f"Hard constraints: {hard_pass}/{len(hard)} audited_pass | "
        f"Soft: {sum(c.status == 'audited_pass' for c in soft)}/{len(soft)} | "
        f"Objectives: {len(obj)}",
        f"Best verified checkpoint: round {self.best_verified_round} "
        f"(cost={self.best_objective_cost}, files={len(self.checkpoint_manifest)})",
        "",
        "### Constraints",
    ]
    for c in self.constraints.values():
      tag = f"[{c.status.upper()}][{c.category}]"
      extra = f" | FAIL_AT: {c.failure_coordinates}" if c.failure_coordinates and c.status != "audited_pass" else ""
      cite = f" (src: {c.source_citation})" if c.source_citation else ""
      lines.append(f"- {c.id} {tag}: {c.description}{cite}{extra}")

    if self.artifacts:
      lines.append("\n### Registered Deliverables")
      for a in self.artifacts.values():
        lines.append(
            f"- {a.path} ({a.expected_format or 'file'}) -> status={a.audit_status}, "
            f"exists={a.exists}, bytes={a.size_bytes}"
        )

    if self.audit_history:
      last = self.audit_history[-1]
      lines.append(f"\n### Latest Audit Report (Round {last['round']})")
      lines.append(f"Overall pass: {last['overall_pass']} | Cost: {last['objective_cost']}")
      if last.get("pe_rubric_gates"):
        lines.append(f"PE Gates: {json.dumps(last['pe_rubric_gates'])}")
      if last.get("critical_gaps"):
        lines.append("Critical gaps:")
        for gap in last["critical_gaps"]:
          lines.append(f"  - {gap}")
      if last.get("summary"):
        lines.append(f"Summary: {last['summary']}")

    return "\n".join(lines)
