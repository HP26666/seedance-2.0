from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from seedance_video.ffmpeg import extract_last_frame, finalize_timeline
from seedance_video.materials import minimax_content_url, probe
from seedance_video.models import OutputProfile, Reference, TimelineItem


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class FfmpegTests(unittest.TestCase):
    def _make_clip(self, path: Path, color: str, audio: bool) -> None:
        command = ["ffmpeg", "-y", "-f", "lavfi", "-i", f"color={color}:s=160x120:r=24:d=1"]
        if audio:
            command.extend(["-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-shortest"])
        command.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])
        if audio:
            command.extend(["-c:a", "aac"])
        command.append(str(path))
        subprocess.run(command, capture_output=True, check=True)

    def test_mixed_audio_crossfade_tail_and_qc(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first, second, third = root / "first.mp4", root / "second.mp4", root / "third.mp4"
            self._make_clip(first, "red", False)
            self._make_clip(second, "blue", True)
            self._make_clip(third, "green", False)
            output = root / "final" / "movie.mp4"
            result = finalize_timeline(
                {"a": first, "b": second, "c": third},
                [
                    TimelineItem(clip_id="a", transition="cut"),
                    TimelineItem(clip_id="b", transition="crossfade", transition_duration_sec="0.25"),
                    TimelineItem(clip_id="c", transition="cut"),
                ],
                OutputProfile(width=320, height=180, fps=24),
                output,
            )
            self.assertEqual((result["width"], result["height"]), (320, 180))
            self.assertTrue(output.exists())
            self.assertTrue(extract_last_frame(output, root / "tail.png").exists())

    def test_small_local_image_is_proxied_to_minimax_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "small.png"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=white:s=128x128", "-frames:v", "1", str(source)],
                capture_output=True,
                check=True,
            )
            data_uri, transform = minimax_content_url(
                Reference(role="first_frame", path=source), root / "proxies"
            )
            self.assertTrue(data_uri.startswith("data:image/jpeg;base64,"))
            self.assertIsNotNone(transform)
            proxy = Path(transform["proxy"])
            stream = next(item for item in probe(proxy)["streams"] if item["codec_type"] == "video")
            self.assertGreaterEqual(stream["width"], 256)
            self.assertGreaterEqual(stream["height"], 256)


if __name__ == "__main__":
    unittest.main()
