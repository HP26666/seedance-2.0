from __future__ import annotations

import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from .errors import VideoRuntimeError
from .ledger import ProjectStore
from .models import TakeReview
from .utils import atomic_write_json, now_iso, sha256_file, sha256_value


ACCEPTED_VERDICTS = {"accept": "accepted", "accept_with_deviation": "accepted_with_deviation"}


def record_review(
    store: ProjectStore,
    take_id: str,
    verdict: str,
    reason: str = "",
    observed_start_state: dict[str, Any] | None = None,
    observed_end_state: dict[str, Any] | None = None,
    accepted_deviations: list[str] | None = None,
) -> dict[str, Any]:
    task = store.task_for_take(take_id)
    if task is None:
        raise VideoRuntimeError(f"Take {take_id} is not recorded in project {store.project_id}")
    if not task.artifact_path or not Path(task.artifact_path).is_file():
        raise VideoRuntimeError(f"Take {take_id} has no downloaded artifact to review")
    if verdict not in {"accept", "accept_with_deviation", "repair", "reject"}:
        raise VideoRuntimeError(f"Unsupported review verdict: {verdict}")
    deviations = accepted_deviations or []
    if verdict == "reject" and deviations:
        raise VideoRuntimeError("Rejected take cannot contain accepted deviations")
    selections = store.load_selections()
    previous = selections.get(task.clip_id)
    review = TakeReview(
        review_id=uuid.uuid4().hex,
        project_id=task.project_id,
        clip_id=task.clip_id,
        take_id=take_id,
        verdict=verdict,
        reason=reason,
        observed_start_state=observed_start_state or {},
        observed_end_state=observed_end_state or {},
        accepted_deviations=deviations,
        created_at=now_iso(),
        supersedes_take_id=previous if verdict in ACCEPTED_VERDICTS and previous != take_id else None,
    )
    task.review_status = ACCEPTED_VERDICTS.get(verdict, verdict)  # type: ignore[assignment]
    store.save_task(task)
    store.save_review(review)
    if verdict in ACCEPTED_VERDICTS:
        selections[task.clip_id] = take_id
        store.save_selections(selections)
    return {
        "review": review.model_dump(mode="json"),
        "current_accepted_take_id": selections.get(task.clip_id),
    }


def review_history(store: ProjectStore, clip_id: str | None = None) -> dict[str, Any]:
    reviews = store.load_reviews()
    if clip_id:
        reviews = [item for item in reviews if item.clip_id == clip_id]
    return {
        "project_id": store.project_id,
        "current_selections": store.load_selections(),
        "reviews": [item.model_dump(mode="json") for item in reviews],
    }


def build_package(store: ProjectStore, expected_clip_ids: list[str], sync_summary: bool = False) -> dict[str, Any]:
    selections = store.load_selections()
    missing = [clip_id for clip_id in expected_clip_ids if clip_id not in selections]
    if missing:
        raise VideoRuntimeError(
            "Cannot build package; clips have no accepted take: " + ", ".join(missing)
        )
    tasks = {task.take_id or task.run_id: task for task in store.load_tasks()}
    selected = []
    for clip_id in expected_clip_ids:
        take_id = selections[clip_id]
        task = tasks.get(take_id)
        if task is None or task.review_status not in {"accepted", "accepted_with_deviation"}:
            raise VideoRuntimeError(f"Selected take is not accepted: {clip_id}/{take_id}")
        if not task.artifact_path or not Path(task.artifact_path).is_file():
            raise VideoRuntimeError(f"Selected take artifact is missing: {clip_id}/{take_id}")
        selected.append(task)
    package_id = sha256_value(
        [{"clip_id": task.clip_id, "take_id": task.take_id, "sha256": task.artifact_sha256} for task in selected]
    )[:16]
    package_root = store.package_root / f"package-{package_id}"
    package_root.mkdir(parents=True, exist_ok=True)
    assets: list[dict[str, Any]] = []
    for task in selected:
        source = Path(task.artifact_path or "")
        filename = f"{_safe_name(task.clip_id)}__{task.provider}__{task.take_id or task.run_id}{source.suffix.lower()}"
        destination = package_root / filename
        _copy_idempotent(source, destination)
        assets.append(
            {
                "clip_id": task.clip_id,
                "take_id": task.take_id or task.run_id,
                "provider": task.provider,
                "model": task.model,
                "source": str(source),
                "path": str(destination),
                "sha256": sha256_file(destination),
                "size_bytes": destination.stat().st_size,
            }
        )
    index = {
        "package_id": package_id,
        "project_id": store.project_id,
        "created_at": now_iso(),
        "assets": assets,
    }
    atomic_write_json(package_root / "package-index.json", index)
    summary = sync_package_to_summary(store, index) if sync_summary else None
    return {"package_root": str(package_root), "index": index, "summary": summary}


def sync_package_to_summary(store: ProjectStore, package_index: dict[str, Any]) -> dict[str, Any]:
    if store.delivery_root is None:
        raise VideoRuntimeError("Project has no delivery_root; cannot sync accepted videos")
    store.delivery_root.mkdir(parents=True, exist_ok=True)
    copied: list[dict[str, str]] = []
    for asset in package_index["assets"]:
        source = Path(asset["path"])
        prefix = "__".join(
            [
                store.project_date or "undated",
                _safe_name(store.project_name or store.project_id),
                _safe_name(asset["clip_id"]),
                _safe_name(asset["take_id"]),
            ]
        )
        destination = store.delivery_root / f"{prefix}{source.suffix.lower()}"
        _copy_idempotent(source, destination)
        copied.append({"source": str(source), "destination": str(destination)})
    summary_index = store.delivery_root / ".seedance-summary-index.json"
    existing: dict[str, Any] = {"projects": {}}
    if summary_index.exists():
        existing = json.loads(summary_index.read_text(encoding="utf-8"))
    existing.setdefault("projects", {})[store.project_id] = {
        "updated_at": now_iso(),
        "project_root": str(store.project_root) if store.project_root else None,
        "package_id": package_index["package_id"],
        "files": copied,
    }
    atomic_write_json(summary_index, existing)
    return {"delivery_root": str(store.delivery_root), "files": copied}


def verify_package(package_root: Path) -> dict[str, Any]:
    index_path = package_root / "package-index.json"
    if not index_path.is_file():
        raise VideoRuntimeError(f"Package index is missing: {index_path}")
    index = json.loads(index_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    for asset in index.get("assets", []):
        path = Path(asset["path"])
        if not path.is_file():
            errors.append(f"missing: {path}")
        elif sha256_file(path) != asset["sha256"]:
            errors.append(f"hash mismatch: {path}")
    return {"valid": not errors, "errors": errors, "package_id": index.get("package_id")}


def _copy_idempotent(source: Path, destination: Path) -> None:
    if destination.exists():
        if sha256_file(source) == sha256_file(destination):
            return
        raise VideoRuntimeError(f"Refusing to overwrite different file: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _safe_name(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", value).strip().rstrip(".") or "unnamed"
