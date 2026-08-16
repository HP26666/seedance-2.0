from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import yaml

from seedance_video.engine import VideoEngine
from seedance_video.errors import ManifestError, PricingError
from seedance_video.manifest import load_project, resolve_project
from seedance_video.materials import validate_minimax_references
from seedance_video.models import NativeOptions, Reference, ResolvedShot
from seedance_video.pricing import PriceCatalog
from seedance_video.utils import redact, safe_child


class FakeProvider:
    def __init__(self, name: str) -> None:
        self.name = name
        self.submitted: list[str] = []

    def capabilities(self, model: str | None = None) -> dict:
        return {"model": model, "supported_params": []}

    def request_snapshot(self, shot, project_dir: Path) -> dict:
        return {"provider": self.name, "clip_id": shot.clip_id, "prompt": shot.prompt}

    def submit(self, shot, project_dir: Path) -> dict:
        self.submitted.append(shot.clip_id)
        return {"id": f"task-{shot.clip_id}", "status": "queued"}

    def get(self, task_id: str, project_dir: Path) -> dict:
        return {"id": task_id, "status": "running"}

    def list(self) -> list[dict]:
        return []

    def cancel(self, task_id: str) -> dict:
        return {"id": task_id, "status": "cancelled"}

    def download(self, task: dict, destination: Path) -> Path:
        raise AssertionError("not used")


