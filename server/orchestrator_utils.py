"""Shared helpers for the top-level orchestrator: snapshots, preflight,
failure signatures, plan adaptation and JSON extraction."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional

from .routes.swarm import _python_cmd

_SNAPSHOT_IGNORE_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".ruff_cache", "runs", "release", "dist", "build", "site-packages",
    # Game/Unreal build artifacts (matched case-insensitively below).
    "intermediate", "saved", "deriveddatacache", "binaries", "stagedbuilds",
    "logs",
}
_SNAPSHOT_IGNORE_LOWER = {d.lower() for d in _SNAPSHOT_IGNORE_DIRS}

# Snapshots only need source/text files: copying 20 GB of Unreal Content and
# 32 GB of Dist archives before every attempt would wedge the orchestrator.
_SNAPSHOT_TEXT_SUFFIXES = {
    ".py", ".pyw", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hh", ".cs",
    ".ini", ".json", ".jsonl", ".md", ".txt", ".uproject", ".uplugin",
    ".csproj", ".sln", ".bat", ".cmd", ".ps1", ".sh", ".yaml", ".yml",
    ".toml", ".cfg", ".conf", ".xml", ".spec", ".html", ".htm", ".css",
    ".scss", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".sql", ".rst",
    ".csv",
}
_SNAPSHOT_TEXT_NAMES = {".gitignore", ".gitattributes", "makefile",
                        "dockerfile", "requirements.txt"}


def _data_dir() -> Path:
    from . import orchestrator
    return orchestrator.DATA_DIR

def _error_signature(text: str) -> str:
    norm = re.sub(r"\d+", "#", " ".join(str(text or "").lower().split()))
    return norm[:220]

def _run_made_changes(row: Optional[dict]) -> bool:
    """True when the child run wrote any file (evidence of forward progress)."""
    if not row:
        return True
    for line in str(row.get("events") or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "file_written":
            return True
        if ev.get("type") in ("result", "run_end"):
            fw = ev.get("files_written")
            if isinstance(fw, list) and fw:
                return True
    return False

def _run_used_mock(row: Optional[dict]) -> bool:
    """True when a child run's event stream shows offline mock mode."""
    events = str((row or {}).get("events") or "")
    return ("FakeLLMClient" in events or "offline mock mode" in events
            or "Mock mode enabled" in events)


def _escalate_config(holder: dict, profiles: list[dict]) -> str:
    """Rotate coder models or switch to the heavy-coding profile."""
    coders = [c for c in (holder.get("coder_models") or []) if c]
    if len(coders) > 1:
        rotated = coders[1:] + coders[:1]
        holder["coder_models"] = rotated
        if isinstance(holder.get("agent_models"), dict):
            holder["agent_models"] = {**holder["agent_models"],
                                      "coder": rotated[0]}
        return f"rotated coder model to {rotated[0]}"
    current = holder.get("profile_id")
    heavy = next((p for p in profiles if p["id"] == "heavy-coding"), None)
    if heavy and current != "heavy-coding":
        holder["profile_id"] = "heavy-coding"
        holder["agent_models"] = dict(heavy.get("agent_models") or {})
        holder["coder_models"] = list(heavy.get("coder_models") or [])
        return "switched profile to heavy-coding"
    return ""

def _ignore_snapshot(dirpath: str, names: list[str]) -> set[str]:
    return {n for n in names
            if n.lower() in _SNAPSHOT_IGNORE_LOWER
            or n.lower().startswith("runs-")}

def _iter_workspace_files(root: Path) -> list[Path]:
    out: list[Path] = []
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d.lower() not in _SNAPSHOT_IGNORE_LOWER
                       and not d.lower().startswith("runs-")]
        for fn in filenames:
            p = Path(dirpath) / fn
            if (p.suffix.lower() not in _SNAPSHOT_TEXT_SUFFIXES
                    and p.name.lower() not in _SNAPSHOT_TEXT_NAMES):
                continue
            try:
                if p.stat().st_size > 5_000_000:
                    continue
            except OSError:
                continue
            out.append(p.relative_to(root))
            if len(out) >= 4000:
                return out
    return out

def _snapshot_workspace(workspace: str, session_id: str, task_id: str,
                        attempt: int) -> Optional[Path]:
    root = Path(workspace)
    if not root.is_dir():
        return None
    dest = (Path(_data_dir()) / "workspace_snapshots" / session_id
            / f"{task_id}-attempt{attempt}")
    try:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        for rel in _iter_workspace_files(root):
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / rel, target)
        return dest
    except OSError:
        return None

