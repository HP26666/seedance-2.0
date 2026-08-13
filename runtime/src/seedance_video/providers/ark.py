from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx

from seedance_video.auth import get_api_key
from seedance_video.errors import ProviderError, SubmissionUnknownError
from seedance_video.models import ResolvedShot


ARK_FLAGS = {
    "return_last_frame": "--return-last-frame",
    "generate_audio": "--generate-audio",
    "camera_fixed": "--camera-fixed",
    "watermark": "--watermark",
    "draft": "--draft",
    "seed": "--seed",
    "frames": "--frames",
    "priority": "--priority",
    "service_tier": "--service-tier",
    "safety_identifier": "--safety-id",
    "execution_expires_after": "--execution-expires-after",
    "callback_url": "--callback-url",
}
PRICE_ONLY = {"pricing_minimum_tokens", "fps"}


class ArkProvider:
    name = "ark"

    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or os.getenv("ARKCLI_BIN") or "arkcli"

    def _run(self, args: list[str]) -> dict[str, Any]:
        if shutil.which(self.binary) is None:
            raise ProviderError("arkcli not found; install @volcengine/ark-cli or set ARKCLI_BIN")
        env = os.environ.copy()
        api_key = get_api_key("ark", required=False)
        if api_key:
            env["ARK_API_KEY"] = api_key
        completed = subprocess.run(
            [self.binary, *args], capture_output=True, text=True, encoding="utf-8", env=env, check=False
        )
        if completed.returncode:
            message = completed.stderr.strip() or completed.stdout.strip()
            if "timeout" in message.lower() and args and args[0] == "+gen":
                raise SubmissionUnknownError(message)
            raise ProviderError(message or f"arkcli exited with {completed.returncode}")
        try:
            value = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"arkcli returned non-JSON output: {completed.stdout[:500]}") from exc
        return value

    def capabilities(self, model: str | None = None) -> dict[str, Any]:
        if model:
            if model.startswith("ep-"):
                return self._run(["resources", "resolve", model, "--format", "json"])
            return self._run(["models", "get", model, "--transform", "supported_params", "--format", "json"])
        return self._run(["resources", "list", "--modality", "video", "--format", "json"])

    @staticmethod
    def _input(reference: Any) -> str:
        source = (
            f"@{reference.path}" if reference.path else reference.url or reference.resource_id
        )
        role = {
            "first_frame": "first_frame",
            "last_frame": "last_frame",
            "reference_image": "reference_image",
            "reference_video": "reference_video",
            "reference_audio": "reference_audio",
            "base_video": "reference_video",
        }[reference.role]
        return f"{role}:{source}"

    def _args(self, shot: ResolvedShot, project_dir: Path) -> list[str]:
        if shot.operation != "generate":
            raise ProviderError("Ark adapter currently supports generation operations only")
        args = [
            "+gen", "--model", shot.model, "--modality", "video", "--format", "json",
            "--no-open", "--save-to", str(project_dir / "videos"), "--duration", str(shot.duration_sec),
            "--resolution", shot.resolution, "--ratio", shot.ratio,
        ]
        for reference in shot.references:
            args.extend(["--input", self._input(reference)])
        extra_body: dict[str, Any] = {}
        for key, value in shot.native_options.items():
            if key in PRICE_ONLY:
                continue
            flag = ARK_FLAGS.get(key)
            if flag is None:
                extra_body[key] = value
            elif isinstance(value, bool):
                args.extend([flag, "true" if value else "false"])
            else:
                args.extend([flag, str(value)])
        if extra_body:
            args.extend(["--extra-body", json.dumps(extra_body, ensure_ascii=False, separators=(",", ":"))])
        args.append(shot.prompt)
        return args

    def request_snapshot(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        return {"driver": "arkcli", "argv": self._args(shot, project_dir), "credential": "environment"}

    def submit(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]:
        return self._run(self._args(shot, project_dir))

    def get(self, task_id: str, project_dir: Path) -> dict[str, Any]:
        return self._run([
            "gen", "get", task_id, "--format", "json", "--no-open", "--save-to", str(project_dir / "videos")
        ])

    def list(self) -> list[dict[str, Any]]:
        value = self._run(["gen", "list", "--format", "json"])
        return value.get("items", value if isinstance(value, list) else [])

    def cancel(self, task_id: str) -> dict[str, Any]:
        return self._run(["gen", "delete", task_id, "--format", "json"])

    def download(self, task: dict[str, Any], destination: Path) -> Path:
        local = task.get("local_path") or (task.get("local_paths") or [None])[0]
        if local and Path(local).exists():
            source = Path(local)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source.resolve() != destination.resolve():
                shutil.copy2(source, destination)
            return destination
        url = task.get("output_url") or (task.get("content") or {}).get("video_url")
        if not url:
            raise ProviderError("Ark task has no downloadable video URL")
        with httpx.stream("GET", url, timeout=120) as response:
            response.raise_for_status()
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as handle:
                for chunk in response.iter_bytes():
                    handle.write(chunk)
        return destination
