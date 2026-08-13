from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from seedance_video.auth import get_api_key
from seedance_video.errors import ManifestError, ProviderError, SubmissionUnknownError
from seedance_video.materials import minimax_content_url, validate_minimax_references
from seedance_video.models import ResolvedShot


BASE_URL = "https://api.minimaxi.com"
PRICE_ONLY = {"estimated_input_tokens", "estimated_output_tokens"}
ALLOWED_NATIVE = {"callback_url", "aigc_watermark"}


class MiniMaxProvider:
    name = "minimax"

    def __init__(self, client: httpx.Client | None = None, base_url: str = BASE_URL) -> None:
        self._external_client = client is not None
        self.client = client or httpx.Client(base_url=base_url, timeout=httpx.Timeout(60, connect=15))

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {get_api_key('minimax')}", "Content-Type": "application/json"}

    def _request(self, method: str, path: str, *, json_body: Any = None, submission: bool = False) -> Any:
        try:
            response = self.client.request(method, path, headers=self._headers(), json=json_body)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            if submission:
                raise SubmissionUnknownError(f"MiniMax submission timeout: {exc}") from exc
            raise ProviderError(f"MiniMax timeout: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            try:
                detail = exc.response.json()
            except json.JSONDecodeError:
                detail = exc.response.text[:1000]
            raise ProviderError(f"MiniMax HTTP {exc.response.status_code}: {detail}") from exc
        return response.json() if response.content else {}

    def capabilities(self, model: str | None = None) -> dict[str, Any]:
        return {
            "provider": "minimax",
            "base_url": BASE_URL,
            "models": ["MiniMax-H3"],
            "operations": ["generate", "context_ir", "regenerate"],
            "resolution": ["768P", "2K"],
            "duration_sec": {"min": 4, "max": 15},
            "ratio": ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
        }

    @staticmethod
    def _validate(shot: ResolvedShot) -> None:
        if shot.model != "MiniMax-H3":
            raise ManifestError("MiniMax V2 currently supports model MiniMax-H3")
        if not 4 <= shot.duration_sec <= 15:
            raise ManifestError("MiniMax duration must be an integer from 4 to 15 seconds")
        if shot.resolution.upper() not in {"768P", "2K"}:
            raise ManifestError("MiniMax resolution must be 768P or 2K")
        if len(shot.prompt) > 7000:
            raise ManifestError("MiniMax text prompt must not exceed 7000 characters")
        validate_minimax_references(shot.references)
        unknown = sorted(set(shot.native_options).difference(ALLOWED_NATIVE | PRICE_ONLY | {"source_task_id"}))
        if unknown:
            raise ManifestError(f"Unsupported MiniMax native options: {', '.join(unknown)}")

    def request_snapshot(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        self._validate(shot)
        content, transforms = self._content(shot, project_dir, force_proxy=False)
        body: dict[str, Any]
        if shot.operation == "regenerate" and shot.native_options.get("source_task_id"):
            body = {
                "model": shot.model,
                "source_task_id": shot.native_options["source_task_id"],
                "resolution": "2K",
            }
        else:
            body = {"model": shot.model, "content": content, "duration": shot.duration_sec, "ratio": shot.ratio}
            if shot.operation != "context_ir":
                body["resolution"] = shot.resolution.upper()
            if shot.operation == "regenerate":
                body.pop("duration", None)
                body.pop("ratio", None)
                body["resolution"] = "2K"
        for key in ALLOWED_NATIVE:
            if key in shot.native_options:
                body[key] = shot.native_options[key]
        encoded_size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
        if encoded_size > 64 * 1024 * 1024:
            content, transforms = self._content(shot, project_dir, force_proxy=True)
            if "content" in body:
                body["content"] = content
            encoded_size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
            if encoded_size > 64 * 1024 * 1024:
                raise ManifestError("MiniMax request body remains over 64 MB after proxies; use public URLs")
        return {"method": "POST", "path": self._path(shot.operation), "body": body, "transforms": transforms}

    @staticmethod
    def _content(
        shot: ResolvedShot, project_dir: Path, force_proxy: bool
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        content: list[dict[str, Any]] = [{"type": "text", "text": shot.prompt}]
        transforms: list[dict[str, Any]] = []
        for reference in shot.references:
            url, transform = minimax_content_url(
                reference, project_dir / "proxies", force_proxy=force_proxy
            )
            if transform:
                transforms.append(transform)
            kind = (
                "image_url" if reference.role in ("first_frame", "last_frame", "reference_image")
                else "video_url" if reference.role in ("reference_video", "base_video")
                else "audio_url"
            )
            content.append({"type": kind, kind: {"url": url}, "role": reference.role})
        return content, transforms

    @staticmethod
    def _path(operation: str) -> str:
        return {
            "generate": "/v2/video_generation",
            "context_ir": "/v2/h3_context_ir",
            "regenerate": "/v2/video_regeneration",
        }[operation]

    @staticmethod
    def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
        """Normalize both flat mock responses and MiniMax V2's nested task response."""
        nested = raw.get("task")
        task = nested if isinstance(nested, dict) else raw
        provider_status = str(task.get("status") or raw.get("status") or "queued").lower()
        status = {
            "pending": "queued",
            "queued": "queued",
            "submitted": "queued",
            "running": "running",
            "processing": "processing",
            "success": "succeeded",
            "succeeded": "succeeded",
            "failed": "failed",
            "cancelled": "cancelled",
            "canceled": "cancelled",
        }.get(provider_status, provider_status)
        content = task.get("content") or raw.get("content") or {}
        task_id = task.get("id") or task.get("task_id") or raw.get("id") or raw.get("task_id")
        error = (
            task.get("error")
            or task.get("error_message")
            or raw.get("error")
            or raw.get("error_message")
        )
        return {
            "id": task_id,
            "task_id": task_id,
            "status": status,
            "model": task.get("model") or raw.get("model"),
            "content": content if isinstance(content, dict) else {},
            "usage": task.get("usage") or raw.get("usage") or {},
            "error": error,
            "raw": raw,
        }

    def submit(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        snapshot = self.request_snapshot(shot, project_dir)
        return self._normalize(
            self._request("POST", snapshot["path"], json_body=snapshot["body"], submission=True)
        )

    def get(self, task_id: str, project_dir: Path) -> dict[str, Any]:
        return self._normalize(self._request("GET", f"/v2/query/video_generation/{task_id}"))

    def list(self) -> list[dict[str, Any]]:
        value = self._request("GET", "/v2/query/video_generation")
        nested = value.get("data") if isinstance(value.get("data"), dict) else {}
        items = value.get("tasks") or value.get("items") or nested.get("tasks") or nested.get("items") or []
        return [self._normalize(item) for item in items]

    def cancel(self, task_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/v2/video_generation/{task_id}")

    def download(self, task: dict[str, Any], destination: Path) -> Path:
        content = task.get("content") or {}
        url = content.get("video_url") or content.get("url") or task.get("video_url")
        if not url:
            raise ProviderError("MiniMax task has no downloadable video URL")
        with httpx.stream("GET", url, timeout=120) as response:
            response.raise_for_status()
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
        return destination
