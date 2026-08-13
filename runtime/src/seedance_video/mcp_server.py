from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from .engine import VideoEngine
from .manifest import manifest_from_project_state
from .workspace import (
    apply_migration,
    create_project,
    default_ai_video_root,
    import_asset,
    migration_preview,
    recover_legacy_records,
    rebuild_asset_index,
    rollback_migration,
)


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
    """Build a material package from the one accepted take for every manifest clip."""
    return engine().finalize(Path(manifest_path))


@mcp.tool()
def video_review_take(
    project_id: str,
    take_id: str,
    verdict: str,
    reason: str = "",
    observed_start_state: dict[str, Any] | None = None,
    observed_end_state: dict[str, Any] | None = None,
    accepted_deviations: list[str] | None = None,
) -> dict[str, Any]:
    """Append a take review and update the clip's single current accepted selection."""
    return engine().review_take(
        project_id,
        take_id,
        verdict,
        reason,
        observed_start_state,
        observed_end_state,
        accepted_deviations,
    )


@mcp.tool()
def video_take_history(project_id: str, clip_id: str | None = None) -> dict[str, Any]:
    """Return immutable review history and current accepted selections."""
    return engine().take_history(project_id, clip_id)


@mcp.tool()
def video_build_package(
    manifest_path: str,
    sync_summary: bool = False,
    clip_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Build a hash-indexed package from accepted takes and optionally sync the summary copy."""
    return engine().build_package(Path(manifest_path), sync_summary, clip_ids)


@mcp.tool()
def video_verify_package(package_root: str) -> dict[str, Any]:
    """Verify every packaged file against package-index.json."""
    return engine().verify_package(Path(package_root))


@mcp.tool()
def video_project_init(
    project_kind: str,
    project_date: str,
    project_name: str,
    project_id: str,
    max_cost_rmb: str = "100",
    ai_video_root: str | None = None,
) -> dict[str, Any]:
    """Create a formal or test project under the existing AI视频 top-level taxonomy."""
    if project_kind not in {"formal", "test"}:
        raise ValueError("project_kind must be formal or test")
    return create_project(
        Path(ai_video_root) if ai_video_root else default_ai_video_root(),
        project_kind,  # type: ignore[arg-type]
        project_date,
        project_name,
        project_id,
        max_cost_rmb,
    )


@mcp.tool()
def video_import_asset(project_root: str, source_path: str, asset_type: str) -> dict[str, Any]:
    """Copy one reference or prompt into its project category without overwriting content."""
    return import_asset(Path(project_root), Path(source_path), asset_type)


@mcp.tool()
def video_rebuild_asset_index(project_root: str) -> dict[str, Any]:
    """Hash project files and rebuild the local asset index."""
    return rebuild_asset_index(Path(project_root))


@mcp.tool()
def video_migration_preview(source_root: str, target_root: str) -> dict[str, Any]:
    """Plan a legacy project migration without moving files."""
    return migration_preview(Path(source_root), Path(target_root))


@mcp.tool()
def video_migration_apply(source_root: str, target_root: str) -> dict[str, Any]:
    """Apply a conflict-free previewed migration and write rollback mapping."""
    return apply_migration(Path(source_root), Path(target_root))


@mcp.tool()
def video_migration_rollback(rollback_path: str) -> dict[str, Any]:
    """Restore migrated entries in reverse order without overwriting source files."""
    return rollback_migration(Path(rollback_path))


@mcp.tool()
def video_recover_legacy(project_manifest: str) -> dict[str, Any]:
    """Import migrated legacy task ledgers and derived videos without inferring acceptance."""
    return recover_legacy_records(Path(project_manifest))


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
