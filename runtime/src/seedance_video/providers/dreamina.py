from __future__ import annotations

import json
import os
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from seedance_video.errors import ManifestError, ProviderError, SubmissionUnknownError
from seedance_video.models import Reference, ResolvedShot


MODELS = {
    "seedance2.0",
    "seedance2.0fast",
    "seedance2.0_vip",
    "seedance2.0fast_vip",
    "seedance2.0mini",
}
RATIOS = {"1:1", "3:4", "16:9", "4:3", "9:16", "21:9"}
ALLOWED_NATIVE = {
    "estimated_credits",
    "session",
    "workflow",
    "transition_prompts",
    "transition_durations",
}
STATUS_MAP = {
    "querying": "processing",
    "queued": "queued",
    "pending": "queued",
    "running": "processing",
    "processing": "processing",
    "success": "succeeded",
    "succeeded": "succeeded",
    "fail": "failed",
    "failed": "failed",
    "cancel": "cancelled",
    "cancelled": "cancelled",
}
RMB_PER_CREDIT = Decimal(1) / Decimal(120)


def _first(mapping: Any, keys: Iterable[str]) -> Any:
    if isinstance(mapping, dict):
        for key in keys:
            value = mapping.get(key)
            if value not in (None, "", [], {}):
                return value
        for container in ("data", "result", "output", "task", "media"):
            if container in mapping:
                value = _first(mapping[container], keys)
                if value not in (None, "", [], {}):
                    return value
    elif isinstance(mapping, list):
        for item in mapping:
            value = _first(item, keys)
            if value not in (None, "", [], {}):
                return value
    return None


