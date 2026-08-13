from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from seedance_video.models import ResolvedShot


class VideoProvider(Protocol):
    name: str

    def capabilities(self, model: str | None = None) -> dict[str, Any]: ...

    def request_snapshot(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]: ...

    def submit(self, shot: ResolvedShot, project_dir: Path) -> dict[str, Any]: ...

    def get(self, task_id: str, project_dir: Path) -> dict[str, Any]: ...

    def list(self) -> list[dict[str, Any]]: ...

    def cancel(self, task_id: str) -> dict[str, Any]: ...

    def download(self, task: dict[str, Any], destination: Path) -> Path: ...
