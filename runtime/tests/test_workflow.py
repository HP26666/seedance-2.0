from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import yaml

from seedance_video.engine import VideoEngine
from seedance_video.errors import ManifestError, PricingError, VideoRuntimeError
from seedance_video.manifest import load_project, manifest_from_project_state
from seedance_video.models import TaskRecord
from seedance_video.utils import now_iso, sha256_file
from seedance_video.workspace import (
    apply_migration,
    create_project,
    migration_preview,
    project_folder_name,
    rollback_migration,
)


class FakeProvider:
    def capabilities(self, model=None):
        return {"model": model}

    def request_snapshot(self, shot, project_dir):
        return {"clip": shot.clip_id, "references": [str(ref.path) for ref in shot.references]}


class BrokenProvider:
    def capabilities(self, model=None):
        raise RuntimeError("missing client")


def manifest_with_reference(root: Path) -> tuple[Path, Path]:
    reference = root / "reference.png"
    reference.write_bytes(b"first")
    manifest = root / "project.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "project_id": "hash-test",
                "budget": {"max_cost_rmb": "10"},
                "shots": [
                    {
                        "clip_id": "shot-01",
                        "provider": "minimax",
                        "model": "MiniMax-H3",
                        "prompt": "test",
                        "duration_sec": 4,
                        "resolution": "768P",
                        "ratio": "16:9",
                        "references": [{"role": "first_frame", "path": "reference.png"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest, reference


class WorkflowTests(unittest.TestCase):
    def test_project_layout_uses_existing_top_level_taxonomy(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            created = create_project(root, "test", "20260813", "月球惯性分镜", "moon-test", "20")
            project_root = Path(created["project_root"])
            self.assertEqual(project_root.name, "【20260813】月球惯性分镜")
            self.assertEqual(project_root.parent.name, "测试项目文档")
            self.assertTrue((project_root / "03_生成结果").is_dir())
            self.assertEqual(Path(created["delivery_root"]).name, "测试成片")
            project = load_project(Path(created["manifest_path"]))
            self.assertEqual(project.project_kind, "test")

    def test_project_folder_rejects_bad_date_and_sanitizes_name(self) -> None:
        with self.assertRaises(ManifestError):
            project_folder_name("2026-08-13", "bad")
        self.assertEqual(project_folder_name("20260813", "a:b"), "【20260813】a_b")

    def test_local_asset_content_change_invalidates_approval(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, reference = manifest_with_reference(root)
            provider = FakeProvider()
            engine = VideoEngine(root / "work", providers={"minimax": provider})
            approval = engine.prepare_batch(manifest)
            self.assertTrue(approval.input_hashes)
            reference.write_bytes(b"second")
            with self.assertRaises(PricingError):
                engine.submit_batch(manifest, approval.approval_id)

    def test_review_has_one_current_selection_and_package_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            created = create_project(root, "test", "20260813", "review", "review-test", "20")
            manifest = Path(created["manifest_path"])
            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            data["shots"] = [
                {
                    "clip_id": "shot-01",
                    "provider": "minimax",
                    "model": "MiniMax-H3",
                    "prompt": "test",
                    "duration_sec": 4,
                    "resolution": "768P",
                    "ratio": "16:9",
                }
            ]
            manifest.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
            engine = VideoEngine(root, providers={"minimax": FakeProvider()})
            project = load_project(manifest)
            store = engine._store_for_manifest(project, manifest)
            take_ids = []
            for index in (1, 2):
                take_id = f"take-{index}"
                take_ids.append(take_id)
                take_dir = store.project_root / "03_生成结果" / "shot-01" / "minimax" / take_id
                take_dir.mkdir(parents=True)
                artifact = take_dir / "video.mp4"
                artifact.write_bytes(f"video-{index}".encode())
                timestamp = now_iso()
                store.save_task(
                    TaskRecord(
                        run_id=take_id,
                        take_id=take_id,
                        project_id="review-test",
                        clip_id="shot-01",
                        provider="minimax",
                        model="MiniMax-H3",
                        request_hash="a" * 64,
                        status="downloaded",
                        input_mode="text_to_video",
                        reference_tags=[],
                        prompt="test",
                        price_snapshot={},
                        estimated_cost_rmb=Decimal("1"),
                        created_at=timestamp,
                        updated_at=timestamp,
                        artifact_path=str(artifact),
                        artifact_sha256=sha256_file(artifact),
                    )
                )
            engine.review_take("review-test", take_ids[0], "accept", "first")
            engine.review_take("review-test", take_ids[1], "accept_with_deviation", "better")
            history = engine.take_history("review-test")
            self.assertEqual(history["current_selections"]["shot-01"], take_ids[1])
            self.assertEqual(len(history["reviews"]), 2)
            first = engine.build_package(manifest, sync_summary=True)
            second = engine.build_package(manifest, sync_summary=True)
            self.assertEqual(first["index"]["package_id"], second["index"]["package_id"])
            self.assertTrue(Path(first["summary"]["files"][0]["destination"]).is_file())

    def test_package_blocks_unreviewed_clip(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            created = create_project(root, "formal", "20260813", "blocked", "blocked", "20")
            with self.assertRaises(VideoRuntimeError):
                VideoEngine(root, providers={}).build_package(Path(created["manifest_path"]))

    def test_migration_preview_apply_and_conflict_guard(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, target = root / "legacy", root / "测试项目文档" / "【20260813】迁移"
            source.mkdir()
            (source / "prompt_minimax.txt").write_text("prompt", encoding="utf-8")
            (source / "分镜01_测试.mp4").write_bytes(b"video")
            preview = migration_preview(source, target)
            self.assertEqual(preview["conflicts"], 0)
            result = apply_migration(source, target)
            self.assertTrue(Path(result["rollback_path"]).is_file())
            self.assertTrue((target / "02_提示词" / "prompt_minimax.txt").is_file())
            restored = rollback_migration(Path(result["rollback_path"]))
            self.assertEqual(restored["count"], 2)
            self.assertTrue((source / "prompt_minimax.txt").is_file())

    def test_project_state_compiles_only_current_and_gates_parent(self) -> None:
        fixture = Path(__file__).parents[2] / "examples" / "sequence-observed-deviation" / "project-state-before.json"
        data = manifest_from_project_state(fixture, "minimax", "MiniMax-H3", "20")
        self.assertEqual([shot["clip_id"] for shot in data["shots"]], ["clip_01"])
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / "project.yaml"
            manifest.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
            with self.assertRaises(ManifestError):
                VideoEngine(Path(temp) / "work", providers={"minimax": FakeProvider()}).prepare_batch(manifest)
        with tempfile.TemporaryDirectory() as temp:
            state = json.loads(fixture.read_text(encoding="utf-8"))
            state["current_clip_id"] = "clip_02"
            state["clips"][1]["status"] = "ready"
            path = Path(temp) / "state.json"
            path.write_text(json.dumps(state), encoding="utf-8")
            with self.assertRaises(ManifestError):
                manifest_from_project_state(path, "minimax", "MiniMax-H3", "20")

    def test_provider_capability_failure_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch(
            "seedance_video.engine.auth_status",
            return_value={"minimax": {"configured": True}, "ark": {"configured": False}},
        ):
            engine = VideoEngine(Path(temp), providers={"minimax": FakeProvider(), "ark": BrokenProvider()})
            result = engine.capabilities()
            self.assertEqual(result["minimax"]["status"], "available")
            self.assertEqual(result["ark"]["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
