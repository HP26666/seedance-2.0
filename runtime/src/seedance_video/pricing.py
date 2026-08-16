from __future__ import annotations

import importlib.resources
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from .errors import PricingError
from .models import CostLine, ResolvedShot
from .utils import sha256_value


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


class PriceCatalog:
    def __init__(self, override_path: Path | None = None) -> None:
        resource = importlib.resources.files("seedance_video.data").joinpath("pricing.yaml")
        with resource.open("r", encoding="utf-8") as handle:
            self.data: dict[str, Any] = yaml.safe_load(handle)
        if override_path and override_path.exists():
            override = yaml.safe_load(override_path.read_text(encoding="utf-8")) or {}
            self._merge_override(override)

    def _merge_override(self, override: dict[str, Any]) -> None:
        for provider, models in (override.get("providers") or {}).items():
            target = self.data.setdefault("providers", {}).setdefault(provider, {})
            for model, values in models.items():
                if model in target and isinstance(target[model], dict) and isinstance(values, dict):
                    target[model] = self._deep_merge(target[model], values)
                else:
                    target[model] = values

    @classmethod
    def _deep_merge(cls, base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        result = dict(base)
        for key, value in override.items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                result[key] = cls._deep_merge(result[key], value)
            else:
                result[key] = value
        return result

    @property
    def hash(self) -> str:
        return sha256_value(self.data)

    def show(self) -> dict[str, Any]:
        return self.data

    def estimate(self, shot: ResolvedShot) -> CostLine:
        provider = self.data.get("providers", {}).get(shot.provider, {})
        price = provider.get(shot.model)
        if price is None:
            matches = [
                value
                for value in provider.values()
                if any(shot.model.startswith(prefix) for prefix in value.get("match_prefixes", []))
            ]
            if len(matches) == 1:
                price = matches[0]
        if price is None:
            raise PricingError(
                f"No exact price for {shot.provider}/{shot.model}; add a local pricing override"
            )
        warnings: list[str] = []
        verified = datetime.fromisoformat(str(price["verified_at"]).replace("Z", "+00:00"))
        if (datetime.now(UTC) - verified).days > int(price.get("stale_after_days", 30)):
            warnings.append(f"price was last verified at {price['verified_at']}")
        estimator = {
            "ark": self._estimate_ark,
            "minimax": self._estimate_minimax,
            "wanxiang": self._estimate_wanxiang,
            "vidu": self._estimate_vidu,
            "kling": self._estimate_kling,
            "dreamina": self._estimate_dreamina,
        }[shot.provider]
        amount, formula = estimator(shot, price)
        return CostLine(
            clip_id=shot.clip_id,
            provider=shot.provider,
            model=shot.model,
            amount_rmb=amount.quantize(Decimal("0.000001")),
            formula=formula,
            price_version=str(price["version"]),
            warnings=warnings,
        )

    @staticmethod
    def _estimate_ark(shot: ResolvedShot, price: dict[str, Any]) -> tuple[Decimal, str]:
        input_video_sec = sum(
            (ref.duration_sec or Decimal("0"))
            for ref in shot.references
            if ref.role in ("reference_video", "base_video")
        )
        if any(
            ref.role in ("reference_video", "base_video") and ref.duration_sec is None
            for ref in shot.references
        ):
            raise PricingError(f"shot {shot.clip_id}: Ark input video needs duration_sec for pricing")
        if input_video_sec and price.get("input_video_minimum_tokens_unknown", False):
            minimum = shot.native_options.get("pricing_minimum_tokens")
            if minimum is None:
                raise PricingError(
                    f"shot {shot.clip_id}: Ark input-video minimum token amount is unknown; "
                    "set native_options.ark.pricing_minimum_tokens from the official calculator"
                )
        pixels = price["resolution_pixels"].get(shot.resolution.lower())
        if pixels is None:
            raise PricingError(f"shot {shot.clip_id}: no Ark pixel mapping for {shot.resolution}")
        fps = _decimal(shot.native_options.get("fps", price.get("default_fps", 24)))
        tokens = (input_video_sec + Decimal(shot.duration_sec)) * _decimal(pixels) * fps / Decimal(1024)
        if input_video_sec:
            tokens = max(tokens, _decimal(shot.native_options["pricing_minimum_tokens"]))
        tier = "with_video" if input_video_sec else "without_video"
        resolution_class = "1080p" if shot.resolution.lower() == "1080p" else (
            "4k" if shot.resolution.lower() == "4k" else "480p_720p"
        )
        rate = _decimal(price["rates_rmb_per_million_tokens"][resolution_class][tier])
        amount = tokens / Decimal(1_000_000) * rate
        return amount, f"{tokens.normalize()} tokens × {rate} RMB/1M tokens"

    @staticmethod
    def _estimate_minimax(shot: ResolvedShot, price: dict[str, Any]) -> tuple[Decimal, str]:
        if shot.operation == "context_ir":
            input_tokens = shot.native_options.get("estimated_input_tokens")
            output_tokens = shot.native_options.get("estimated_output_tokens")
            if input_tokens is None or output_tokens is None:
                raise PricingError(
                    f"shot {shot.clip_id}: Context-IR needs estimated_input_tokens and estimated_output_tokens"
                )
            amount = (
                _decimal(input_tokens) / Decimal(1_000_000) * _decimal(price["context_ir_input_rmb_per_million"])
                + _decimal(output_tokens) / Decimal(1_000_000) * _decimal(price["context_ir_output_rmb_per_million"])
            )
            return amount, "Context-IR estimated input/output tokens"

        image_count = sum(
            ref.role in ("first_frame", "last_frame", "reference_image") for ref in shot.references
        )
        video_seconds = sum(
            (ref.duration_sec or Decimal("0"))
            for ref in shot.references
            if ref.role in ("reference_video", "base_video")
        )
        if any(
            ref.role in ("reference_video", "base_video") and ref.duration_sec is None
            for ref in shot.references
        ):
            raise PricingError(f"shot {shot.clip_id}: MiniMax input video needs duration_sec for pricing")
        if shot.operation == "regenerate":
            rate = _decimal(price["regeneration_output_rmb_per_second"])
            image_rate = _decimal(price["regeneration_extra_image_rmb"])
            input_rate = _decimal(price["regeneration_input_video_rmb_per_second"])
        else:
            rate = _decimal(price["output_rmb_per_second"][shot.resolution.upper()])
            image_rate = _decimal(price["extra_image_rmb"])
            input_rate = rate
        extra_images = max(0, image_count - int(price["free_images"]))
        amount = Decimal(shot.duration_sec) * rate + video_seconds * input_rate + Decimal(extra_images) * image_rate
        return amount, (
            f"{shot.duration_sec}s output × {rate} + {video_seconds}s input video × {input_rate} "
            f"+ {extra_images} extra images × {image_rate} RMB"
        )

    @staticmethod
    def _estimate_wanxiang(shot: ResolvedShot, price: dict[str, Any]) -> tuple[Decimal, str]:
        rate_value = price["output_rmb_per_second"].get(shot.resolution.upper())
        if isinstance(rate_value, dict):
            audio_key = "audio" if bool(shot.native_options.get("audio", True)) else "silent"
            rate_value = rate_value.get(audio_key)
        if rate_value is None:
            raise PricingError(
                f"shot {shot.clip_id}: no Wanxiang price for {shot.resolution} and audio mode"
            )
        rate = _decimal(rate_value)
        input_video = Decimal("0")
        if price.get("bill_input_video"):
            durations = [
                ref.duration_sec
                for ref in shot.references
                if ref.role in {"reference_video", "base_video"}
            ]
            if any(value is None for value in durations):
                raise PricingError(
                    f"shot {shot.clip_id}: Wanxiang reference video needs duration_sec for pricing"
                )
            input_video = min(
                sum((value or Decimal("0") for value in durations), Decimal("0")),
                _decimal(price.get("input_video_billable_cap_sec", 5)),
            )
        billed = Decimal(shot.duration_sec) + input_video
        return billed * rate, f"({shot.duration_sec}s output + {input_video}s input) × {rate} RMB/s"

    @staticmethod
    def _estimate_vidu(shot: ResolvedShot, price: dict[str, Any]) -> tuple[Decimal, str]:
        reference_mode = any(ref.role == "reference_image" for ref in shot.references)
        mode = "reference" if reference_mode else "standard"
        peak = "off_peak" if bool(shot.native_options.get("off_peak", False)) else "instant"
        try:
            credits_per_second = _decimal(
                price["credits_per_second"][mode][peak][shot.resolution.lower()]
            )
        except KeyError as exc:
            raise PricingError(
                f"shot {shot.clip_id}: no Vidu price for {mode}/{peak}/{shot.resolution}"
            ) from exc
        recommendation = Decimal("10") if bool(shot.native_options.get("is_rec", False)) else Decimal("0")
        credits = Decimal(shot.duration_sec) * credits_per_second + recommendation
        rmb_per_credit = _decimal(price["rmb_per_credit"])
        return credits * rmb_per_credit, (
            f"({shot.duration_sec}s × {credits_per_second} credits/s + {recommendation} credits) "
            f"× {rmb_per_credit} RMB/credit"
        )

    @staticmethod
    def _estimate_kling(shot: ResolvedShot, price: dict[str, Any]) -> tuple[Decimal, str]:
        rmb_per_credit = price.get("rmb_per_credit")
        if rmb_per_credit in (None, ""):
            raise PricingError(
                "Kling publishes API deductions in credits, while RMB/credit depends on the account "
                "resource package; set a local pricing override for providers.kling."
                f"{shot.model}.rmb_per_credit"
            )
        sound_option = shot.native_options.get("sound", False)
        if isinstance(sound_option, str):
            sound_enabled = sound_option.strip().lower() in {"on", "true", "1", "yes", "audio"}
        else:
            sound_enabled = bool(sound_option)
        sound = "audio" if sound_enabled else "silent"
        try:
            rate = _decimal(price["credits_per_second"][shot.resolution.lower()][sound])
        except KeyError as exc:
            raise PricingError(
                f"shot {shot.clip_id}: no Kling credit rate for {shot.resolution}/{sound}"
            ) from exc
        credits = Decimal(shot.duration_sec) * rate
        rmb_rate = _decimal(rmb_per_credit)
        return credits * rmb_rate, (
            f"{shot.duration_sec}s × {rate} credits/s × {rmb_rate} RMB/credit"
        )

    @staticmethod
    def _estimate_dreamina(shot: ResolvedShot, price: dict[str, Any]) -> tuple[Decimal, str]:
        credits = shot.native_options.get("estimated_credits")
        if credits in (None, ""):
            raise PricingError(
                f"shot {shot.clip_id}: Dreamina requires "
                "native_options.dreamina.estimated_credits for pre-submit approval"
            )
        credit_amount = _decimal(credits)
        if credit_amount <= 0:
            raise PricingError(
                f"shot {shot.clip_id}: Dreamina estimated_credits must be greater than zero"
            )
        credits_per_rmb = _decimal(price["credits_per_rmb"])
        amount = credit_amount / credits_per_rmb
        return amount, (
            f"{format(credit_amount, 'f')} credits ÷ "
            f"{format(credits_per_rmb, 'f')} credits/RMB"
        )
