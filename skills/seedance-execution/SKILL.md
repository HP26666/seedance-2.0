---
name: seedance-execution
description: "This skill should be used when the user wants Codex to execute, price, resume, download, cancel, retry, or finalize video jobs through the local Ark, MiniMax, Wanxiang, Vidu, or Kling MCP runtime, including mixed-provider YAML projects and project-state handoff."
license: MIT
metadata:
  version: "6.7.0"
  updated: "2026-08-13"
  parent: "seedance-20"
  repository: "https://github.com/Emily2040/seedance-2.0"
---

# seedance-execution

Use the local `seedance_video` MCP server for paid execution. Keep creative direction, prompt compilation, continuity, and review in the existing Seedance skills.

## Intent

Turn an approved creative package into auditable provider tasks and a delivery-ready local master while keeping every paid action explicit, recoverable, and budget-bound.

## Safety Contract

1. Never infer a provider or model. Every resolved shot must explicitly contain both.
2. Call `video_validate_project`, then `video_prepare_batch`. Show the user the per-shot estimate, total, warnings, and budget before any paid task.
3. Call `video_submit_batch` only after the user explicitly confirms that prepared batch. The approval ID is a technical integrity token, not user consent.
4. A retry creates a new paid task. Call `video_retry_batch`, show the new estimate, and obtain a new confirmation.
5. For `submission_unknown`, call `video_sync_project`; never submit the shot again while reconciliation remains ambiguous.
6. Do not put API keys in prompts, manifests, command arguments, logs, or chat. Direct the user to `seedance-video auth set <provider>`; Kling requires separate `access_key` and `secret_key` fields.
7. Kling estimates must have a user-level RMB-per-credit override. Never guess that conversion from a public credit package.

## Execution Workflow

1. If the source is a Skill OS `project-state.json`, call `video_manifest_from_project_state`, then let the user or the prompt skill complete any TODO prompt and choose each provider/model.
2. Call `video_capabilities` for model discovery. For Ark, use a full version model ID or Endpoint and respect returned `supported_params`; for every provider, keep the model explicit.
3. Call `video_validate_project` and repair all schema, native-option, reference-mode, file, duration, and request-size errors.
4. Call `video_prepare_batch`. Report `approval_id`, each `costs[]` line, `total_estimated_cost_rmb`, `budget_rmb`, stale-price warnings, and that actual cost is unknown until provider usage or billing exists.
5. After explicit confirmation, call `video_submit_batch` once.
6. Call `video_sync_project` until tasks are terminal. Successful tasks are downloaded, hashed, and given a tail frame automatically.
7. Use the previous clip's recorded `last_frame_path` as the next shot's `first_frame` only when the continuity plan calls for tail-frame continuation; changing a manifest invalidates the prior approval.
8. Call `video_finalize` after all timeline clips are downloaded. Return the final MP4 path, SHA-256, duration, codecs, dimensions, and cost-report path.

## Operational Tools

- `video_project_status`: read the durable local ledger without polling.
- `video_cancel_task`: cancel one recorded provider task.
- `video_retry_batch`: prepare, but never auto-submit, failed or cancelled shots.
- `video_finalize`: normalize audio and video, apply hard cuts or crossfades, include an existing SRT when configured, and run ffprobe QC.

When the local MCP server is unavailable, explain that this skill depends on the repository's `runtime/` and ask the user to run `uv run seedance-video codex install` there. Do not replace execution with an unverified community endpoint.
