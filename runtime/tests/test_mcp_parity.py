from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from seedance_video.engine import VideoEngine
from seedance_video import mcp_server


class NoCallProvider:
    def request_snapshot(self, shot, project_dir):
        return {"provider": shot.provider, "clip": shot.clip_id, "model": shot.model}


class McpParityTests(unittest.TestCase):
    def test_mcp_and_engine_prepare_are_identical(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest = root / "project.yaml"
            manifest.write_text(
                yaml.safe_dump(
                    {
                        "project_id": "parity",
                        "budget": {"max_cost_rmb": "10"},
                        "shots": [
                            {
                                "clip_id": "one",
                                "provider": "minimax",
                                "model": "MiniMax-H3",
                                "prompt": "one",
                                "duration_sec": 4,
                                "resolution": "768P",
                                "ratio": "16:9",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            runtime = VideoEngine(root / "work", providers={"ark": NoCallProvider(), "minimax": NoCallProvider()})
            direct = runtime.prepare_batch(manifest).model_dump(mode="json")
            with patch.object(mcp_server, "engine", return_value=runtime):
                via_mcp = mcp_server.video_prepare_batch(str(manifest))
            direct.pop("created_at")
            via_mcp.pop("created_at")
            self.assertEqual(via_mcp, direct)


if __name__ == "__main__":
    unittest.main()
