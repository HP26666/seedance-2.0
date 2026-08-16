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
        if shot.reference_tags and len(references) < len(shot.reference_tags):
            raise ManifestError(
                f"shot {shot.clip_id} has unresolved reference tags: "
                + ", ".join(shot.reference_tags)
            )
        if shot.source_take_id and not any(
            reference.role in {"first_frame", "reference_video", "base_video"}
            for reference in references
        ):
            raise ManifestError(
                f"shot {shot.clip_id} continues take {shot.source_take_id} but has no bound source reference"
            )

        assert provider in ("ark", "minimax", "wanxiang", "vidu", "kling", "dreamina")
        resolved.append(
            ResolvedShot(
                clip_id=shot.clip_id,
                parent_clip_id=shot.parent_clip_id,
                source_take_id=shot.source_take_id,
                reference_tags=shot.reference_tags,
                continuity_context=shot.continuity_context,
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
    clips = {str(clip.get("clip_id")): clip for clip in data.get("clips", []) if isinstance(clip, dict)}
    current_id = str(data.get("current_clip_id") or "")
    if current_id not in clips:
        raise ManifestError(f"current_clip_id does not identify a clip: {current_id}")
    clip = clips[current_id]
    if clip.get("status") not in {"ready", "repair"}:
        raise ManifestError(
            f"current clip {current_id} is not eligible for generation: status={clip.get('status')}"
        )
    parent_id = clip.get("parent_clip_id")
    source_take_id = None
    continuity_context: dict[str, Any] = {
        "planned_start_state": clip.get("planned_start_state") or {},
        "continuity_locks": clip.get("continuity_locks") or [],
        "allowed_changes": clip.get("allowed_changes") or [],
        "handoff_requirements": clip.get("handoff_requirements") or [],
    }
    if parent_id:
        parent = clips.get(str(parent_id))
        if parent is None:
            raise ManifestError(f"current clip {current_id} references missing parent {parent_id}")
        if parent.get("status") not in {"accepted", "accepted_with_deviation"}:
            raise ManifestError(f"parent clip {parent_id} must be accepted before compiling {current_id}")
        observed_end = parent.get("observed_end_state")
        if not isinstance(observed_end, dict) or not observed_end:
            raise ManifestError(f"parent clip {parent_id} has no usable observed_end_state")
        accepted = [
            item
            for item in data.get("take_history", [])
            if isinstance(item, dict)
            and str(item.get("clip_id")) == str(parent_id)
            and item.get("verdict") in {"accept", "accept_with_deviation"}
        ]
        if not accepted:
            raise ManifestError(f"parent clip {parent_id} has no accepted take history")
        source_take_id = str(accepted[-1]["take_id"])
        continuity_context["parent_observed_end_state"] = observed_end
    authoring = clip.get("authoring_state") or {}
    prompt_sections = [
        ("镜头任务", [clip.get("narrative_job")]),
        ("导演意图", authoring.get("prompt_carriers") or []),
        ("本镜头仅完成", clip.get("this_clip_only") or []),
        ("连续性锁定", clip.get("continuity_locks") or []),
        ("允许变化", clip.get("allowed_changes") or []),
        ("结束要求", [clip.get("transition_out")]),
    ]
    prompt_lines = []
    for label, values in prompt_sections:
        clean = [str(value).strip() for value in values if value is not None and str(value).strip()]
        if clean:
            prompt_lines.append(f"{label}：" + "；".join(clean))
    reference_tags = [
        str(tag)
        for tag in (clip.get("planned_start_state") or {}).get("reference_tags", [])
        if str(tag).strip()
    ]
    shots = [
        {
            "clip_id": current_id,
            "parent_clip_id": parent_id,
            "source_take_id": source_take_id,
            "reference_tags": reference_tags,
            "continuity_context": continuity_context,
            "prompt": "\n".join(prompt_lines) or "TODO: 使用 Seedance Skill OS 编译此镜头提示词",
        }
    ]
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
