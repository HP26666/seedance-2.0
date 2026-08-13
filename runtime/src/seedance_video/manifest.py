from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .errors import ManifestError
from .models import ResolvedShot, Shot, VideoProject, merge_native_options


def _load_mapping(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"Cannot read project manifest: {path}: {exc}") from exc
    try:
        value = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ManifestError(f"Invalid project manifest: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ManifestError("Project manifest root must be an object")
    return value


def load_project(path: Path) -> VideoProject:
    try:
        return VideoProject.model_validate(_load_mapping(path.resolve()))
    except ValidationError as exc:
        raise ManifestError(str(exc)) from exc


def _resolve_local(path: Path | None, base: Path, label: str) -> Path | None:
    if path is None:
        return None
    resolved = path if path.is_absolute() else base / path
    resolved = resolved.resolve()
    if not resolved.exists():
        raise ManifestError(f"{label} does not exist: {resolved}")
    return resolved


def resolve_project(project: VideoProject, manifest_path: Path) -> list[ResolvedShot]:
    base = manifest_path.resolve().parent
    resolved: list[ResolvedShot] = []
    for shot in project.shots:
        provider = shot.provider or project.defaults.provider
        model = shot.model or project.defaults.model
        duration = shot.duration_sec or project.defaults.duration_sec
        resolution = shot.resolution or project.defaults.resolution
        ratio = shot.ratio or project.defaults.ratio
        missing = [
            name
            for name, value in (
                ("provider", provider),
                ("model", model),
                ("duration_sec", duration),
                ("resolution", resolution),
                ("ratio", ratio),
            )
            if value is None
        ]
        if missing:
            raise ManifestError(f"shot {shot.clip_id} is missing: {', '.join(missing)}")

        prompt = shot.prompt or ""
        if shot.prompt_file is not None:
            prompt_path = _resolve_local(shot.prompt_file, base, f"prompt_file for {shot.clip_id}")
            assert prompt_path is not None
            prompt = prompt_path.read_text(encoding="utf-8").strip()
        if shot.operation == "generate" and not prompt:
            raise ManifestError(f"shot {shot.clip_id} has an empty prompt")

        references = []
        for reference in shot.references:
            clone = reference.model_copy(deep=True)
            clone.path = _resolve_local(reference.path, base, f"reference for {shot.clip_id}")
            references.append(clone)

        assert provider in ("ark", "minimax", "wanxiang", "vidu", "kling")
        resolved.append(
            ResolvedShot(
                clip_id=shot.clip_id,
                provider=provider,
                model=str(model),
                operation=shot.operation,
                prompt=prompt,
                duration_sec=int(duration),
                resolution=str(resolution),
                ratio=str(ratio),
                references=references,
                native_options=merge_native_options(
                    project.defaults.native_options, shot.native_options, provider
                ),
            )
        )
    return resolved


def manifest_from_project_state(
    project_state_path: Path,
    provider: str,
    model: str,
    max_cost_rmb: str,
) -> dict[str, Any]:
    data = _load_mapping(project_state_path.resolve())
    project_id = str(data.get("project_id") or project_state_path.stem)
    shots: list[dict[str, Any]] = []
    for clip in data.get("clips", []):
        if not isinstance(clip, dict):
            continue
        carriers = (clip.get("authoring_state") or {}).get("prompt_carriers") or []
        prompt_parts = [clip.get("narrative_job", ""), *carriers, *(clip.get("this_clip_only") or [])]
        prompt = "；".join(str(part).strip() for part in prompt_parts if str(part).strip())
        shots.append(
            {
                "clip_id": clip.get("clip_id"),
                "prompt": prompt or "TODO: 使用 Seedance Skill OS 编译此镜头提示词",
            }
        )
    return {
        "schema_version": "1.0",
        "project_id": project_id,
        "project_state": str(project_state_path.resolve()),
        "budget": {"max_cost_rmb": max_cost_rmb},
        "output_profile": {"width": 1920, "height": 1080, "fps": 24},
        "defaults": {
            "provider": provider,
            "model": model,
            "duration_sec": int(data.get("clip_budget_sec") or 5),
            "resolution": (
                "768P" if provider == "minimax"
                else "720P" if provider == "wanxiang"
                else "720p"
            ),
            "ratio": "16:9",
        },
        "shots": shots,
        "timeline": [{"clip_id": item["clip_id"], "transition": "cut"} for item in shots],
    }
