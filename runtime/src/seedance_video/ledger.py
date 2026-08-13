from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .models import PreparedBatch, TaskRecord
from .utils import atomic_write_json, safe_child


class ProjectStore:
    def __init__(self, work_root: Path, project_id: str) -> None:
        self.work_root = work_root.resolve()
        self.root = safe_child(self.work_root, "projects", project_id)
        for name in ("approvals", "requests", "tasks", "videos", "last-frames", "context-ir", "proxies", "final"):
            safe_child(self.root, name).mkdir(parents=True, exist_ok=True)

    @contextmanager
    def lock(self) -> Iterator[None]:
        lock_path = self.root / ".runtime.lock"
        if not lock_path.exists() or lock_path.stat().st_size == 0:
            lock_path.write_bytes(b"0")
        with lock_path.open("r+b") as handle:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def write_manifest_snapshot(self, value: dict[str, Any]) -> None:
        atomic_write_json(self.root / "project-manifest.snapshot.json", value)

    def save_approval(self, approval: PreparedBatch) -> Path:
        path = safe_child(self.root, "approvals", f"{approval.approval_id}.json")
        atomic_write_json(path, approval.model_dump(mode="json"))
        return path

    def load_approval(self, approval_id: str) -> PreparedBatch:
        path = safe_child(self.root, "approvals", f"{approval_id}.json")
        return PreparedBatch.model_validate_json(path.read_text(encoding="utf-8"))

    def save_task(self, task: TaskRecord) -> None:
        atomic_write_json(
            safe_child(self.root, "tasks", f"{task.run_id}.json"), task.model_dump(mode="json")
        )
        self._rewrite_generation_runs()

    def load_tasks(self) -> list[TaskRecord]:
        records: list[TaskRecord] = []
        for path in sorted((self.root / "tasks").glob("*.json")):
            records.append(TaskRecord.model_validate_json(path.read_text(encoding="utf-8")))
        return records

    def task_for_id(self, task_id: str) -> TaskRecord | None:
        for task in self.load_tasks():
            if task.task_id == task_id:
                return task
        return None

    def _rewrite_generation_runs(self) -> None:
        lines = []
        for task in self.load_tasks():
            record = {
                "run_id": task.run_id,
                "project_id": task.project_id,
                "clip_id": task.clip_id,
                "surface": task.provider,
                "provider": task.provider,
                "model": task.model,
                "operation": task.operation,
                "provider_task_id": task.task_id,
                "request_hash": task.request_hash,
                "prompt_version": task.prompt_version,
                "input_mode": task.input_mode,
                "reference_tags": task.reference_tags,
                "prompt": task.prompt,
                "result_status": _generation_status(task.status),
                "runtime_status": task.status,
                "price_snapshot": task.price_snapshot,
                "estimated_cost_rmb": str(task.estimated_cost_rmb),
                "actual_cost_rmb": str(task.actual_cost_rmb) if task.actual_cost_rmb is not None else None,
                "error": task.error,
                "artifact_sha256": task.artifact_sha256,
                "is_synthetic_fixture": False,
            }
            lines.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        target = self.root / "generation-runs.jsonl"
        temp = self.root / f".generation-runs.{uuid.uuid4().hex}.tmp"
        temp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        os.replace(temp, target)


def _generation_status(status: str) -> str:
    if status in {"succeeded", "downloaded", "finalized"}:
        return "generated"
    if status in {"queued", "running", "submitted", "submission_unknown"}:
        return "submitted"
    return "rejected"