def _workspace_diff(snapshot: Path, workspace: str, session_id: str,
                    task_id: str, attempt: int) -> dict:
    root = Path(workspace)

    def hashes(base: Path) -> dict[str, str]:
        out: dict[str, str] = {}
        for rel in _iter_workspace_files(base):
            try:
                out[str(rel).replace("\\", "/")] = hashlib.sha256(
                    (base / rel).read_bytes()).hexdigest()
            except OSError:
                continue
        return out

    before = hashes(snapshot)
    after = hashes(root)
    diff = {
        "added": sorted(k for k in after if k not in before),
        "modified": sorted(k for k in after
                           if k in before and after[k] != before[k]),
        "deleted": sorted(k for k in before if k not in after),
    }
    try:
        ddir = Path(_data_dir()) / "workspace_diffs" / session_id
        ddir.mkdir(parents=True, exist_ok=True)
        (ddir / f"{task_id}-attempt{attempt}.json").write_text(
            json.dumps(diff, indent=2), encoding="utf-8")
    except OSError:
        pass
    return diff

def _restore_workspace(snapshot: Path, workspace: str) -> None:
    root = Path(workspace)
    snap_files = set(_iter_workspace_files(snapshot))
    for rel in _iter_workspace_files(root):
        if rel not in snap_files:
            try:
                (root / rel).unlink()
            except OSError:
                pass
    for rel in snap_files:
        try:
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(snapshot / rel, target)
        except OSError:
            pass

def prune_workspace_artifacts(days: float = 30.0) -> dict:
    """Delete old workspace snapshots and diffs under the app data dir."""
    base = Path(_data_dir())
    cutoff = time.time() - max(0.0, float(days)) * 86400
    removed = {"snapshots": 0, "diffs": 0}
    for name, key in (("workspace_snapshots", "snapshots"),
                      ("workspace_diffs", "diffs")):
        root = base / name
        if not root.is_dir():
            continue
        for session_dir in list(root.iterdir()):
            if not session_dir.is_dir():
                continue
            for entry in list(session_dir.iterdir()):
                try:
                    if entry.stat().st_mtime >= cutoff:
                        continue
                    if entry.is_dir():
                        shutil.rmtree(entry, ignore_errors=True)
                    else:
                        entry.unlink()
                    removed[key] += 1
                except OSError:
                    pass
            try:
                if not any(session_dir.iterdir()):
                    session_dir.rmdir()
            except OSError:
                pass
    return removed


def _run_tool(cmd: list[str], timeout: float = 30.0) -> bool:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout)
        return res.returncode == 0
    except Exception:
        return False

def preflight_project(workspace: str, goal: str = "") -> dict:
    """Check/install essential project tools; fail fast with a clear report."""
    root = Path(workspace)
    checks: list[dict] = []
    installed: list[str] = []
    missing: list[str] = []
    if not root.is_dir():
        return {"ok": True, "checks": checks, "installed": installed,
                "missing": missing, "report": ""}
    py_files = 0
    for p in root.rglob("*.py"):
        rel = str(p.relative_to(root)).replace("\\", "/").lower()
        if any(x in rel for x in ("node_modules/", ".venv/", "runs/",
                                  "__pycache__/")):
            continue
        py_files += 1
        if py_files >= 1:
            break
    if py_files:
        py = _python_cmd()
        ok = _run_tool([*py, "-m", "pytest", "--version"], 20)
        if not ok:
            if _run_tool([*py, "-m", "pip", "install", "pytest"], 180):
                installed.append("pytest")
                ok = _run_tool([*py, "-m", "pytest", "--version"], 20)
        if ok:
            checks.append({"name": "pytest", "ok": True, "detail": "available"})
        else:
            missing.append("pytest (Python test runner)")
            checks.append({"name": "pytest", "ok": False,
                           "detail": "missing and could not be installed"})
        has_pyinstaller = _run_tool([*py, "-m", "PyInstaller", "--version"], 20)
        checks.append({"name": "pyinstaller", "ok": has_pyinstaller,
                       "detail": "available" if has_pyinstaller
                       else "not installed (build stage will install it)"})
    if (root / "package.json").is_file():
        for tool in ("node", "npm"):
            found = shutil.which(tool)
            if found:
                checks.append({"name": tool, "ok": True, "detail": found})
            else:
                missing.append(tool)
                checks.append({"name": tool, "ok": False,
                               "detail": "not found on PATH"})
    report = "; ".join(f"{c['name']}: {c['detail']}" for c in checks)
    return {"ok": not missing, "checks": checks, "installed": installed,
            "missing": missing, "report": report}

