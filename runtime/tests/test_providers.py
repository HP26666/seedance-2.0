from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from seedance_video.errors import ProviderError, SubmissionUnknownError
from seedance_video.models import ResolvedShot
from seedance_video.providers.ark import ArkProvider
from seedance_video.providers.kling import KlingProvider
from seedance_video.providers.minimax import MiniMaxProvider
from seedance_video.providers.vidu import ViduProvider
from seedance_video.providers.wanxiang import WanxiangProvider


def shot(provider: str = "minimax") -> ResolvedShot:
    models = {
        "ark": "doubao-seedance-2-0-260812",
        "minimax": "MiniMax-H3",
        "wanxiang": "wan2.7-t2v",
        "vidu": "viduq3-turbo",
        "kling": "kling-v3",
    }
    resolutions = {"minimax": "768P", "wanxiang": "720P", "vidu": "720p", "kling": "720p"}
    return ResolvedShot(
        clip_id="clip-1",
        provider=provider,
        model=models[provider],
        operation="generate",
        prompt="A clean prompt",
        duration_sec=3 if provider == "kling" else 4,
        resolution=resolutions.get(provider, "720p"),
        ratio="16:9",
        references=[],
        native_options={},
    )


class ProviderTests(unittest.TestCase):
    def test_minimax_create_query_list_and_cancel(self) -> None:
        seen: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.method == "POST":
                body = json.loads(request.content)
                self.assertEqual(body["content"][0]["type"], "text")
                return httpx.Response(200, json={"task_id": "mm-1", "status": "queued"})
            if request.url.path.endswith("mm-1") and request.method == "GET":
                return httpx.Response(200, json={"id": "mm-1", "status": "running"})
            if request.method == "DELETE":
                return httpx.Response(200, json={"id": "mm-1", "status": "cancelled"})
            return httpx.Response(200, json={"tasks": [{"id": "mm-1"}]})

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.minimaxi.com")
        with patch.dict(os.environ, {"MINIMAX_API_KEY": "test-key"}):
            provider = MiniMaxProvider(client=client)
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                self.assertEqual(provider.submit(shot(), root)["task_id"], "mm-1")
                self.assertEqual(provider.get("mm-1", root)["status"], "running")
                self.assertEqual(provider.list()[0]["id"], "mm-1")
                self.assertEqual(provider.cancel("mm-1")["status"], "cancelled")
        self.assertIn(("POST", "/v2/video_generation"), seen)

    def test_minimax_submission_timeout_becomes_unknown(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("after send", request=request)

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.minimaxi.com")
        with patch.dict(os.environ, {"MINIMAX_API_KEY": "test-key"}):
            provider = MiniMaxProvider(client=client)
            with tempfile.TemporaryDirectory() as temp, self.assertRaises(SubmissionUnknownError):
                provider.submit(shot(), Path(temp))

    def test_minimax_normalizes_nested_v2_task_response(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("mm-nested"):
                return httpx.Response(
                    200,
                    json={
                        "task": {
                            "id": "mm-nested",
                            "model": "MiniMax-H3",
                            "status": "succeeded",
                            "content": {"url": "https://example.com/nested.mp4"},
                            "usage": {"output_seconds": 6},
                        }
                    },
                )
            return httpx.Response(200, json={"tasks": []})

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.minimaxi.com")
        with patch.dict(os.environ, {"MINIMAX_API_KEY": "test-key"}):
            provider = MiniMaxProvider(client=client)
            with tempfile.TemporaryDirectory() as temp:
                result = provider.get("mm-nested", Path(temp))
        self.assertEqual(result["task_id"], "mm-nested")
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["content"]["url"], "https://example.com/nested.mp4")
        self.assertEqual(result["usage"]["output_seconds"], 6)

    def test_wanxiang_create_query_list_and_cancel(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and request.url.path.endswith("/cancel"):
                return httpx.Response(200, json={"request_id": "cancelled"})
            if request.method == "POST":
                self.assertEqual(request.headers["X-DashScope-Async"], "enable")
                body = json.loads(request.content)
                self.assertEqual(body["model"], "wan2.7-t2v")
                return httpx.Response(200, json={"output": {"task_id": "wan-1", "task_status": "PENDING"}})
            if request.url.path == "/api/v1/tasks/wan-1":
                return httpx.Response(
                    200,
                    json={"output": {"task_id": "wan-1", "task_status": "SUCCEEDED", "video_url": "https://example.com/wan.mp4"}},
                )
            return httpx.Response(200, json={"data": [{"task_id": "wan-1", "status": "RUNNING"}]})

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://dashscope.aliyuncs.com")
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}), tempfile.TemporaryDirectory() as temp:
            provider = WanxiangProvider(client=client)
            root = Path(temp)
            self.assertEqual(provider.submit(shot("wanxiang"), root)["status"], "queued")
            self.assertEqual(provider.get("wan-1", root)["status"], "succeeded")
            self.assertEqual(provider.list()[0]["status"], "processing")
            self.assertEqual(provider.cancel("wan-1")["status"], "cancelled")

    def test_vidu_create_query_list_cancel_and_actual_credits(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.headers["Authorization"], "Token test-key")
            if request.method == "POST" and request.url.path.endswith("/cancel"):
                return httpx.Response(200, json={})
            if request.method == "POST":
                return httpx.Response(200, json={"task_id": "vidu-1", "state": "created", "credits": 48})
            if request.url.path.endswith("/creations"):
                return httpx.Response(
                    200,
                    json={"id": "vidu-1", "state": "success", "credits": 48, "creations": [{"url": "https://example.com/v.mp4"}]},
                )
            return httpx.Response(200, json={"tasks": [{"id": "vidu-1", "state": "processing"}]})

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.vidu.cn")
        with patch.dict(os.environ, {"VIDU_API_KEY": "test-key"}), tempfile.TemporaryDirectory() as temp:
            provider = ViduProvider(client=client)
            root = Path(temp)
            self.assertEqual(provider.submit(shot("vidu"), root)["status"], "queued")
            result = provider.get("vidu-1", root)
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(result["usage"]["actual_cost_rmb"], "1.5")
            self.assertEqual(provider.list()[0]["status"], "processing")
            self.assertEqual(provider.cancel("vidu-1")["status"], "cancelled")

    def test_kling_jwt_create_query_list_and_no_undocumented_cancel(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertTrue(request.headers["Authorization"].startswith("Bearer "))
            if request.method == "POST":
                body = json.loads(request.content)
                self.assertEqual(body["sound"], "off")
                return httpx.Response(200, json={"code": 0, "data": {"task_id": "kl-1", "task_status": "submitted"}})
            if request.url.path.endswith("/kl-1"):
                return httpx.Response(
                    200,
                    json={"code": 0, "data": {"task_id": "kl-1", "task_status": "succeed", "final_unit_deduction": 27, "task_result": {"videos": [{"url": "https://example.com/k.mp4"}]}}},
                )
            return httpx.Response(200, json={"data": {"tasks": [{"task_id": "kl-1", "task_status": "processing"}]}})

        client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api-beijing.klingai.com")
        credentials = {"KLING_ACCESS_KEY": "access", "KLING_SECRET_KEY": "test-secret-key-with-at-least-32-bytes"}
        with patch.dict(os.environ, credentials), tempfile.TemporaryDirectory() as temp:
            provider = KlingProvider(client=client)
            root = Path(temp)
            self.assertEqual(provider.submit(shot("kling"), root)["status"], "queued")
            self.assertEqual(provider.get("kl-1", root)["usage"]["credits"], 27)
            self.assertEqual(provider.list()[0]["status"], "processing")
            with self.assertRaises(ProviderError):
                provider.cancel("kl-1")

    @patch("seedance_video.providers.ark.shutil.which", return_value="C:/bin/arkcli.exe")
    @patch("seedance_video.providers.ark.subprocess.run")
    def test_ark_uses_json_cli_without_key_in_arguments(self, run, _which) -> None:
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps({"id": "ark-1", "status": "queued"}), stderr=""
        )
        with patch.dict(os.environ, {"ARK_API_KEY": "top-secret"}):
            provider = ArkProvider("arkcli")
            with tempfile.TemporaryDirectory() as temp:
                response = provider.submit(shot("ark"), Path(temp))
        self.assertEqual(response["id"], "ark-1")
        argv = run.call_args.args[0]
        self.assertNotIn("top-secret", argv)
        self.assertIn("--format", argv)
        self.assertEqual(run.call_args.kwargs["env"]["ARK_API_KEY"], "top-secret")


if __name__ == "__main__":
    unittest.main()
