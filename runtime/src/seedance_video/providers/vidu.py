from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from seedance_video.auth import get_api_key
from seedance_video.errors import ManifestError, ProviderError, SubmissionUnknownError
from seedance_video.materials import image_reference_url
from seedance_video.models import ResolvedShot


BASE_URL = "https://api.vidu.cn"
ALLOWED_NATIVE = {
    "audio",
    "audio_type",
    "seed",
    "is_rec",
    "off_peak",
    "watermark",
    "payload",
    "callback_url",
    "auto_subjects",
    "meta_data",
}
Q3_STANDARD = {"viduq3-pro", "viduq3-turbo", "viduq3-pro-fast"}
Q3_REFERENCE = {"viduq3", "viduq3-turbo"}


class ViduProvider:
    name = "vidu"

    def __init__(self, client: httpx.Client | None = None, base_url: str = BASE_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(base_url=self.base_url, timeout=httpx.Timeout(60, connect=15))

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Token {get_api_key('vidu')}", "Content-Type": "application/json"}

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: Any = None,
        submission: bool = False,
    ) -> dict[str, Any]:
        try:
            response = self.client.request(
                method, path, headers=self._headers(), json=json_body, params=params
            )
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            if submission:
                raise SubmissionUnknownError(f"Vidu submission timeout: {exc}") from exc
            raise ProviderError(f"Vidu timeout: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            try:
                detail: Any = exc.response.json()
            except json.JSONDecodeError:
                detail = exc.response.text[:1000]
            raise ProviderError(f"Vidu HTTP {exc.response.status_code}: {detail}") from exc
        return response.json() if response.content else {}

    def capabilities(self, model: str | None = None) -> dict[str, Any]:
        return {
            "provider": self.name,
            "base_url": self.base_url,
            "models": {
                "viduq3-pro": ["text_to_video", "image_to_video", "first_last_frame"],
                "viduq3-turbo": [
                    "text_to_video",
                    "image_to_video",
                    "first_last_frame",
                    "reference_image",
                ],
                "viduq3": ["reference_image"],
            },
            "operations": ["generate"],
            "resolution": ["540p", "720p", "1080p"],
            "duration_sec": {"standard": [1, 16], "reference": [3, 16]},
            "ratio": ["16:9", "9:16", "3:4", "4:3", "1:1"],
            "request_body_max_bytes": 20 * 1024 * 1024,
            "selected_model": model,
        }

    def _mode(self, shot: ResolvedShot) -> str:
        if shot.operation != "generate":
            raise ManifestError("Vidu adapter supports generate operations only")
        roles = [reference.role for reference in shot.references]
        if any(role in {"reference_video", "reference_audio", "base_video"} for role in roles):
            raise ManifestError("Vidu Q3 adapter currently accepts image references only")
        if roles.count("first_frame") > 1 or roles.count("last_frame") > 1:
            raise ManifestError("Vidu accepts at most one first frame and one last frame")
        if roles.count("last_frame") and not roles.count("first_frame"):
            raise ManifestError("Vidu last_frame requires first_frame")
        frame_mode = any(role in {"first_frame", "last_frame"} for role in roles)
        reference_mode = any(role == "reference_image" for role in roles)
        if frame_mode and reference_mode:
            raise ManifestError("Vidu frame mode and reference mode are mutually exclusive")
        if reference_mode:
            if shot.model not in Q3_REFERENCE:
                raise ManifestError("Vidu Q3 reference mode requires viduq3 or viduq3-turbo")
            if not 1 <= roles.count("reference_image") <= 7:
                raise ManifestError("Vidu Q3 reference mode requires 1-7 reference images")
            if not 3 <= shot.duration_sec <= 16:
                raise ManifestError("Vidu Q3 reference duration must be 3-16 seconds")
            return "reference"
        if shot.model not in Q3_STANDARD:
            raise ManifestError("Vidu standard generation requires a Q3 Pro/Turbo model")
        if not 1 <= shot.duration_sec <= 16:
            raise ManifestError("Vidu Q3 duration must be 1-16 seconds")
        if roles.count("first_frame") and roles.count("last_frame"):
            return "first_last"
        if roles.count("first_frame"):
            return "image"
        if roles:
            raise ManifestError("Unsupported Vidu reference combination")
        return "text"

    def request_snapshot(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        mode = self._mode(shot)
        if len(shot.prompt) > 5000:
            raise ManifestError("Vidu prompt must not exceed 5000 characters")
        if shot.resolution.lower() not in {"540p", "720p", "1080p"}:
            raise ManifestError("Vidu resolution must be 540p, 720p, or 1080p")
        unknown = sorted(set(shot.native_options).difference(ALLOWED_NATIVE))
        if unknown:
            raise ManifestError(f"Unsupported Vidu native options: {', '.join(unknown)}")
        transforms: list[dict[str, Any]] = []
        images: list[str] = []
        for reference in shot.references:
            source, transform = image_reference_url(
                reference,
                project_dir / "proxies",
                provider="vidu",
                max_file_bytes=50 * 1024 * 1024,
                max_body_bytes=20 * 1024 * 1024,
                min_dimension=128,
                max_aspect_ratio=4,
            )
            images.append(source)
            if transform:
                transforms.append(transform)
        body: dict[str, Any] = {
            "model": shot.model,
            "prompt": shot.prompt,
            "duration": shot.duration_sec,
            "resolution": shot.resolution.lower(),
        }
        if mode in {"text", "reference"}:
            body["aspect_ratio"] = shot.ratio
        if mode == "reference":
            body["subjects"] = [
                {"name": str(index), "images": [source]}
                for index, source in enumerate(images, start=1)
            ]
        elif images:
            body["images"] = images
        for key in ALLOWED_NATIVE:
            if key in shot.native_options:
                body[key] = shot.native_options[key]
        path = {
            "text": "/ent/v2/text2video",
            "image": "/ent/v2/img2video",
            "first_last": "/ent/v2/start-end2video",
            "reference": "/ent/v2/reference2video",
        }[mode]
        encoded_size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
        if encoded_size > 20 * 1024 * 1024:
            raise ManifestError("Vidu request body exceeds 20 MB; use public image URLs")
        return {"method": "POST", "path": path, "body": body, "transforms": transforms}

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        state = str(raw.get("state") or raw.get("status") or "created").lower()
        status = {
            "created": "queued",
            "queueing": "queued",
            "processing": "processing",
            "success": "succeeded",
            "failed": "failed",
            "cancelled": "cancelled",
            "canceled": "cancelled",
        }.get(state, state)
        creations = raw.get("creations") or []
        first = creations[0] if creations else {}
        credits = raw.get("credits")
        usage: dict[str, Any] = {}
        if credits is not None:
            actual_cost = Decimal(str(credits)) * Decimal("0.03125")
            usage = {
                "credits": credits,
                "actual_cost_rmb": format(actual_cost.normalize(), "f"),
            }
        return {
            "id": raw.get("id") or raw.get("task_id"),
            "task_id": raw.get("task_id") or raw.get("id"),
            "status": status,
            "model": raw.get("model"),
            "content": {"video_url": first.get("url")} if first.get("url") else {},
            "usage": usage,
            "error": raw.get("message") or raw.get("err_code") if status == "failed" else None,
            "raw": raw,
        }

    def submit(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        snapshot = self.request_snapshot(shot, project_dir)
        return self._normalize(
            self._request("POST", snapshot["path"], json_body=snapshot["body"], submission=True)
        )

    def get(self, task_id: str, project_dir: Path) -> dict[str, Any]:
        return self._normalize(self._request("GET", f"/ent/v2/tasks/{task_id}/creations"))

    def list(self) -> list[dict[str, Any]]:
        raw = self._request("GET", "/ent/v2/tasks")
        return [self._normalize(item) for item in raw.get("tasks", [])]

    def cancel(self, task_id: str) -> dict[str, Any]:
        raw = self._request("POST", f"/ent/v2/tasks/{task_id}/cancel", json_body={"id": task_id})
        return {"id": task_id, "status": "cancelled", "raw": raw}

    def download(self, task: dict[str, Any], destination: Path) -> Path:
        url = (task.get("content") or {}).get("video_url") or task.get("video_url")
        if not url:
            raise ProviderError("Vidu task has no downloadable video URL")
        with httpx.stream("GET", url, timeout=120) as response:
            response.raise_for_status()
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
        return destination
