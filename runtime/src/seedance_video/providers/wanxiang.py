from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx

from seedance_video.auth import get_api_key
from seedance_video.errors import ManifestError, ProviderError, SubmissionUnknownError
from seedance_video.materials import image_reference_url
from seedance_video.models import Reference, ResolvedShot


BASE_URL = "https://dashscope.aliyuncs.com"
CREATE_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
ALLOWED_NATIVE = {
    "negative_prompt",
    "prompt_extend",
    "watermark",
    "seed",
    "shot_type",
    "audio",
    "reference_voice_urls",
}


class WanxiangProvider:
    name = "wanxiang"

    def __init__(self, client: httpx.Client | None = None, base_url: str | None = None) -> None:
        target = (base_url or os.getenv("DASHSCOPE_BASE_URL") or BASE_URL).rstrip("/")
        self.base_url = target
        self.client = client or httpx.Client(base_url=target, timeout=httpx.Timeout(60, connect=15))

    def _headers(self, *, asynchronous: bool = False) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {get_api_key('wanxiang')}",
            "Content-Type": "application/json",
        }
        if asynchronous:
            headers["X-DashScope-Async"] = "enable"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        submission: bool = False,
    ) -> dict[str, Any]:
        try:
            response = self.client.request(
                method,
                path,
                headers=self._headers(asynchronous=submission),
                json=json_body,
            )
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            if submission:
                raise SubmissionUnknownError(f"Wanxiang submission timeout: {exc}") from exc
            raise ProviderError(f"Wanxiang timeout: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            try:
                detail: Any = exc.response.json()
            except json.JSONDecodeError:
                detail = exc.response.text[:1000]
            raise ProviderError(f"Wanxiang HTTP {exc.response.status_code}: {detail}") from exc
        return response.json() if response.content else {}

    def capabilities(self, model: str | None = None) -> dict[str, Any]:
        return {
            "provider": self.name,
            "base_url": self.base_url,
            "models": {
                "wan2.7-t2v": ["text_to_video", "reference_audio"],
                "wan2.7-i2v": ["first_frame", "first_last_frame", "continuation"],
                "wan2.7-r2v": ["reference_image", "reference_video", "first_frame"],
            },
            "operations": ["generate"],
            "resolution": ["720P", "1080P"],
            "duration_sec": {"min": 2, "max": 15},
            "ratio": ["16:9", "9:16", "1:1", "4:3", "3:4"],
            "local_assets": "images as Data URI; video/audio require a public or OSS URL",
            "selected_model": model,
        }

    @staticmethod
    def _family(model: str) -> str:
        if "-t2v" in model:
            return "t2v"
        if "-i2v" in model or "-kf2v" in model:
            return "i2v"
        if "-r2v" in model:
            return "r2v"
        raise ManifestError(
            "Wanxiang model ID must explicitly identify t2v, i2v/kf2v, or r2v"
        )

    @staticmethod
    def _remote_source(reference: Reference, provider: str = "Wanxiang") -> str:
        if reference.url:
            return reference.url
        if reference.resource_id:
            return reference.resource_id
        raise ManifestError(f"{provider} video/audio references require a public or OSS URL")

    def _validate(self, shot: ResolvedShot) -> str:
        if shot.operation != "generate":
            raise ManifestError("Wanxiang adapter supports generate operations only")
        if not shot.model.startswith("wan2.7-"):
            raise ManifestError("Wanxiang adapter currently targets the current wan2.7 video protocol")
        family = self._family(shot.model)
        if not 2 <= shot.duration_sec <= 15:
            raise ManifestError("Wanxiang 2.7 duration must be an integer from 2 to 15 seconds")
        if shot.resolution.upper() not in {"720P", "1080P"}:
            raise ManifestError("Wanxiang 2.7 resolution must be 720P or 1080P")
        if len(shot.prompt) > 5000:
            raise ManifestError("Wanxiang prompt must not exceed 5000 characters")
        unknown = sorted(set(shot.native_options).difference(ALLOWED_NATIVE))
        if unknown:
            raise ManifestError(f"Unsupported Wanxiang native options: {', '.join(unknown)}")
        roles = [reference.role for reference in shot.references]
        if family == "t2v" and any(role != "reference_audio" for role in roles):
            raise ManifestError("Wanxiang t2v accepts only an optional reference_audio")
        if family == "i2v":
            allowed = {"first_frame", "last_frame", "base_video", "reference_audio"}
            if set(roles).difference(allowed):
                raise ManifestError("Wanxiang i2v accepts first/last frames, base_video and driving audio")
            if roles.count("first_frame") + roles.count("base_video") != 1:
                raise ManifestError("Wanxiang i2v requires exactly one first_frame or base_video")
            if roles.count("last_frame") > 1 or roles.count("reference_audio") > 1:
                raise ManifestError("Wanxiang i2v accepts at most one last frame and one driving audio")
        if family == "r2v":
            allowed = {"reference_image", "reference_video", "first_frame"}
            if set(roles).difference(allowed):
                raise ManifestError(
                    "Wanxiang r2v reference voices must use native_options.wanxiang.reference_voice_urls"
                )
            references = sum(role in {"reference_image", "reference_video"} for role in roles)
            if not 1 <= references <= 5 or roles.count("first_frame") > 1:
                raise ManifestError("Wanxiang r2v needs 1-5 visual references and at most one first frame")
        return family

    def request_snapshot(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        family = self._validate(shot)
        input_body: dict[str, Any] = {"prompt": shot.prompt}
        if "negative_prompt" in shot.native_options:
            input_body["negative_prompt"] = shot.native_options["negative_prompt"]
        media: list[dict[str, Any]] = []
        transforms: list[dict[str, Any]] = []
        for reference in shot.references:
            if reference.role in {"first_frame", "last_frame", "reference_image"}:
                source, transform = image_reference_url(
                    reference,
                    project_dir / "proxies",
                    provider="wanxiang",
                    max_file_bytes=20 * 1024 * 1024,
                    min_dimension=240,
                    max_dimension=8000,
                    max_aspect_ratio=8,
                )
                if transform:
                    transforms.append(transform)
            else:
                source = self._remote_source(reference)
            if family == "t2v" and reference.role == "reference_audio":
                input_body["audio_url"] = source
                continue
            role = {
                "first_frame": "first_frame",
                "last_frame": "last_frame",
                "base_video": "first_clip",
                "reference_audio": "driving_audio",
                "reference_image": "reference_image",
                "reference_video": "reference_video",
            }[reference.role]
            media.append({"type": role, "url": source})
        voices = shot.native_options.get("reference_voice_urls") or []
        visual_items = [item for item in media if item["type"] in {"reference_image", "reference_video"}]
        if voices:
            if len(voices) != len(visual_items):
                raise ManifestError("Wanxiang reference_voice_urls must align with visual references")
            for item, voice in zip(visual_items, voices, strict=True):
                item["reference_voice"] = voice
        if media:
            input_body["media"] = media
        parameters: dict[str, Any] = {
            "resolution": shot.resolution.upper(),
            "ratio": shot.ratio,
            "duration": shot.duration_sec,
        }
        for key in ("prompt_extend", "watermark", "seed", "shot_type", "audio"):
            if key in shot.native_options:
                parameters[key] = shot.native_options[key]
        return {
            "method": "POST",
            "path": CREATE_PATH,
            "body": {"model": shot.model, "input": input_body, "parameters": parameters},
            "transforms": transforms,
        }

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        candidate = raw.get("output") or raw.get("data")
        output = candidate if isinstance(candidate, dict) else raw
        provider_status = str(output.get("task_status") or output.get("status") or "PENDING").upper()
        status = {
            "PENDING": "queued",
            "RUNNING": "processing",
            "SUCCEEDED": "succeeded",
            "FAILED": "failed",
            "CANCELED": "cancelled",
            "CANCELLED": "cancelled",
        }.get(provider_status, provider_status.lower())
        video_url = output.get("video_url")
        return {
            "id": output.get("task_id") or raw.get("task_id"),
            "task_id": output.get("task_id") or raw.get("task_id"),
            "status": status,
            "model": output.get("model") or raw.get("model"),
            "content": {"video_url": video_url} if video_url else {},
            "usage": raw.get("usage") or {},
            "error": output.get("message") if status == "failed" else None,
            "raw": raw,
        }

    def submit(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        snapshot = self.request_snapshot(shot, project_dir)
        raw = self._request("POST", snapshot["path"], json_body=snapshot["body"], submission=True)
        return self._normalize(raw)

    def get(self, task_id: str, project_dir: Path) -> dict[str, Any]:
        return self._normalize(self._request("GET", f"/api/v1/tasks/{task_id}"))

    def list(self) -> list[dict[str, Any]]:
        raw = self._request("GET", "/api/v1/tasks/")
        return [self._normalize(item) for item in raw.get("data", raw.get("tasks", []))]

    def cancel(self, task_id: str) -> dict[str, Any]:
        raw = self._request("POST", f"/api/v1/tasks/{task_id}/cancel")
        return {"id": task_id, "status": "cancelled", "raw": raw}

    def download(self, task: dict[str, Any], destination: Path) -> Path:
        url = (task.get("content") or {}).get("video_url") or task.get("video_url")
        if not url:
            raise ProviderError("Wanxiang task has no downloadable video URL")
        with httpx.stream("GET", url, timeout=120) as response:
            response.raise_for_status()
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
        return destination
