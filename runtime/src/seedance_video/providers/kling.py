from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import jwt

from seedance_video.auth import get_credential
from seedance_video.errors import ManifestError, ProviderError, SubmissionUnknownError
from seedance_video.materials import image_reference_url
from seedance_video.models import ResolvedShot


BASE_URL = "https://api-beijing.klingai.com"
ALLOWED_NATIVE = {
    "negative_prompt",
    "mode",
    "sound",
    "multi_shot",
    "shot_type",
    "callback_url",
    "external_task_id",
    "watermark_info",
    "cfg_scale",
    "camera_control",
    "voice_list",
}
ROUTES = ("text2video", "image2video", "omni-video")


class KlingProvider:
    name = "kling"

    def __init__(self, client: httpx.Client | None = None, base_url: str = BASE_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(base_url=self.base_url, timeout=httpx.Timeout(60, connect=15))

    @staticmethod
    def _token() -> str:
        access_key = get_credential("kling", "access_key")
        secret_key = get_credential("kling", "secret_key")
        now = int(time.time())
        return jwt.encode(
            {"iss": access_key, "exp": now + 1800, "nbf": now - 5},
            secret_key,
            algorithm="HS256",
            headers={"typ": "JWT", "alg": "HS256"},
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: Any = None,
        submission: bool = False,
        not_found_none: bool = False,
    ) -> dict[str, Any] | None:
        try:
            response = self.client.request(
                method, path, headers=self._headers(), json=json_body, params=params
            )
            if not_found_none and response.status_code == 404:
                return None
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            if submission:
                raise SubmissionUnknownError(f"Kling submission timeout: {exc}") from exc
            raise ProviderError(f"Kling timeout: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            try:
                detail: Any = exc.response.json()
            except json.JSONDecodeError:
                detail = exc.response.text[:1000]
            raise ProviderError(f"Kling HTTP {exc.response.status_code}: {detail}") from exc
        return response.json() if response.content else {}

    def capabilities(self, model: str | None = None) -> dict[str, Any]:
        return {
            "provider": self.name,
            "base_url": self.base_url,
            "models": {
                "kling-v3": ["text_to_video", "image_to_video", "first_last_frame", "native_audio"],
                "kling-v3-omni": ["omni_video", "image_reference", "first_last_frame", "native_audio"],
            },
            "operations": ["generate"],
            "resolution": ["720p", "1080p", "4k"],
            "duration_sec": {"min": 3, "max": 15},
            "pricing": "credits are estimated; local RMB-per-credit override is required",
            "cancel": False,
            "selected_model": model,
        }

    def _validate(self, shot: ResolvedShot) -> str:
        if shot.operation != "generate":
            raise ManifestError("Kling adapter supports generate operations only")
        if shot.model not in {"kling-v3", "kling-v3-omni"}:
            raise ManifestError("Kling adapter currently supports kling-v3 and kling-v3-omni")
        if not 3 <= shot.duration_sec <= 15:
            raise ManifestError("Kling V3 duration must be 3-15 seconds")
        if shot.resolution.lower() not in {"720p", "1080p", "4k"}:
            raise ManifestError("Kling resolution must be 720p, 1080p, or 4k")
        if len(shot.prompt) > 2500:
            raise ManifestError("Kling prompt must not exceed 2500 characters")
        unknown = sorted(set(shot.native_options).difference(ALLOWED_NATIVE))
        if unknown:
            raise ManifestError(f"Unsupported Kling native options: {', '.join(unknown)}")
        roles = [reference.role for reference in shot.references]
        if any(role in {"reference_video", "reference_audio", "base_video"} for role in roles):
            raise ManifestError("Kling adapter currently accepts image references only")
        if roles.count("first_frame") > 1 or roles.count("last_frame") > 1:
            raise ManifestError("Kling accepts at most one first frame and one last frame")
        if roles.count("last_frame") and not roles.count("first_frame"):
            raise ManifestError("Kling last_frame requires first_frame")
        if shot.model == "kling-v3-omni":
            if len(roles) > 10:
                raise ManifestError("Kling Omni image_list accepts at most 10 images")
            return "omni-video"
        if any(role == "reference_image" for role in roles):
            raise ManifestError("Kling generic image references require model kling-v3-omni")
        return "image2video" if roles else "text2video"

    def request_snapshot(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        route = self._validate(shot)
        resolution_mode = {"720p": "std", "1080p": "pro", "4k": "4k"}[shot.resolution.lower()]
        selected_mode = str(shot.native_options.get("mode", resolution_mode)).lower()
        if selected_mode != resolution_mode:
            raise ManifestError(
                f"Kling resolution {shot.resolution} conflicts with native mode {selected_mode}"
            )
        body: dict[str, Any] = {
            "model_name": shot.model,
            "prompt": shot.prompt,
            "mode": selected_mode,
            "duration": shot.duration_sec,
            "sound": "on" if self._sound_enabled(shot.native_options.get("sound", False)) else "off",
        }
        if route == "text2video":
            body["aspect_ratio"] = shot.ratio
        transforms: list[dict[str, Any]] = []
        images: list[tuple[str, str]] = []
        for reference in shot.references:
            source, transform = image_reference_url(
                reference,
                project_dir / "proxies",
                provider="kling",
                max_file_bytes=10 * 1024 * 1024,
            )
            images.append((reference.role, source))
            if transform:
                transforms.append(transform)
        if route == "image2video":
            first = next((source for role, source in images if role == "first_frame"), None)
            last = next((source for role, source in images if role == "last_frame"), None)
            if first:
                body["image"] = first
            if last:
                body["image_tail"] = last
        elif route == "omni-video" and images:
            body["image_list"] = [
                {
                    "image_url": source,
                    **({"type": role} if role in {"first_frame", "last_frame"} else {}),
                }
                for role, source in images
            ]
            body["aspect_ratio"] = shot.ratio
        for key in ALLOWED_NATIVE:
            if key in {"mode", "sound"}:
                continue
            if key in shot.native_options:
                body[key] = shot.native_options[key]
        return {
            "method": "POST",
            "path": f"/v1/videos/{route}",
            "body": body,
            "transforms": transforms,
        }

    @staticmethod
    def _sound_enabled(value: Any) -> bool:
        if isinstance(value, str):
            return value.strip().lower() in {"on", "true", "1", "yes", "audio"}
        return bool(value)

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        data = raw.get("data") or raw
        provider_status = str(data.get("task_status") or data.get("status") or "submitted").lower()
        status = {
            "submitted": "queued",
            "processing": "processing",
            "succeed": "succeeded",
            "succeeded": "succeeded",
            "failed": "failed",
            "cancelled": "cancelled",
        }.get(provider_status, provider_status)
        result = data.get("task_result") or {}
        videos = result.get("videos") or data.get("videos") or []
        first = videos[0] if videos else {}
        credits = data.get("final_unit_deduction")
        usage = {"credits": credits} if credits is not None else {}
        return {
            "id": data.get("task_id") or data.get("id"),
            "task_id": data.get("task_id") or data.get("id"),
            "status": status,
            "model": data.get("model_name") or data.get("model"),
            "content": {"video_url": first.get("url")} if first.get("url") else {},
            "usage": usage,
            "error": data.get("task_status_msg") if status == "failed" else None,
            "raw": raw,
        }

    def submit(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        snapshot = self.request_snapshot(shot, project_dir)
        raw = self._request("POST", snapshot["path"], json_body=snapshot["body"], submission=True)
        assert raw is not None
        return self._normalize(raw)

    def get(self, task_id: str, project_dir: Path) -> dict[str, Any]:
        for route in ROUTES:
            raw = self._request("GET", f"/v1/videos/{route}/{task_id}", not_found_none=True)
            if raw is not None:
                return self._normalize(raw)
        raise ProviderError(f"Kling task not found: {task_id}")

    def list(self) -> list[dict[str, Any]]:
        tasks: list[dict[str, Any]] = []
        for route in ROUTES:
            raw = self._request("GET", f"/v1/videos/{route}", not_found_none=True)
            if raw is None:
                continue
            data = raw.get("data") or raw
            items = data.get("tasks") or data.get("task_info") or data.get("items") or []
            tasks.extend(self._normalize({"data": item}) for item in items)
        return tasks

    def cancel(self, task_id: str) -> dict[str, Any]:
        raise ProviderError("Kling video API does not expose a documented cancellation endpoint")

    def download(self, task: dict[str, Any], destination: Path) -> Path:
        url = (task.get("content") or {}).get("video_url") or task.get("video_url")
        if not url:
            raise ProviderError("Kling task has no downloadable video URL")
        with httpx.stream("GET", url, timeout=120) as response:
            response.raise_for_status()
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
        return destination
