from __future__ import annotations

import base64
import json
import mimetypes
import subprocess
from pathlib import Path
from typing import Any

from .errors import ManifestError
from .models import Reference
from .utils import sha256_file


MB = 1024 * 1024
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
VIDEO_EXT = {".mp4", ".mov"}
AUDIO_EXT = {".wav", ".mp3"}


def probe(path: Path, ffprobe: str = "ffprobe") -> dict[str, Any]:
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate",
        "-of",
        "json",
        str(path),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode:
        raise ManifestError(f"ffprobe failed for {path}: {completed.stderr.strip()}")
    return json.loads(completed.stdout)


def duration_seconds(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def image_reference_url(
    reference: Reference,
    proxy_dir: Path,
    *,
    provider: str,
    max_file_bytes: int,
    max_body_bytes: int | None = None,
    min_dimension: int | None = None,
    max_dimension: int | None = None,
    max_aspect_ratio: float | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Resolve URL/resource/local image to a provider-safe URL or Data URI."""
    if reference.url:
        return reference.url, None
    if reference.resource_id:
        return reference.resource_id, None
    if reference.path is None:
        raise ManifestError(f"{provider} image reference has no source")
    if reference.path.suffix.lower() not in IMAGE_EXT:
        raise ManifestError(f"Unsupported {provider} image format: {reference.path.suffix}")
    metadata = probe(reference.path)
    stream = next(
        (item for item in metadata.get("streams", []) if item.get("codec_type") == "video"), None
    )
    if stream is None:
        raise ManifestError(f"No usable image stream in {reference.path}")
    width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
    if not width or not height:
        raise ManifestError(f"Cannot read image dimensions: {reference.path}")
    aspect = max(width / height, height / width)
    if max_aspect_ratio is not None and aspect > max_aspect_ratio:
        raise ManifestError(
            f"{provider} image aspect ratio exceeds {max_aspect_ratio}:1: {reference.path}"
        )
    actual = reference.path
    transform: dict[str, Any] | None = None
    encoded_limit = int(max_body_bytes * 0.72) if max_body_bytes else max_file_bytes
    needs_proxy = actual.stat().st_size > min(max_file_bytes, encoded_limit)
    needs_proxy = needs_proxy or (min_dimension is not None and min(width, height) < min_dimension)
    needs_proxy = needs_proxy or (max_dimension is not None and max(width, height) > max_dimension)
    if needs_proxy:
        actual = _transcode_proxy(reference, proxy_dir)
        transform = {
            "source": str(reference.path),
            "source_sha256": sha256_file(reference.path),
            "proxy": str(actual),
            "proxy_sha256": sha256_file(actual),
            "strategy": f"{provider}-image-proxy-v1",
        }
    if actual.stat().st_size > max_file_bytes:
        raise ManifestError(f"{provider} image exceeds provider limit after proxy: {reference.path}")
    mime = mimetypes.guess_type(actual.name)[0] or "image/jpeg"
    encoded = base64.b64encode(actual.read_bytes()).decode("ascii")
    value = f"data:{mime};base64,{encoded}"
    if max_body_bytes and len(value.encode("utf-8")) > max_body_bytes:
        raise ManifestError(f"{provider} Data URI exceeds request-body limit; use a public URL")
    return value, transform


def _kind(reference: Reference) -> str:
    if reference.role in ("first_frame", "last_frame", "reference_image"):
        return "image"
    if reference.role in ("reference_video", "base_video"):
        return "video"
    return "audio"


def _validate_extension(path: Path, kind: str) -> None:
    allowed = {"image": IMAGE_EXT, "video": VIDEO_EXT, "audio": AUDIO_EXT}[kind]
    if path.suffix.lower() not in allowed:
        raise ManifestError(f"Unsupported MiniMax {kind} format: {path.suffix} ({path})")


def _transcode_proxy(reference: Reference, proxy_dir: Path, ffmpeg: str = "ffmpeg") -> Path:
    assert reference.path is not None
    source = reference.path
    kind = _kind(reference)
    metadata = probe(source)
    visual = next((item for item in metadata.get("streams", []) if item.get("codec_type") == "video"), {})
    width, height = int(visual.get("width") or 0), int(visual.get("height") or 0)
    if width and height:
        if min(width, height) < 256:
            factor = 256 / min(width, height)
        elif max(width, height) > 1920:
            factor = 1920 / max(width, height)
        else:
            factor = 1.0
        output_width = max(256, int(width * factor) // 2 * 2)
        output_height = max(256, int(height * factor) // 2 * 2)
    digest = sha256_file(source)[:16]
    proxy_dir.mkdir(parents=True, exist_ok=True)
    if kind == "video":
        target = proxy_dir / f"{digest}-video.mp4"
        command = [
            ffmpeg, "-y", "-i", str(source), "-t", str(reference.duration_sec or 15), "-vf",
            f"scale={output_width}:{output_height},fps=24",
            "-c:v", "libx264", "-preset", "medium", "-crf", "24", "-maxrate", "18M",
            "-bufsize", "36M", "-c:a", "aac", "-b:a", "128k", str(target),
        ]
    elif kind == "audio":
        target = proxy_dir / f"{digest}-audio.mp3"
        command = [
            ffmpeg, "-y", "-i", str(source), "-t", str(reference.duration_sec or 15),
            "-c:a", "libmp3lame", "-b:a", "192k", str(target),
        ]
    else:
        target = proxy_dir / f"{digest}-image.jpg"
        command = [
            ffmpeg, "-y", "-i", str(source), "-vf",
            f"scale={output_width}:{output_height}", "-q:v", "3", str(target),
        ]
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode or not target.exists():
        raise ManifestError(f"FFmpeg proxy failed for {source}: {completed.stderr.strip()}")
    return target


def minimax_content_url(
    reference: Reference,
    proxy_dir: Path,
    force_proxy: bool = False,
) -> tuple[str, dict[str, Any] | None]:
    if reference.url:
        return reference.url, None
    if reference.resource_id:
        value = reference.resource_id
        return (value if value.startswith("mm_file://") else f"mm_file://{value}"), None
    assert reference.path is not None
    source = reference.path
    kind = _kind(reference)
    _validate_extension(source, kind)
    limits = {"image": 30 * MB, "video": 50 * MB, "audio": 15 * MB}
    actual = source
    transform: dict[str, Any] | None = None
    metadata = probe(source)
    streams = metadata.get("streams", [])
    media_stream = next((item for item in streams if item.get("codec_type") in ({"video"} if kind != "audio" else {"audio"})), None)
    if media_stream is None:
        raise ManifestError(f"No usable {kind} stream in {source}")
    needs_proxy = force_proxy or source.stat().st_size > limits[kind] or source.stat().st_size * 4 / 3 > 56 * MB
    if kind in {"image", "video"}:
        width, height = int(media_stream.get("width") or 0), int(media_stream.get("height") or 0)
        if not width or not height or width / height < 0.4 or width / height > 2.5:
            raise ManifestError(f"MiniMax {kind} aspect ratio must be within 0.4-2.5: {source}")
        needs_proxy = needs_proxy or width < 256 or height < 256 or width > 5760 or height > 5760
    if kind in {"video", "audio"}:
        actual_duration = float(metadata.get("format", {}).get("duration") or 0)
        if actual_duration < 2:
            raise ManifestError(f"MiniMax {kind} must be at least 2 seconds: {source}")
        if reference.duration_sec is None:
            raise ManifestError(f"MiniMax {kind} requires duration_sec: {source}")
        declared = float(reference.duration_sec)
        if actual_duration <= 15 and abs(actual_duration - declared) > 0.35:
            raise ManifestError(
                f"Declared duration_sec {declared} differs from probed {actual_duration:.3f}: {source}"
            )
        needs_proxy = needs_proxy or actual_duration > 15
    if kind == "video":
        frame_rate = str(media_stream.get("r_frame_rate") or "0/1").split("/")
        fps = float(frame_rate[0]) / max(1.0, float(frame_rate[1]))
        needs_proxy = needs_proxy or not (23.976 <= fps <= 60) or media_stream.get("codec_name") not in {"h264", "hevc"}
        audio_streams = [item for item in streams if item.get("codec_type") == "audio"]
        needs_proxy = needs_proxy or any(item.get("codec_name") not in {"aac", "mp3"} for item in audio_streams)
    if needs_proxy:
        actual = _transcode_proxy(reference, proxy_dir)
        transform = {
            "source": str(source),
            "source_sha256": sha256_file(source),
            "proxy": str(actual),
            "proxy_sha256": sha256_file(actual),
            "strategy": "ffmpeg-safe-proxy-v1",
        }
    if actual.stat().st_size > limits[kind] or actual.stat().st_size * 4 / 3 > 60 * MB:
        raise ManifestError(f"Proxy still exceeds MiniMax limits; use a public URL: {source}")
    mime = mimetypes.guess_type(actual.name)[0]
    if kind == "video":
        mime = "video/mp4"
    elif mime is None:
        mime = {"image": "image/jpeg", "audio": "audio/mpeg"}[kind]
    encoded = base64.b64encode(actual.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}", transform


def validate_minimax_references(references: list[Reference]) -> None:
    roles = [ref.role for ref in references]
    frame_mode = any(role in ("first_frame", "last_frame") for role in roles)
    reference_mode = any(role.startswith("reference_") for role in roles)
    if frame_mode and reference_mode:
        raise ManifestError("MiniMax frame mode and reference mode are mutually exclusive")
    if roles.count("first_frame") > 1 or roles.count("last_frame") > 1:
        raise ManifestError("MiniMax allows at most one first frame and one last frame")
    if roles.count("last_frame") and not roles.count("first_frame"):
        raise ManifestError("MiniMax last_frame requires first_frame")
    if roles.count("reference_image") > 9:
        raise ManifestError("MiniMax allows at most 9 reference images")
    if roles.count("reference_video") > 3:
        raise ManifestError("MiniMax allows at most 3 reference videos")
    if roles.count("reference_audio") > 3:
        raise ManifestError("MiniMax allows at most 3 reference audio files")
    for kind in ("reference_video", "reference_audio"):
        durations = [ref.duration_sec for ref in references if ref.role == kind]
        if any(value is None for value in durations):
            raise ManifestError(f"MiniMax {kind} requires duration_sec for validation and pricing")
        if any(not (2 <= float(value) <= 15) for value in durations if value is not None):
            raise ManifestError(f"MiniMax {kind} duration must be within 2-15 seconds")
        if sum(float(value) for value in durations if value is not None) > 15:
            raise ManifestError(f"MiniMax total {kind} duration must not exceed 15 seconds")