class DreaminaProvider:
    name = "dreamina"

    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or os.getenv("DREAMINA_CLI_BIN") or "dreamina"

    def _binary_path(self) -> str:
        candidate = Path(self.binary)
        if candidate.is_file():
            return str(candidate.resolve())
        resolved = shutil.which(self.binary)
        if resolved:
            return resolved
        raise ProviderError(
            "dreamina CLI not found; install it from https://jimeng.jianying.com/cli "
            "or set DREAMINA_CLI_BIN"
        )

    @staticmethod
    def _parse_json(stdout: str) -> dict[str, Any] | list[Any]:
        text = stdout.strip()
        if not text:
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            decoder = json.JSONDecoder()
            candidates: list[tuple[int, int, dict[str, Any] | list[Any]]] = []
            for index, character in enumerate(text):
                if character not in "[{":
                    continue
                try:
                    value, end = decoder.raw_decode(text[index:])
                except json.JSONDecodeError:
                    continue
                if isinstance(value, (dict, list)):
                    candidates.append((end, -index, value))
            if candidates:
                return max(candidates, key=lambda item: (item[0], item[1]))[2]
        raise ProviderError(f"dreamina returned non-JSON output: {text[:500]}")

    def _run(
        self,
        args: list[str],
        *,
        submission: bool = False,
        timeout: int = 300,
    ) -> dict[str, Any] | list[Any]:
        command = [self._binary_path(), *args]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            if submission:
                raise SubmissionUnknownError(
                    "Dreamina submission timed out after the CLI may have accepted the task; "
                    "use dreamina list_task to reconcile it"
                ) from exc
            raise ProviderError(f"dreamina command timed out after {timeout}s") from exc
        if completed.returncode:
            message = completed.stderr.strip() or completed.stdout.strip()
            if submission and "timeout" in message.lower():
                raise SubmissionUnknownError(message) from None
            raise ProviderError(message or f"dreamina exited with {completed.returncode}")
        return self._parse_json(completed.stdout)

    def capabilities(self, model: str | None = None) -> dict[str, Any]:
        if model is not None and model not in MODELS and model != "multiframe-fixed":
            raise ManifestError(f"Unsupported Dreamina model: {model}")
        return {
            "provider": self.name,
            "driver": "dreamina CLI",
            "models": sorted(MODELS),
            "fixed_workflow_models": ["multiframe-fixed"],
            "operations": ["generate"],
            "workflows": [
                "text2video",
                "image2video",
                "frames2video",
                "multiframe2video",
                "multimodal2video",
            ],
            "resolution": {
                "seedance2.0_vip": ["720p", "1080p", "4k"],
                "other_seedance2.0": ["720p"],
                "multiframe-fixed": ["720p", "1080p"],
            },
            "duration_sec": {"seedance2.0": {"min": 4, "max": 15}},
            "pricing": "estimated_credits is required; 120 credits = 1 RMB",
            "cancel": False,
            "selected_model": model,
        }

    @staticmethod
    def _local(reference: Reference) -> str:
        if reference.path is None:
            raise ManifestError("Dreamina CLI references must be local files")
        return str(reference.path)

    def _validate_common(self, shot: ResolvedShot) -> None:
        if shot.operation != "generate":
            raise ManifestError("Dreamina adapter supports generate operations only")
        unknown = sorted(set(shot.native_options).difference(ALLOWED_NATIVE))
        if unknown:
            raise ManifestError(f"Unsupported Dreamina native options: {', '.join(unknown)}")
        credits = shot.native_options.get("estimated_credits")
        try:
            valid_credits = Decimal(str(credits)) > 0
        except Exception:
            valid_credits = False
        if not valid_credits:
            raise ManifestError(
                "Dreamina requires native_options.dreamina.estimated_credits > 0 "
                "so paid approval can use the 120 credits/RMB conversion"
            )
        if shot.ratio not in RATIOS:
            raise ManifestError(f"Dreamina ratio must be one of: {', '.join(sorted(RATIOS))}")
        if any(reference.path is None for reference in shot.references):
            raise ManifestError("Dreamina CLI accepts local reference files only")

    def _workflow(self, shot: ResolvedShot) -> str:
        self._validate_common(shot)
        requested = str(shot.native_options.get("workflow", "auto")).lower()
        if requested not in {"auto", "multiframe", "multimodal"}:
            raise ManifestError("Dreamina workflow must be auto, multiframe, or multimodal")
        roles = [reference.role for reference in shot.references]
        if requested == "multiframe":
            if not 2 <= len(roles) <= 20 or any(
                role not in {"first_frame", "last_frame", "reference_image"} for role in roles
            ):
                raise ManifestError("Dreamina multiframe requires 2-20 local image references")
            if shot.model != "multiframe-fixed":
                raise ManifestError("Dreamina multiframe workflow requires model: multiframe-fixed")
            if shot.resolution.lower() not in {"720p", "1080p"}:
                raise ManifestError("Dreamina multiframe resolution must be 720p or 1080p")
            return "multiframe2video"
        if shot.model not in MODELS:
            raise ManifestError(f"Unsupported Dreamina Seedance 2.0 model: {shot.model}")
        if not 4 <= shot.duration_sec <= 15:
            raise ManifestError("Dreamina Seedance 2.0 duration must be 4-15 seconds")
        resolution = shot.resolution.lower()
        allowed_resolutions = (
            {"720p", "1080p", "4k"} if shot.model == "seedance2.0_vip" else {"720p"}
        )
        if resolution not in allowed_resolutions:
            raise ManifestError(
                f"Dreamina model {shot.model} resolution must be one of: "
                f"{', '.join(sorted(allowed_resolutions))}"
            )
        if requested == "multimodal":
            workflow = "multimodal2video"
        elif not roles:
            return "text2video"
        elif roles == ["first_frame"]:
            return "image2video"
        elif len(roles) == 2 and set(roles) == {"first_frame", "last_frame"}:
            return "frames2video"
        else:
            workflow = "multimodal2video"
        if workflow == "multimodal2video":
            image_count = sum(
                role in {"first_frame", "last_frame", "reference_image"} for role in roles
            )
            video_count = sum(role in {"reference_video", "base_video"} for role in roles)
            audio_count = roles.count("reference_audio")
            if image_count > 9 or video_count > 3 or audio_count > 3 or len(roles) > 12:
                raise ManifestError(
                    "Dreamina Seedance 2.0 multimodal limits are 9 images, 3 videos, "
                    "3 audio files, and 12 total inputs"
                )
            if image_count + video_count == 0:
                raise ManifestError(
                    "Dreamina Seedance 2.0 multimodal requires at least one image or video"
                )
            return workflow
        raise AssertionError("unreachable Dreamina workflow")

    def _common_args(self, shot: ResolvedShot, *, include_ratio: bool) -> list[str]:
        args = [
            f"--prompt={shot.prompt}",
            f"--duration={shot.duration_sec}",
            f"--video_resolution={shot.resolution.lower()}",
            f"--model_version={shot.model}",
            "--poll=0",
        ]
        if include_ratio:
            args.append(f"--ratio={shot.ratio}")
        if "session" in shot.native_options:
            args.append(f"--session={int(shot.native_options['session'])}")
        return args

    def _multiframe_args(self, shot: ResolvedShot) -> list[str]:
        images = [self._local(reference) for reference in shot.references]
        args = ["multiframe2video", "--images", ",".join(images)]
        if len(images) == 2:
            if not 2 <= shot.duration_sec <= 8:
                raise ManifestError("Dreamina two-image multiframe duration must be 2-8 seconds")
            args.extend(
                [
                    f"--prompt={shot.prompt}",
                    f"--duration={shot.duration_sec}",
                    f"--video_resolution={shot.resolution.lower()}",
                    "--poll=0",
                ]
            )
        else:
            prompts = shot.native_options.get("transition_prompts")
            durations = shot.native_options.get("transition_durations")
            if not isinstance(prompts, list) or len(prompts) != len(images) - 1:
                raise ManifestError(
                    "Dreamina multiframe with 3+ images needs one transition_prompts item per segment"
                )
            if durations is None:
                durations = [3] * (len(images) - 1)
            if not isinstance(durations, list) or len(durations) != len(images) - 1:
                raise ManifestError(
                    "Dreamina multiframe transition_durations must match the segment count"
                )
            decimal_durations = [Decimal(str(value)) for value in durations]
            if any(value < 1 or value > 8 for value in decimal_durations):
                raise ManifestError("Dreamina multiframe segment duration must be 1-8 seconds")
            if sum(decimal_durations) != Decimal(shot.duration_sec):
                raise ManifestError(
                    "Dreamina multiframe transition durations must add up to duration_sec"
                )
            args.extend([f"--video_resolution={shot.resolution.lower()}", "--poll=0"])
            for prompt in prompts:
                args.append(f"--transition-prompt={prompt}")
            for duration in durations:
                args.append(f"--transition-duration={duration}")
        if "session" in shot.native_options:
            args.append(f"--session={int(shot.native_options['session'])}")
        return args

    def _args(self, shot: ResolvedShot) -> list[str]:
        workflow = self._workflow(shot)
        if workflow == "multiframe2video":
            return self._multiframe_args(shot)
        if workflow == "text2video":
            return [workflow, *self._common_args(shot, include_ratio=True)]
        if workflow == "image2video":
            return [
                workflow,
                f"--image={self._local(shot.references[0])}",
                *self._common_args(shot, include_ratio=False),
            ]
        if workflow == "frames2video":
            first = next(reference for reference in shot.references if reference.role == "first_frame")
            last = next(reference for reference in shot.references if reference.role == "last_frame")
            return [
                workflow,
                f"--first={self._local(first)}",
                f"--last={self._local(last)}",
                *self._common_args(shot, include_ratio=False),
            ]
        args = [workflow]
        for reference in shot.references:
            flag = {
                "first_frame": "--image",
                "last_frame": "--image",
                "reference_image": "--image",
                "reference_video": "--video",
                "base_video": "--video",
                "reference_audio": "--audio",
            }[reference.role]
            args.append(f"{flag}={self._local(reference)}")
        return [*args, *self._common_args(shot, include_ratio=True)]

    def request_snapshot(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        args = self._args(shot)
        return {
            "driver": "dreamina-cli",
            "argv": [self.binary, *args],
            "workflow": args[0],
            "credential": "local OAuth session",
            "pricing": {
                "estimated_credits": str(shot.native_options["estimated_credits"]),
                "credits_per_rmb": "120",
            },
        }

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        task_id = _first(raw, ("submit_id", "task_id", "id"))
        provider_status = str(
            _first(raw, ("gen_status", "task_status", "status", "state")) or "querying"
        ).lower()
        status = STATUS_MAP.get(provider_status, provider_status)
        url = _first(raw, ("video_url", "result_url", "download_url", "url"))
        local = _first(raw, ("local_path", "download_path", "file_path"))
        credits = _first(
            raw,
            (
                "credits_consumed",
                "consumed_credits",
                "credit_consumed",
                "credit_cost",
                "cost_credits",
                "credits",
            ),
        )
        usage: dict[str, Any] = {}
        if credits is not None:
            usage["credits"] = str(credits)
            actual = Decimal(str(credits)) * RMB_PER_CREDIT
            usage["actual_cost_rmb"] = format(actual.normalize(), "f")
        error = _first(raw, ("fail_reason", "error_message", "message", "error")) if status == "failed" else None
        return {
            "id": str(task_id) if task_id is not None else None,
            "task_id": str(task_id) if task_id is not None else None,
            "status": status,
            "content": {"video_url": str(url)} if url else {},
            "local_path": str(local) if local else None,
            "usage": usage,
            "error": error,
            "raw": raw,
        }

    def submit(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        raw = self._run(self._args(shot), submission=True)
        if not isinstance(raw, dict):
            raise ProviderError("Dreamina submission returned a non-object JSON value")
        return self._normalize(raw)

    def get(self, task_id: str, project_dir: Path) -> dict[str, Any]:
        download_dir = project_dir / "videos" / "dreamina" / task_id
        download_dir.mkdir(parents=True, exist_ok=True)
        raw = self._run(
            [
                "query_result",
                f"--submit_id={task_id}",
                f"--download_dir={download_dir}",
            ]
        )
        if not isinstance(raw, dict):
            raise ProviderError("Dreamina query_result returned a non-object JSON value")
        normalized = self._normalize(raw)
        if normalized.get("status") == "succeeded" and not normalized.get("local_path"):
            candidates = sorted(download_dir.glob("*.mp4"))
            if candidates:
                normalized["local_path"] = str(candidates[0])
        return normalized

    def list(self) -> list[dict[str, Any]]:
        raw = self._run(["list_task", "--limit=100"])
        if isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict):
            items = _first(raw, ("tasks", "items", "list")) or []
        else:
            items = []
        if not isinstance(items, list):
            raise ProviderError("Dreamina list_task returned an invalid task list")
        return [self._normalize(item) for item in items if isinstance(item, dict)]

    def cancel(self, task_id: str) -> dict[str, Any]:
        raise ProviderError("Dreamina CLI does not expose a documented cancellation command")

    def download(self, task: dict[str, Any], destination: Path) -> Path:
        local = task.get("local_path")
        if not local or not Path(local).is_file():
            raise ProviderError("Dreamina task has no downloaded local video")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source = Path(local)
        if source.resolve() != destination.resolve():
            shutil.copy2(source, destination)
        return destination