def write_manifest(root: Path, *, budget: str = "20", two_shots: bool = False) -> Path:
    shots = [
        {
            "clip_id": "a",
            "provider": "minimax",
            "model": "MiniMax-H3",
            "prompt": "shot a",
            "duration_sec": 4,
            "resolution": "768P",
            "ratio": "16:9",
        }
    ]
    if two_shots:
        shots.append(
            {
                "clip_id": "b",
                "provider": "minimax",
                "model": "MiniMax-H3",
                "prompt": "shot b",
                "duration_sec": 5,
                "resolution": "2K",
                "ratio": "9:16",
            }
        )
    path = root / "project.yaml"
    path.write_text(
        yaml.safe_dump(
            {"project_id": "test-project", "budget": {"max_cost_rmb": budget}, "shots": shots},
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    return path


class ManifestPricingTests(unittest.TestCase):
    def test_native_options_cannot_override_common_fields(self) -> None:
        with self.assertRaises(ValueError):
            NativeOptions(ark={"duration_sec": 10})

    def test_minimax_frame_and_reference_modes_are_exclusive(self) -> None:
        refs = [
            Reference(role="first_frame", url="https://example.com/first.png"),
            Reference(role="reference_image", url="https://example.com/ref.png"),
        ]
        with self.assertRaises(ManifestError):
            validate_minimax_references(refs)

    def test_official_price_formulas(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = write_manifest(root)
            shot = resolve_project(load_project(path), path)[0]
            line = PriceCatalog().estimate(shot)
            self.assertEqual(line.amount_rmb, Decimal("2.000000"))

            ark_data = yaml.safe_load(path.read_text(encoding="utf-8"))
            ark_data["shots"][0].update(
                provider="ark",
                model="doubao-seedance-2-0-260812",
                resolution="720p",
                duration_sec=5,
            )
            path.write_text(yaml.safe_dump(ark_data), encoding="utf-8")
            ark_shot = resolve_project(load_project(path), path)[0]
            self.assertEqual(PriceCatalog().estimate(ark_shot).amount_rmb, Decimal("4.968000"))

    def test_wanxiang_vidu_and_kling_price_safety(self) -> None:
        common = {
            "clip_id": "price",
            "operation": "generate",
            "prompt": "price test",
            "ratio": "16:9",
            "references": [],
        }
        wan = ResolvedShot(
            **common,
            provider="wanxiang",
            model="wan2.7-t2v",
            duration_sec=4,
            resolution="720P",
            native_options={},
        )
        self.assertEqual(PriceCatalog().estimate(wan).amount_rmb, Decimal("2.400000"))
        vidu = ResolvedShot(
            **common,
            provider="vidu",
            model="viduq3-turbo",
            duration_sec=4,
            resolution="720p",
            native_options={},
        )
        self.assertEqual(PriceCatalog().estimate(vidu).amount_rmb, Decimal("1.500000"))
        kling = ResolvedShot(
            **common,
            provider="kling",
            model="kling-v3",
            duration_sec=3,
            resolution="720p",
            native_options={"sound": True},
        )
        with self.assertRaises(PricingError):
            PriceCatalog().estimate(kling)
        with tempfile.TemporaryDirectory() as temp:
            override = Path(temp) / "pricing.yaml"
            override.write_text(
                yaml.safe_dump({"providers": {"kling": {"kling-v3": {"rmb_per_credit": "0.05"}}}}),
                encoding="utf-8",
            )
            self.assertEqual(PriceCatalog(override).estimate(kling).amount_rmb, Decimal("1.350000"))
            kling_4k = kling.model_copy(
                update={"resolution": "4k", "native_options": {"sound": "off"}}
            )
            self.assertEqual(
                PriceCatalog(override).estimate(kling_4k).amount_rmb,
                Decimal("0.450000"),
            )

    def test_dreamina_uses_user_credit_conversion_and_requires_estimate(self) -> None:
        common = {
            "clip_id": "dreamina-price",
            "provider": "dreamina",
            "model": "seedance2.0fast",
            "operation": "generate",
            "prompt": "price test",
            "duration_sec": 5,
            "resolution": "720p",
            "ratio": "16:9",
            "references": [],
        }
        shot = ResolvedShot(**common, native_options={"estimated_credits": 240})
        line = PriceCatalog().estimate(shot)
        self.assertEqual(line.amount_rmb, Decimal("2.000000"))
        self.assertIn("240 credits", line.formula)
        with self.assertRaises(PricingError):
            PriceCatalog().estimate(ResolvedShot(**common, native_options={}))

    def test_unknown_model_and_budget_overrun_block_prepare(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = write_manifest(root, budget="1")
            fake = FakeProvider("minimax")
            engine = VideoEngine(root / "work", providers={"ark": fake, "minimax": fake})
            with self.assertRaises(PricingError):
                engine.prepare_batch(path)
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            data["budget"]["max_cost_rmb"] = "20"
            data["shots"][0]["model"] = "Unknown-H3"
            path.write_text(yaml.safe_dump(data), encoding="utf-8")
            with self.assertRaises(PricingError):
                engine.prepare_batch(path)

    def test_approval_hash_binds_manifest_and_is_single_use(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = write_manifest(root)
            minimax = FakeProvider("minimax")
            engine = VideoEngine(root / "work", providers={"ark": FakeProvider("ark"), "minimax": minimax})
            approval = engine.prepare_batch(path)
            first = engine.submit_batch(path, approval.approval_id)
            self.assertEqual(first["tasks"][0]["task_id"], "task-a")
            with self.assertRaises(PricingError):
                engine.submit_batch(path, approval.approval_id)

    def test_subset_approval_submits_only_selected_shot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = write_manifest(root, two_shots=True)
            minimax = FakeProvider("minimax")
            engine = VideoEngine(root / "work", providers={"ark": FakeProvider("ark"), "minimax": minimax})
            approval = engine.prepare_batch(path, ["b"])
            engine.submit_batch(path, approval.approval_id)
            self.assertEqual(minimax.submitted, ["b"])

    def test_changed_manifest_invalidates_approval(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = write_manifest(root)
            engine = VideoEngine(root / "work", providers={"ark": FakeProvider("ark"), "minimax": FakeProvider("minimax")})
            approval = engine.prepare_batch(path)
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            data["shots"][0]["prompt"] = "changed"
            path.write_text(yaml.safe_dump(data), encoding="utf-8")
            with self.assertRaises(PricingError):
                engine.submit_batch(path, approval.approval_id)

    def test_redaction_and_safe_path(self) -> None:
        value = redact({"Authorization": "Bearer abc.def", "nested": ["Bearer secret"]})
        self.assertNotIn("abc.def", json.dumps(value))
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                safe_child(Path(temp), "..", "escape")


if __name__ == "__main__":
    unittest.main()
