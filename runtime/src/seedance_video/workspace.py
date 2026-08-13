from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml

from .errors import ManifestError, VideoRuntimeError
from .models import AssetRecord, ProjectKind, VideoProject
from .utils import atomic_write_json, now_iso, safe_child, sha256_file, sha256_value


DEFAULT_AI_VIDEO_ROOT = Path(
    r"C:\Users\fjy20\Desktop\Work_冯佳艺\02_项目\AI视频"
)
PROJECT_DIRS = {"formal": "视频项目文档", "test": "测试项目文档"}
DELIVERY_DIRS = {"formal": "视频成片", "test": "测试成片"}
PROJECT_SUBDIRS = (
    "00_项目配置",
    "01_参考素材/角色",
    "01_参考素材/场景",
    "01_参考素材/风格",
    "01_参考素材/首尾帧",
    "02_提示词",
    "03_生成结果",
    "04_验收记录",
    "05_素材包",
    "90_运行日志",
    "99_归档/待确认",
)


def default_ai_video_root() -> Path:
    configured = os.getenv("SEEDANCE_VIDEO_ROOT")
    return Path(configured).expanduser().resolve() if configured else DEFAULT_AI_VIDEO_ROOT.resolve()


def project_folder_name(project_date: str, project_name: str) -> str:
    if not re.fullmatch(r"\d{8}", project_date):
        raise ManifestError("project_date must use YYYYMMDD")
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", project_name).strip().rstrip(".")
    if not cleaned:
        raise ManifestError("project_name must contain a filesystem-safe character")
    return f"【{project_date}】{cleaned}"


def canonical_project_root(
    ai_video_root: Path, project_kind: ProjectKind, project_date: str, project_name: str
) -> Path:
    root = ai_video_root.resolve()
    return safe_child(root, PROJECT_DIRS[project_kind], project_folder_name(project_date, project_name))


def canonical_delivery_root(ai_video_root: Path, project_kind: ProjectKind) -> Path:
    return safe_child(ai_video_root.resolve(), DELIVERY_DIRS[project_kind])


def ensure_project_structure(project_root: Path) -> None:
    project_root.mkdir(parents=True, exist_ok=True)
    for relative in PROJECT_SUBDIRS:
        safe_child(project_root, *relative.split("/")).mkdir(parents=True, exist_ok=True)


def create_project(
    ai_video_root: Path,
    project_kind: ProjectKind,
    project_date: str,
    project_name: str,
    project_id: str,
    max_cost_rmb: str,
) -> dict[str, Any]:
    project_root = canonical_project_root(ai_video_root, project_kind, project_date, project_name)
    manifest_path = project_root / "00_项目配置" / "project.yaml"
    if manifest_path.exists():
        raise VideoRuntimeError(f"Project already exists: {manifest_path}")
    ensure_project_structure(project_root)
    delivery_root = canonical_delivery_root(ai_video_root, project_kind)
    delivery_root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.1",
        "project_id": project_id,
        "project_kind": project_kind,
        "project_date": project_date,
        "project_name": project_name,
        "project_root": str(project_root),
        "delivery_root": str(delivery_root),
        "budget": {"max_cost_rmb": max_cost_rmb},
        "shots": [
            {
                "clip_id": "TODO-01",
                "provider": "minimax",
                "model": "TODO",
                "prompt": "TODO",
                "duration_sec": 5,
                "resolution": "768P",
                "ratio": "16:9",
            }
        ],
    }
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    atomic_write_json(project_root / "00_项目配置" / "project-state.json", {})
    atomic_write_json(project_root / "00_项目配置" / "asset-index.json", {"assets": []})
    return {
        "project_root": str(project_root),
        "manifest_path": str(manifest_path),
        "delivery_root": str(delivery_root),
    }


def project_root_for_manifest(project: VideoProject, manifest_path: Path) -> Path | None:
    if project.project_root:
        root = project.project_root
        return (root if root.is_absolute() else manifest_path.parent / root).resolve()
    if manifest_path.parent.name == "00_项目配置":
        return manifest_path.parent.parent.resolve()
    return None


def find_project_root(ai_video_root: Path, project_id: str) -> Path | None:
    for category in PROJECT_DIRS.values():
        parent = ai_video_root / category
        if not parent.exists():
            continue
        for manifest in parent.glob("*/00_项目配置/project.yaml"):
            try:
                data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError):
                continue
            if str(data.get("project_id")) == project_id:
                return manifest.parent.parent.resolve()
    return None


def rebuild_asset_index(project_root: Path) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    excluded = {"asset-index.json", ".runtime.lock"}
    for path in sorted(project_root.rglob("*")):
        if not path.is_file() or path.name in excluded or path.name.startswith(".migration-"):
            continue
        relative = path.relative_to(project_root).as_posix()
        asset_type = relative.split("/", 1)[0]
        record = AssetRecord(
            asset_id=sha256_value({"path": relative, "sha256": sha256_file(path)})[:24],
            asset_type=asset_type,
            relative_path=relative,
            sha256=sha256_file(path),
            size_bytes=path.stat().st_size,
            created_at=now_iso(),
        )
        records.append(record.model_dump(mode="json"))
    value = {"project_root": str(project_root.resolve()), "updated_at": now_iso(), "assets": records}
    atomic_write_json(project_root / "00_项目配置" / "asset-index.json", value)
    return value