def _audit_findings_from_error(summary: str) -> list[str]:
    """Extract concrete findings from an audit/held-out failure summary.

    Never return the auditor's prose summary ("The run is done as all
    acceptance criteria...") as a finding: the summary is often truncated
    before the bracketed findings and using it produced nonsense follow-up
    tasks like "Fix audit finding: The run is done...".
    """
    text = str(summary or "")
    if "Audit failed" not in text and "Held-out acceptance tests failed" not in text:
        return []
    heldout_detail = ""
    if "Held-out acceptance tests failed" in text:
        m = re.search(r"(?:FAIL|ERROR):\s*(test_[A-Za-z0-9_]+)", text)
        if m:
            heldout_detail = f" ({m.group(1)})"
        else:
            m2 = re.search(
                r"(?:AttributeError|AssertionError|TypeError|NameError|"
                r"ModuleNotFoundError|ImportError|SystemExit):[^\n]{0,160}",
                text)
            if m2:
                heldout_detail = f" ({m2.group(0).strip()[:160]})"
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    ranked: list[tuple[int, str]] = []
    for sev, part in re.findall(
            r"\[(low|medium|high|critical)\]\s*([^;\n]+)", text):
        item = part.strip()
        if not item:
            continue
        if "held-out acceptance tests failed" in item.lower():
            item = "Held-out acceptance tests failed" + heldout_detail
        if any(item.lower() == existing.lower() for _, existing in ranked):
            continue
        ranked.append((rank.get(sev, 4), item[:400]))
    ranked.sort(key=lambda pair: pair[0])
    findings = [item for _, item in ranked]
    if ("Held-out acceptance tests failed" in text
            and not any("held-out acceptance tests failed" in f.lower()
                        for f in findings)):
        findings.insert(0, "Held-out acceptance tests failed" + heldout_detail)
    if not findings:
        if "Held-out acceptance tests failed" in text:
            findings = ["Held-out acceptance tests failed" + heldout_detail]
        else:
            findings = ["Audit rejected the run; resolve the auditor "
                        "findings and re-verify the acceptance criteria"]
    return findings[:2]

def _adapt_plan_after_audit(plan: dict, task: dict,
                            summary: str) -> list[str]:
    """Turn audit findings into follow-up tasks in the plan graph."""
    findings = _audit_findings_from_error(summary)
    if not findings:
        return []
    tasks = plan.get("tasks") or []
    depth = int(task.get("followup_depth") or 0)
    if (len(tasks) >= 12 or int(task.get("followups_created") or 0) >= 2
            or depth >= 2):
        return []
    existing_ids = {str(t.get("id")) for t in tasks}
    new_tasks: list[dict] = []
    for finding in findings[:2]:
        n = 1
        while f"{task['id']}f{n}" in existing_ids:
            n += 1
        fid = f"{task['id']}f{n}"
        existing_ids.add(fid)
        new_tasks.append({
            "id": fid,
            "title": f"Fix audit finding: {finding[:60]}",
            "workspace": task.get("workspace") or plan.get("workspace"),
            "profile_id": task.get("profile_id") or plan.get("profile_id") or "forge",
            "task": (
                f"Fix this audit finding from the previous attempt in this project: {finding}\n"
                f"Original task: {task.get('original_task') or task.get('task') or ''}\n"
                "Make the required behaviour work, keep all tests passing, and "
                "add a regression test for the missing behaviour."),
            "original_task": finding,
            "depends_on": [task["id"]],
            "status": "pending", "run_id": None, "attempts": 0, "error": "",
            "agent_models": dict(task.get("agent_models") or {}),
            "coder_models": list(task.get("coder_models") or []),
            "agents": list(task.get("agents") or []),
            "followup_depth": depth + 1,
        })
    if not new_tasks:
        return []
    new_ids = [t["id"] for t in new_tasks]
    tasks.extend(new_tasks)
    new_id_set = set(new_ids)
    for other in tasks:
        if other.get("id") in new_id_set:
            continue
        deps = other.get("depends_on") or []
        if task["id"] in deps:
            for fid in new_ids:
                if fid not in deps:
                    deps.append(fid)
            other["depends_on"] = deps
    task["status"] = "success"
    task["run_id"] = None
    task["error"] = f"followed up by {', '.join(new_ids)}: {summary[:300]}"
    task["followups_created"] = int(task.get("followups_created") or 0) + len(new_tasks)
    return new_ids

def _extract_json(text: str):
    """Pull the first JSON object out of an LLM reply (code fences allowed)."""
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except (TypeError, ValueError):
        return None
