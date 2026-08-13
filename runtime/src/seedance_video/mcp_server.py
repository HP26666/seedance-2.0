from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from .engine import VideoEngine
from .manifest import manifest_from_project_state


mcp = MCPServer(
    "seedance-video",
    instructions=(
        "Validate and prepare a batch before any paid submission. Never infer providers or models. "
        "video_submit_batch requires the unchanged approval_id returned by video_prepare_batch."
    ),
)


def engine() -> VideoEngine:
    return VideoEngine()


@mcp.tool()
def video_capabilities(provider: str | None = None, model: str | None = None) -> dict[str, Any]:
    """Return current provider or exact-model capabilities without creating a paid task."""
    return engine().capabilities(provider, model)


@mcp.tool()
def video_validate_project(manifest_path: str) -> dict[str, Any]:
    """Validate a YAML/JSON project and render provider request snapshots without submitting."""
    return engine().validate_project(Path(manifest_path))


@mcp.tool()
def video_prepare_batch(manifest_path: str, clip_ids: list[str] | None = None) -> dict[str, Any]:
    """Estimate exact selected shots and return a manifest/price/budget-bound approval ID."""
    return engine().prepare_batch(Path(manifest_path), clip_ids).model_dump(mode="json")


@mcp.tool()
def video_submit_batch(manifest_path: str, approval_id: str) -> dict[str, Any]:
    """Consume one unchanged approval ID and create the paid provider tasks exactly once."""
    return engine().submit_batch(Path(manifest_path), approval_id)


@mcp.tool()
def video_project_status(project_id: str) -> dict[str, Any]:
    """Read the durable local task and cost ledger without polling providers."""
    return engine().project_status(project_id)


@mcp.tool()
def video_sync_project(project_id: str) -> dict[str, Any]:
    """Poll non-terminal tasks once, download completed videos, hash them, and extract tail frames."""
    return engine().sync_project(project_id)


@mcp.tool()
def video_retry_batch(manifest_path: str, clip_ids: list[str] | None = None) -> dict[str, Any]:
    """Prepare a new paid approval for failed/cancelled shots; this never submits automatically."""
    return engine().retry_batch(Path(manifest_path), clip_ids).model_dump(mode="json")


@mcp.tool()
def video_cancel_task(project_id: str, task_id: str) -> dict[str, Any]:
    """Cancel one recorded provider task."""
    return engine().cancel_task(project_id, task_id)


@mcp.tool()
def video_finalize(manifest_path: str) -> dict[str, Any]:
    """Normalize, cut/crossfade, subtitle when configured, and QC the final MP4."""
    return engine().finalize(Path(manifest_path))


@mcp.tool()
def video_manifest_from_project_state(
    project_state_path: str,
    provider: str,
    model: str,
    max_cost_rmb: str,
) -> dict[str, Any]:
    """Create an in-memory execution-manifest draft from the existing Skill OS project-state."""
    return manifest_from_project_state(Path(project_state_path), provider, model, max_cost_rmb)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