def import_asset(project_root: Path, source: Path, asset_type: str) -> dict[str, Any]:
    destinations = {
        "character": "01_参考素材/角色",
        "scene": "01_参考素材/场景",
        "style": "01_参考素材/风格",
        "boundary": "01_参考素材/首尾帧",
        "prompt": "02_提示词",
    }
    if asset_type not in destinations:
        raise ManifestError(f"Unknown asset type: {asset_type}")
    source = source.resolve()
    if not source.is_file():
        raise ManifestError(f"Asset does not exist: {source}")
    target_dir = safe_child(project_root.resolve(), *destinations[asset_type].split("/"))
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    if target.exists():
        if sha256_file(target) == sha256_file(source):
            return {"path": str(target), "status": "already_present", "sha256": sha256_file(target)}
        raise VideoRuntimeError(f"Refusing to overwrite different asset: {target}")
    shutil.copy2(source, target)
    rebuild_asset_index(project_root)
    return {"path": str(target), "status": "imported", "sha256": sha256_file(target)}


def _legacy_destination(path: Path) -> Path:
    name = path.name
    lower = name.lower()
    if path.is_dir():
        return Path("90_运行日志") / "legacy-runtime" / name
    if lower.endswith((".yaml", ".yml")):
        return Path("00_项目配置") / "legacy" / name
    if lower.startswith("prompt_") or name == "生成方案.md":
        return Path("02_提示词") / name
    if "验收" in name or "抽样" in name or "对比" in name:
        return Path("04_验收记录") / "legacy" / name
    if lower.endswith(".json"):
        return Path("90_运行日志") / "legacy" / name
    if lower.endswith(".mp4"):
        match = re.search(r"分镜\s*(\d+)", name)
        clip = (
            f"分镜{int(match.group(1)):02d}"
            if match
            else "minimax-low" if "minimax_低清测试" in lower else "未编号镜头"
        )
        provider = "wanxiang" if "万相" in name else "minimax" if "minimax" in lower else "unknown"
        take = re.sub(r"[^\w-]+", "-", path.stem, flags=re.UNICODE).strip("-") or uuid.uuid4().hex[:8]
        return Path("03_生成结果") / clip / provider / take / name
    if lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
        if "撞月球" in name or "月球" in name:
            category = "场景"
        elif "三视图" in name or "角色" in name:
            category = "角色"
        elif "首帧" in name or "尾帧" in name:
            category = "首尾帧"
        elif "参考" in name or "构图" in name:
            category = "场景"
        else:
            return Path("99_归档") / "待确认" / name
        return Path("01_参考素材") / category / name
    return Path("99_归档") / "待确认" / name


def migration_preview(source_root: Path, target_root: Path) -> dict[str, Any]:
    source_root, target_root = source_root.resolve(), target_root.resolve()
    if not source_root.is_dir():
        raise ManifestError(f"Migration source does not exist: {source_root}")
    entries: list[dict[str, Any]] = []
    for source in sorted(source_root.iterdir(), key=lambda item: item.name):
        relative = _legacy_destination(source)
        destination = target_root / relative
        entries.append(
            {
                "source": str(source),
                "destination": str(destination),
                "kind": "directory" if source.is_dir() else "file",
                "conflict": destination.exists(),
            }
        )
    return {
        "source_root": str(source_root),
        "target_root": str(target_root),
        "entries": entries,
        "conflicts": sum(1 for item in entries if item["conflict"]),
    }


