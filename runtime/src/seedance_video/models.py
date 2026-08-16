from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .errors import ManifestError


ProviderName = Literal["ark", "minimax", "wanxiang", "vidu", "kling", "dreamina"]
ProjectKind = Literal["formal", "test"]
ReferenceRole = Literal[
    "first_frame",
    "last_frame",
    "reference_image",
    "reference_video",
    "reference_audio",
    "base_video",
]

COMMON_FIELDS = {
    "provider",
    "model",
    "prompt",
    "prompt_file",
    "duration_sec",
    "resolution",
    "ratio",
    "references",
    "operation",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Reference(StrictModel):
    role: ReferenceRole
    path: Path | None = None
    url: str | None = None
    resource_id: str | None = None
    duration_sec: Decimal | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def one_source(self) -> "Reference":
        count = sum(value is not None for value in (self.path, self.url, self.resource_id))
        if count != 1:
            raise ValueError("reference requires exactly one of path, url, resource_id")
        if self.url is not None and not self.url.startswith(("http://", "https://", "data:", "oss://")):
            raise ValueError("reference URL must use http, https, data, or oss")
        return self


class NativeOptions(StrictModel):
    ark: dict[str, Any] = Field(default_factory=dict)
    minimax: dict[str, Any] = Field(default_factory=dict)
    wanxiang: dict[str, Any] = Field(default_factory=dict)
    vidu: dict[str, Any] = Field(default_factory=dict)
    kling: dict[str, Any] = Field(default_factory=dict)
    dreamina: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def reject_common_field_overrides(self) -> "NativeOptions":
        for provider, values in (
            ("ark", self.ark),
            ("minimax", self.minimax),
            ("wanxiang", self.wanxiang),
            ("vidu", self.vidu),
            ("kling", self.kling),
            ("dreamina", self.dreamina),
        ):
            conflicts = sorted(COMMON_FIELDS.intersection(values))
            if conflicts:
                raise ValueError(
                    f"native_options.{provider} conflicts with common fields: {', '.join(conflicts)}"
                )
        return self


class ShotDefaults(StrictModel):
    provider: ProviderName | None = None
    model: str | None = None
    duration_sec: int | None = Field(default=None, ge=1, le=60)
    resolution: str | None = None
    ratio: str | None = None
    native_options: NativeOptions = Field(default_factory=NativeOptions)


class Shot(StrictModel):
    clip_id: str = Field(min_length=1, max_length=256, pattern=r"\S")
    parent_clip_id: str | None = None
    source_take_id: str | None = None
    reference_tags: list[str] = Field(default_factory=list)
    continuity_context: dict[str, Any] = Field(default_factory=dict)
    provider: ProviderName | None = None
    model: str | None = None
    operation: Literal["generate", "context_ir", "regenerate"] = "generate"
    prompt: str | None = None
    prompt_file: Path | None = None
    duration_sec: int | None = Field(default=None, ge=1, le=60)
    resolution: str | None = None
    ratio: str | None = None
    references: list[Reference] = Field(default_factory=list)
    native_options: NativeOptions = Field(default_factory=NativeOptions)

    @model_validator(mode="after")
    def prompt_contract(self) -> "Shot":
        if self.prompt is not None and self.prompt_file is not None:
            raise ValueError("prompt and prompt_file are mutually exclusive")
        if self.operation == "generate" and self.prompt is None and self.prompt_file is None:
            raise ValueError("generate shot requires prompt or prompt_file")
        return self


class Budget(StrictModel):
    max_cost_rmb: Decimal = Field(gt=0)


class OutputProfile(StrictModel):
    width: int = Field(default=1920, ge=16, le=7680)
    height: int = Field(default=1080, ge=16, le=7680)
    fps: Decimal = Field(default=Decimal("24"), gt=0, le=120)
    video_codec: str = "libx264"
    audio_codec: str = "aac"
    audio_sample_rate: int = Field(default=48000, ge=8000, le=192000)
    pixel_format: str = "yuv420p"
    crf: int = Field(default=18, ge=0, le=51)
    subtitle_mode: Literal["none", "mux", "burn"] = "none"


class TimelineItem(StrictModel):
    clip_id: str
    trim_in_sec: Decimal = Field(default=Decimal("0"), ge=0)
    trim_out_sec: Decimal | None = Field(default=None, gt=0)
    transition: Literal["cut", "crossfade"] = "cut"
    transition_duration_sec: Decimal = Field(default=Decimal("0.5"), gt=0, le=5)


class VideoProject(StrictModel):
    schema_version: str = "1.0"
    project_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    project_kind: ProjectKind | None = None
    project_date: str | None = Field(default=None, pattern=r"^\d{8}$")
    project_name: str | None = Field(default=None, min_length=1, max_length=128)
    project_root: Path | None = None
    delivery_root: Path | None = None
    project_state: Path | None = None
    budget: Budget
    output_profile: OutputProfile = Field(default_factory=OutputProfile)
    defaults: ShotDefaults = Field(default_factory=ShotDefaults)
    shots: list[Shot] = Field(min_length=1)
    timeline: list[TimelineItem] = Field(default_factory=list)
    subtitle_file: Path | None = None

    @model_validator(mode="after")
    def unique_and_referenced_clips(self) -> "VideoProject":
        ids = [shot.clip_id for shot in self.shots]
        if len(ids) != len(set(ids)):
            raise ValueError("shot clip_id values must be unique")
        if self.timeline:
            unknown = sorted({item.clip_id for item in self.timeline}.difference(ids))
            if unknown:
                raise ValueError(f"timeline references unknown clips: {', '.join(unknown)}")
        return self


class ResolvedShot(StrictModel):
    clip_id: str
    parent_clip_id: str | None = None
    source_take_id: str | None = None
    reference_tags: list[str] = Field(default_factory=list)
    continuity_context: dict[str, Any] = Field(default_factory=dict)
    provider: ProviderName
    model: str
    operation: Literal["generate", "context_ir", "regenerate"]
    prompt: str
    duration_sec: int
    resolution: str
    ratio: str
    references: list[Reference]
    native_options: dict[str, Any]


class CostLine(StrictModel):
    clip_id: str
    provider: ProviderName
    model: str
    currency: Literal["CNY"] = "CNY"
    amount_rmb: Decimal
    formula: str
    price_version: str
    warnings: list[str] = Field(default_factory=list)


class PreparedBatch(StrictModel):
    approval_id: str
    project_id: str
    manifest_hash: str
    pricing_hash: str
    budget_rmb: Decimal
    total_estimated_cost_rmb: Decimal
    clip_ids: list[str]
    input_hashes: dict[str, str] = Field(default_factory=dict)
    shots: list[ResolvedShot]
    costs: list[CostLine]
    created_at: str
    consumed_at: str | None = None


class TaskRecord(StrictModel):
    run_id: str
    take_id: str | None = None
    project_id: str
    clip_id: str
    provider: ProviderName
    model: str
    operation: Literal["generate", "context_ir", "regenerate"] = "generate"
    task_id: str | None = None
    request_hash: str
    status: str
    prompt_version: str = "runtime-v1"
    input_mode: str
    reference_tags: list[str]
    prompt: str
    price_snapshot: dict[str, Any]
    estimated_cost_rmb: Decimal
    actual_cost_rmb: Decimal | None = None
    error: str | None = None
    created_at: str
    updated_at: str
    artifact_path: str | None = None
    artifact_sha256: str | None = None
    last_frame_path: str | None = None
    last_frame_sha256: str | None = None
    review_status: Literal["accepted", "accepted_with_deviation", "repair", "rejected"] | None = None
    provider_response: dict[str, Any] = Field(default_factory=dict)


class TakeReview(StrictModel):
    review_id: str
    project_id: str
    clip_id: str
    take_id: str
    source_status: Literal["generated", "reviewed", "accepted", "accepted_with_deviation", "repair", "rejected"] = "generated"
    verdict: Literal["accept", "accept_with_deviation", "repair", "reject"]
    reason: str = ""
    observed_start_state: dict[str, Any] = Field(default_factory=dict)
    observed_end_state: dict[str, Any] = Field(default_factory=dict)
    completed_beats: list[str] = Field(default_factory=list)
    incomplete_beats: list[str] = Field(default_factory=list)
    unexpected_completed_beats: list[str] = Field(default_factory=list)
    continuity_breaks: list[str] = Field(default_factory=list)
    accepted_deviations: list[str] = Field(default_factory=list)
    observation_confidence: Literal["low", "medium", "high"] = "medium"
    uncertainties: list[str] = Field(default_factory=list)
    requires_user_confirmation: bool = False
    created_at: str
    supersedes_take_id: str | None = None


class AssetRecord(StrictModel):
    asset_id: str
    asset_type: str
    relative_path: str
    sha256: str
    size_bytes: int = Field(ge=0)
    source: str | None = None
    created_at: str


def merge_native_options(defaults: NativeOptions, shot: NativeOptions, provider: str) -> dict[str, Any]:
    base = dict(getattr(defaults, provider))
    overlap = sorted(base.keys() & getattr(shot, provider).keys())
    if overlap:
        raise ManifestError(
            f"native option appears in defaults and shot for {provider}: {', '.join(overlap)}"
        )
    base.update(getattr(shot, provider))
    return base
