from __future__ import annotations

import json
import os
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from .errors import ManifestError, PricingError, SubmissionUnknownError, VideoRuntimeError
from .auth import auth_status
from .ffmpeg import extract_last_frame
from .ledger import ProjectStore
from .manifest import load_project, resolve_project
from .models import CostLine, PreparedBatch, ResolvedShot, TaskRecord
from .pricing import PriceCatalog
from .providers import (
    ArkProvider,
    DreaminaProvider,
    KlingProvider,
    MiniMaxProvider,
    ViduProvider,
    WanxiangProvider,
)
from .reviews import build_package, record_review, review_history, verify_package
from .utils import atomic_write_json, now_iso, redact, sha256_file, sha256_value
from .workspace import default_ai_video_root, ensure_project_structure, project_root_for_manifest


TERMINAL = {"succeeded", "failed", "cancelled", "downloaded", "finalized"}
PROVIDER_NAMES = ("ark", "minimax", "wanxiang", "vidu", "kling", "dreamina")


def default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def default_override_path() -> Path:
    base = Path(os.getenv("APPDATA") or Path.home() / ".config")
    return base / "seedance-video" / "pricing-overrides.json"


def _compact_snapshot(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _compact_snapshot(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_compact_snapshot(item) for item in value]
    if isinstance(value, str) and value.startswith("data:") and ";base64," in value:
        return {"data_uri_sha256": sha256_value(value), "encoded_bytes": len(value.encode("utf-8"))}
    return value


class VideoEngine:
    def __init__(
        self,
        work_root: Path | None = None,
        pricing_override: Path | None = None,
        providers: dict[str, Any] | None = None,
    ) -> None:
        self.work_root = (work_root or default_ai_video_root()).resolve()
        self.catalog = PriceCatalog(pricing_override or default_override_path())
        self.providers = providers if providers is not None else {
            "ark": ArkProvider(),
            "minimax": MiniMaxProvider(),
            "wanxiang": WanxiangProvider(),
            "vidu": ViduProvider(),
            "kling": KlingProvider(),
            "dreamina": DreaminaProvider(),
        }

    def capabilities(self, provider: str | None = None, model: str | None = None) -> dict[str, Any]:
        if provider is not None and provider not in self.providers:
            raise ManifestError(f"Unknown provider: {provider}")
        names = [provider] if provider else [name for name in PROVIDER_NAMES if name in self.providers]
        configured = auth_status()
        result: dict[str, Any] = {}
        for name in names:
            try:
                details = self.providers[name].capabilities(model if provider == name else None)
                result[name] = {
                    "status": "available" if configured.get(name, {}).get("configured") else "unconfigured",
                    "configured": bool(configured.get(name, {}).get("configured")),
                    "capabilities": details,
                }
            except Exception as exc:
                result[name] = {
                    "status": "unavailable",
                    "configured": bool(configured.get(name, {}).get("configured")),
                    "error": str(exc),
                }
        return result

    def _store_for_manifest(self, project: Any, manifest_path: Path) -> ProjectStore:
        project_root = project_root_for_manifest(project, manifest_path)
        if project_root:
            ensure_project_structure(project_root)
        delivery_root = None
        if project.delivery_root:
            delivery_root = (
                project.delivery_root
                if project.delivery_root.is_absolute()
                else manifest_path.parent / project.delivery_root
            ).resolve()
        return ProjectStore(
            self.work_root,
            project.project_id,
            project_root,
            delivery_root,
            project.project_date,
            project.project_name,
        )

    def _store_for_id(self, project_id: str) -> ProjectStore:
        return ProjectStore.locate(self.work_root, project_id)

    def validate_project(self, manifest_path: Path) -> dict[str, Any]:
        project = load_project(manifest_path)
        shots = resolve_project(project, manifest_path)
        store = self._store_for_manifest(project, manifest_path)
        snapshots = []
        for shot in shots:
            snapshots.append(_compact_snapshot(self.providers[shot.provider].request_snapshot(shot, store.root)))
        return {
            "valid": True,
            "project_id": project.project_id,
            "manifest_hash": sha256_value({"project": project.model_dump(mode="json"), "shots": [s.model_dump(mode="json") for s in shots], "input_hashes": self._input_hashes(shots)}),
            "input_hashes": self._input_hashes(shots),
            "shot_count": len(shots),
            "request_snapshots": redact(snapshots),
        }

    def _prepare_values(
        self, manifest_path: Path, clip_ids: list[str] | None = None
    ) -> tuple[Any, list[ResolvedShot], list[CostLine], str, Decimal, dict[str, str]]:
        project = load_project(manifest_path)
        shots = resolve_project(project, manifest_path)
        if clip_ids is not None:
            wanted = set(clip_ids)
            shots = [shot for shot in shots if shot.clip_id in wanted]
            missing = wanted.difference(shot.clip_id for shot in shots)
            if missing:
                raise ManifestError(f"Unknown clip IDs: {', '.join(sorted(missing))}")
        costs = [self.catalog.estimate(shot) for shot in shots]
        total = sum((line.amount_rmb for line in costs), Decimal("0"))
        if total > project.budget.max_cost_rmb:
            raise PricingError(
                f"Estimated cost {total} RMB exceeds project budget {project.budget.max_cost_rmb} RMB"
            )
        input_hashes = self._input_hashes(shots)
        manifest_hash = sha256_value(
            {"project": project.model_dump(mode="json"), "shots": [shot.model_dump(mode="json") for shot in shots], "input_hashes": input_hashes}
        )
        return project, shots, costs, manifest_hash, total, input_hashes

    def prepare_batch(self, manifest_path: Path, clip_ids: list[str] | None = None) -> PreparedBatch:
        project, shots, costs, manifest_hash, total, input_hashes = self._prepare_values(manifest_path, clip_ids)
        created_at = now_iso()
        approval_payload = {
            "project_id": project.project_id,
            "manifest_hash": manifest_hash,
            "pricing_hash": self.catalog.hash,
            "clip_ids": [shot.clip_id for shot in shots],
            "budget_rmb": str(project.budget.max_cost_rmb),
            "total_rmb": str(total),
            "input_hashes": input_hashes,
        }
        approval = PreparedBatch(
            approval_id=sha256_value(approval_payload),
            project_id=project.project_id,
            manifest_hash=manifest_hash,
            pricing_hash=self.catalog.hash,
            budget_rmb=project.budget.max_cost_rmb,
            total_estimated_cost_rmb=total,
            clip_ids=[shot.clip_id for shot in shots],
            input_hashes=input_hashes,
            shots=shots,
            costs=costs,
            created_at=created_at,
        )
        store = self._store_for_manifest(project, manifest_path)
        store.write_manifest_snapshot(project.model_dump(mode="json"))
        store.save_approval(approval)
        atomic_write_json(store.root / "cost-report.json", approval.model_dump(mode="json"))
        return approval

    def submit_batch(self, manifest_path: Path, approval_id: str) -> dict[str, Any]:
        project = load_project(manifest_path)
        store = self._store_for_manifest(project, manifest_path)
        approval = store.load_approval(approval_id)
        project, shots, costs, manifest_hash, total, input_hashes = self._prepare_values(
            manifest_path, approval.clip_ids
        )
        with store.lock():
            approval = store.load_approval(approval_id)
            if approval.consumed_at:
                raise PricingError(f"Approval {approval_id} was already consumed at {approval.consumed_at}")
            if approval.manifest_hash != manifest_hash or approval.pricing_hash != self.catalog.hash:
                raise PricingError("Manifest or pricing changed after approval; prepare and confirm a new batch")
            if approval.clip_ids != [shot.clip_id for shot in shots]:
                raise PricingError("Approved clip set differs from current submission clip set")
            if approval.input_hashes != input_hashes:
                raise PricingError("Input assets changed after approval; prepare and confirm a new batch")
            if total > approval.budget_rmb:
                raise PricingError("Approved estimate exceeds its bound budget")
            approval.consumed_at = now_iso()
            store.save_approval(approval)

        submitted: list[dict[str, Any]] = []
        cost_by_clip = {line.clip_id: line for line in costs}
        for shot in shots:
            provider = self.providers[shot.provider]
            run_id = uuid.uuid4().hex
            snapshot = provider.request_snapshot(shot, store.root)
            if shot.provider == "ark":
                # Paid calls always perform official capability discovery first.
                capability = provider.capabilities(shot.model)
                atomic_write_json(store.root / "requests" / f"{run_id}-capabilities.json", redact(capability))
            atomic_write_json(
                store.root / "requests" / f"{run_id}.json", redact(_compact_snapshot(snapshot))
            )
            now = now_iso()
            task = TaskRecord(
                run_id=run_id,
                take_id=run_id,
                project_id=project.project_id,
                clip_id=shot.clip_id,
                provider=shot.provider,
                model=shot.model,
                operation=shot.operation,
                request_hash=sha256_value(snapshot),
                status="submitting",
                input_mode=_input_mode(shot),
                reference_tags=[ref.role for ref in shot.references],
                prompt=shot.prompt,
                price_snapshot=cost_by_clip[shot.clip_id].model_dump(mode="json"),
                estimated_cost_rmb=cost_by_clip[shot.clip_id].amount_rmb,
                created_at=now,
                updated_at=now,
            )
            store.save_task(task)
            try:
                response = provider.submit(shot, store.root)
                task.task_id = str(response.get("task_id") or response.get("id") or "") or None
                if task.task_id is None:
                    raise VideoRuntimeError(f"{shot.provider} submission returned no task ID")
                task.status = str(response.get("status") or "queued")
                task.provider_response = redact(response)
            except SubmissionUnknownError as exc:
                task.status = "submission_unknown"
                task.error = str(exc)
            except Exception as exc:
                task.status = "submission_failed"
                task.error = str(exc)
            task.updated_at = now_iso()
            store.save_task(task)
            submitted.append(task.model_dump(mode="json"))
        return {"project_id": project.project_id, "approval_id": approval_id, "tasks": submitted}

    def project_status(self, project_id: str) -> dict[str, Any]:
        store = self._store_for_id(project_id)
        tasks = store.load_tasks()
        return {
            "project_id": project_id,
            "tasks": [task.model_dump(mode="json") for task in tasks],
            "estimated_cost_rmb": str(sum((task.estimated_cost_rmb for task in tasks), Decimal("0"))),
            "actual_cost_rmb": str(sum((task.actual_cost_rmb or Decimal("0") for task in tasks), Decimal("0"))),
            "current_selections": store.load_selections(),
        }

    def sync_project(self, project_id: str) -> dict[str, Any]:
        store = self._store_for_id(project_id)
        known_provider_ids = {task.task_id for task in store.load_tasks() if task.task_id}
        results: list[dict[str, Any]] = []
        for task in store.load_tasks():
            provider = self.providers[task.provider]
            if task.status == "submission_unknown":
                candidates = [
                    item for item in provider.list()
                    if str(item.get("id") or item.get("task_id")) not in known_provider_ids
                    and (not item.get("model") or item.get("model") == task.model)
                ]
                if len(candidates) == 1:
                    task.task_id = str(candidates[0].get("id") or candidates[0].get("task_id"))
                    task.status = str(candidates[0].get("status") or "queued")
                    task.provider_response = redact(candidates[0])
                    known_provider_ids.add(task.task_id)
                else:
                    task.provider_response["reconciliation_candidates"] = redact(candidates)
                    task.updated_at = now_iso()
                    store.save_task(task)
                    results.append(task.model_dump(mode="json"))
                    continue
            if not task.task_id or task.status in {"downloaded", "finalized", "failed", "cancelled", "submission_failed"}:
                results.append(task.model_dump(mode="json"))
                continue
            response = self._retry_nonpaying(lambda: provider.get(task.task_id, store.root))
            task.status = str(response.get("status") or task.status)
            task.provider_response = redact(response)
            task.error = _provider_error(response)
            task.actual_cost_rmb = _actual_cost(response) or task.actual_cost_rmb
            task.updated_at = now_iso()
            if task.status == "succeeded":
                if task.operation == "context_ir":
                    destination = store.root / "context-ir" / f"{task.clip_id}-{task.task_id}.json"
                    atomic_write_json(destination, redact(response))
                    task.artifact_path = str(destination)
                    task.artifact_sha256 = sha256_file(destination)
                else:
                    take_dir = store.take_dir(task)
                    take_dir.mkdir(parents=True, exist_ok=True)
                    destination = take_dir / "video.mp4"
                    try:
                        self._retry_nonpaying(lambda: provider.download(response, destination))
                    except Exception:
                        # Refresh once because provider download URLs are short-lived.
                        response = self._retry_nonpaying(lambda: provider.get(task.task_id, store.root))
                        self._retry_nonpaying(lambda: provider.download(response, destination))
                    task.artifact_path = str(destination)
                    task.artifact_sha256 = sha256_file(destination)
                    last_frame = take_dir / "last-frame.png"
                    extract_last_frame(destination, last_frame)
                    task.last_frame_path = str(last_frame)
                    task.last_frame_sha256 = sha256_file(last_frame)
                task.status = "downloaded"
            store.save_task(task)
            results.append(task.model_dump(mode="json"))
        return {"project_id": project_id, "tasks": results}

    def retry_batch(self, manifest_path: Path, clip_ids: list[str] | None = None) -> PreparedBatch:
        project = load_project(manifest_path)
        if clip_ids is None:
            statuses = self.project_status(project.project_id)["tasks"]
            clip_ids = sorted({task["clip_id"] for task in statuses if task["status"] in {"failed", "cancelled", "submission_failed"}})
        if not clip_ids:
            raise VideoRuntimeError("No failed or cancelled clips selected for retry")
        return self.prepare_batch(manifest_path, clip_ids)

    def cancel_task(self, project_id: str, task_id: str) -> dict[str, Any]:
        store = self._store_for_id(project_id)
        task = store.task_for_id(task_id)
        if task is None:
            raise VideoRuntimeError(f"Task {task_id} is not recorded in project {project_id}")
        response = self.providers[task.provider].cancel(task_id)
        task.status = "cancelled"
        task.updated_at = now_iso()
        task.provider_response = redact(response)
        store.save_task(task)
        return task.model_dump(mode="json")

    def finalize(self, manifest_path: Path) -> dict[str, Any]:
        project = load_project(manifest_path)
        store = self._store_for_manifest(project, manifest_path)
        return build_package(store, [shot.clip_id for shot in project.shots], sync_summary=True)

    def review_take(
        self,
        project_id: str,
        take_id: str,
        verdict: str,
        reason: str = "",
        observed_start_state: dict[str, Any] | None = None,
        observed_end_state: dict[str, Any] | None = None,
        accepted_deviations: list[str] | None = None,
    ) -> dict[str, Any]:
        return record_review(
            self._store_for_id(project_id),
            take_id,
            verdict,
            reason,
            observed_start_state,
            observed_end_state,
            accepted_deviations,
        )

    def take_history(self, project_id: str, clip_id: str | None = None) -> dict[str, Any]:
        return review_history(self._store_for_id(project_id), clip_id)

    def build_package(
        self,
        manifest_path: Path,
        sync_summary: bool = False,
        clip_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        project = load_project(manifest_path)
        store = self._store_for_manifest(project, manifest_path)
        expected = clip_ids or [shot.clip_id for shot in project.shots]
        unknown = sorted(set(expected).difference(shot.clip_id for shot in project.shots))
        if unknown:
            raise VideoRuntimeError("Unknown package clips: " + ", ".join(unknown))
        return build_package(store, expected, sync_summary)

    def verify_package(self, package_root: Path) -> dict[str, Any]:
        return verify_package(package_root.resolve())

    @staticmethod
    def _input_hashes(shots: list[ResolvedShot]) -> dict[str, str]:
        values: dict[str, str] = {}
        for shot in shots:
            values[f"prompt:{shot.clip_id}"] = sha256_value(shot.prompt)
            for index, reference in enumerate(shot.references):
                if reference.path:
                    values[f"reference:{shot.clip_id}:{index}:{reference.role}"] = sha256_file(reference.path)
        return values

    @staticmethod
    def _retry_nonpaying(action: Any, attempts: int = 3) -> Any:
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                return action()
            except Exception as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(0.25 * (2**attempt))
        assert last_error is not None
        raise last_error

    def sync_until_terminal(self, project_id: str, interval_sec: int = 15, timeout_sec: int = 3600) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_sec
        while True:
            result = self.sync_project(project_id)
            statuses = {task["status"] for task in result["tasks"]}
            if statuses and all(status in TERMINAL or status in {"submission_failed"} for status in statuses):
                return result
            if time.monotonic() >= deadline:
                raise VideoRuntimeError(f"Timed out waiting for project {project_id}")
            time.sleep(max(1, interval_sec))


def _input_mode(shot: ResolvedShot) -> str:
    roles = {ref.role for ref in shot.references}
    if roles & {"reference_image", "reference_video", "reference_audio"}:
        return "reference_to_video"
    if roles == {"first_frame", "last_frame"}:
        return "first_last_frame_to_video"
    if "first_frame" in roles:
        return "image_to_video"
    if shot.operation != "generate":
        return shot.operation
    return "text_to_video"


def _provider_error(response: dict[str, Any]) -> str | None:
    error = response.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error)
    return str(error) if error else None


def _actual_cost(response: dict[str, Any]) -> Decimal | None:
    usage = response.get("usage") or {}
    for key in ("actual_cost_rmb", "cost_rmb", "amount_rmb"):
        if usage.get(key) is not None:
            return Decimal(str(usage[key]))
    return None