def apply_migration(source_root: Path, target_root: Path) -> dict[str, Any]:
    preview = migration_preview(source_root, target_root)
    if preview["conflicts"]:
        raise VideoRuntimeError("Migration has destination conflicts; resolve them before apply")
    ensure_project_structure(target_root)
    moved: list[dict[str, str]] = []
    rollback_path = target_root / "90_运行日志" / "migration-rollback.json"
    atomic_write_json(
        rollback_path,
        {
            "created_at": now_iso(),
            "source_root": str(source_root.resolve()),
            "target_root": str(target_root.resolve()),
            "complete": False,
            "moves": moved,
        },
    )
    for item in preview["entries"]:
        source, destination = Path(item["source"]), Path(item["destination"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        moved.append({"source": str(source), "destination": str(destination)})
        atomic_write_json(
            rollback_path,
            {
                "created_at": now_iso(),
                "source_root": str(source_root.resolve()),
                "target_root": str(target_root.resolve()),
                "complete": False,
                "moves": moved,
            },
        )
    rollback = json.loads(rollback_path.read_text(encoding="utf-8"))
    rollback["complete"] = True
    atomic_write_json(rollback_path, rollback)
    rebuild_asset_index(target_root)
    try:
        source_root.rmdir()
    except OSError:
        pass
    return {**preview, "applied": True, "rollback_path": str(rollback_path)}


def rollback_migration(rollback_path: Path) -> dict[str, Any]:
    rollback_path = rollback_path.resolve()
    if not rollback_path.is_file():
        raise ManifestError(f"Rollback mapping does not exist: {rollback_path}")
    data = json.loads(rollback_path.read_text(encoding="utf-8"))
    source_root = Path(data["source_root"]).resolve()
    target_root = Path(data["target_root"]).resolve()
    restored: list[dict[str, str]] = []
    for item in reversed(data.get("moves", [])):
        source = Path(item["source"]).resolve()
        destination = Path(item["destination"]).resolve()
        if target_root not in destination.parents:
            raise VideoRuntimeError(f"Unsafe rollback destination outside target root: {destination}")
        if not destination.exists():
            continue
        if source.exists():
            raise VideoRuntimeError(f"Refusing rollback overwrite: {source}")
        source.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(destination), str(source))
        restored.append({"source": str(destination), "destination": str(source)})
    result = {"rolled_back_at": now_iso(), "restored": restored, "count": len(restored)}
    atomic_write_json(rollback_path.with_name("migration-rollback-result.json"), result)
    return result


def recover_legacy_records(project_manifest: Path) -> dict[str, Any]:
    from decimal import Decimal

    from .ledger import ProjectStore
    from .manifest import load_project
    from .models import TaskRecord

    project_manifest = project_manifest.resolve()
    project = load_project(project_manifest)
    project_root = project_root_for_manifest(project, project_manifest)
    if project_root is None:
        raise VideoRuntimeError("Legacy recovery requires a canonical project_root")
    delivery = None
    if project.delivery_root:
        delivery = (
            project.delivery_root
            if project.delivery_root.is_absolute()
            else project_manifest.parent / project.delivery_root
        ).resolve()
    store = ProjectStore(
        default_ai_video_root(),
        project.project_id,
        project_root,
        delivery,
        project.project_date,
        project.project_name,
    )
    imported: list[str] = []
    skipped: list[str] = []
    seen_hashes: set[str] = set()
    legacy_root = project_root / "90_运行日志" / "legacy-runtime"
    task_paths = list(legacy_root.rglob("tasks/*.json")) if legacy_root.exists() else []
    task_paths.extend((project_root / "90_运行日志" / "legacy").glob("*任务记录*.json"))
    for path in sorted(set(task_paths)):
        try:
            task = TaskRecord.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        task.project_id = project.project_id
        task.take_id = task.take_id or task.run_id
        if task.artifact_path:
            matches = list(project_root.rglob(Path(task.artifact_path).name))
            if not matches and task.artifact_sha256:
                matches = [
                    candidate
                    for candidate in project_root.rglob("*.mp4")
                    if sha256_file(candidate) == task.artifact_sha256
                ]
            if matches:
                task.artifact_path = str(matches[0])
                task.artifact_sha256 = sha256_file(matches[0])
                seen_hashes.add(task.artifact_sha256)
        if task.last_frame_path:
            matches = list(legacy_root.rglob(Path(task.last_frame_path).name))
            if matches:
                task.last_frame_path = str(matches[0])
                task.last_frame_sha256 = sha256_file(matches[0])
        store.save_task(task)
        imported.append(task.take_id)
    generated_root = project_root / "03_生成结果"
    for video in sorted(generated_root.rglob("*.mp4")):
        digest = sha256_file(video)
        if digest in seen_hashes:
            continue
        relative = video.relative_to(generated_root)
        parts = relative.parts
        clip_id = parts[0] if len(parts) > 0 else "未编号镜头"
        if len(parts) <= 1 or parts[1] not in {"minimax", "wanxiang"}:
            skipped.append(str(video))
            continue
        provider = parts[1]
        take_id = parts[2] if len(parts) > 2 else sha256_value(str(relative))[:16]
        timestamp = now_iso()
        task = TaskRecord(
            run_id=take_id,
            take_id=take_id,
            project_id=project.project_id,
            clip_id=clip_id,
            provider=provider,  # type: ignore[arg-type]
            model="legacy-import",
            request_hash=digest,
            status="downloaded",
            input_mode="legacy_import",
            reference_tags=[],
            prompt=f"Imported legacy artifact: {video.name}",
            price_snapshot={"source": "legacy_import"},
            estimated_cost_rmb=Decimal("0"),
            created_at=timestamp,
            updated_at=timestamp,
            artifact_path=str(video),
            artifact_sha256=digest,
        )
        store.save_task(task)
        imported.append(take_id)
        seen_hashes.add(digest)
    return {
        "project_id": project.project_id,
        "imported_take_ids": imported,
        "count": len(imported),
        "skipped_without_provider": skipped,
    }


def infer_legacy_project_date() -> str:
    return date.today().strftime("%Y%m%d")
