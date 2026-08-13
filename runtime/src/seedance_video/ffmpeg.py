from __future__ import annotations

import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Any

from .errors import VideoRuntimeError
from .models import OutputProfile, TimelineItem


def _run(command: list[str]) -> None:
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    if completed.returncode:
        raise VideoRuntimeError(f"FFmpeg command failed: {completed.stderr.strip()}")


def probe_media(path: Path, ffprobe: str = "ffprobe") -> dict[str, Any]:
    completed = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode:
        raise VideoRuntimeError(f"ffprobe failed: {completed.stderr.strip()}")
    return json.loads(completed.stdout)


def media_duration(path: Path) -> Decimal:
    return Decimal(str(probe_media(path)["format"]["duration"]))


def has_audio(path: Path) -> bool:
    return any(stream.get("codec_type") == "audio" for stream in probe_media(path)["streams"])


def extract_last_frame(video: Path, output: Path, ffmpeg: str = "ffmpeg") -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    _run([ffmpeg, "-y", "-sseof", "-0.15", "-i", str(video), "-frames:v", "1", str(output)])
    return output


def _normalize(
    source: Path,
    target: Path,
    profile: OutputProfile,
    item: TimelineItem,
    ffmpeg: str,
) -> Path:
    command = [ffmpeg, "-y"]
    if item.trim_in_sec:
        command.extend(["-ss", str(item.trim_in_sec)])
    command.extend(["-i", str(source)])
    if not has_audio(source):
        command.extend(["-f", "lavfi", "-i", f"anullsrc=r={profile.audio_sample_rate}:cl=stereo"])
    if item.trim_out_sec is not None:
        command.extend(["-to", str(item.trim_out_sec)])
    vf = (
        f"scale={profile.width}:{profile.height}:force_original_aspect_ratio=decrease,"
        f"pad={profile.width}:{profile.height}:(ow-iw)/2:(oh-ih)/2,"
        f"fps={profile.fps},format={profile.pixel_format}"
    )
    command.extend(["-vf", vf, "-map", "0:v:0"])
    command.extend(["-map", "0:a:0" if has_audio(source) else "1:a:0"])
    command.extend(
        [
            "-c:v", profile.video_codec, "-crf", str(profile.crf), "-c:a", profile.audio_codec,
            "-ar", str(profile.audio_sample_rate), "-ac", "2", "-shortest", "-movflags", "+faststart",
            str(target),
        ]
    )
    _run(command)
    return target


def finalize_timeline(
    clips: dict[str, Path],
    timeline: list[TimelineItem],
    profile: OutputProfile,
    destination: Path,
    subtitle_file: Path | None = None,
    ffmpeg: str = "ffmpeg",
) -> dict[str, Any]:
    if not timeline:
        timeline = [TimelineItem(clip_id=clip_id) for clip_id in clips]
    destination.parent.mkdir(parents=True, exist_ok=True)
    normalized_dir = destination.parent / "normalized"
    normalized_dir.mkdir(parents=True, exist_ok=True)
    normalized: list[Path] = []
    durations: list[Decimal] = []
    for index, item in enumerate(timeline):
        if item.clip_id not in clips:
            raise VideoRuntimeError(f"No downloaded artifact for timeline clip {item.clip_id}")
        target = normalized_dir / f"{index:04d}-{item.clip_id}.mp4"
        _normalize(clips[item.clip_id], target, profile, item, ffmpeg)
        normalized.append(target)
        durations.append(media_duration(target))

    assembled = destination.parent / ".assembled.mp4"
    command = [ffmpeg, "-y"]
    for path in normalized:
        command.extend(["-i", str(path)])
    video_label = "[0:v]"
    audio_label = "[0:a]"
    elapsed = durations[0]
    filters: list[str] = []
    for index in range(1, len(normalized)):
        item = timeline[index]
        next_video = f"[v{index}]"
        next_audio = f"[a{index}]"
        if item.transition == "crossfade":
            fade = min(item.transition_duration_sec, durations[index], elapsed)
            offset = elapsed - fade
            filters.append(
                f"{video_label}[{index}:v]xfade=transition=fade:duration={fade}:offset={offset}{next_video}"
            )
            filters.append(f"{audio_label}[{index}:a]acrossfade=d={fade}{next_audio}")
            elapsed += durations[index] - fade
        else:
            filters.append(
                f"{video_label}{audio_label}[{index}:v][{index}:a]concat=n=2:v=1:a=1{next_video}{next_audio}"
            )
            elapsed += durations[index]
        video_label, audio_label = next_video, next_audio
    if len(normalized) == 1:
        command.extend(["-map", "0:v:0", "-map", "0:a:0"])
    else:
        command.extend(["-filter_complex", ";".join(filters), "-map", video_label, "-map", audio_label])
    command.extend(
        [
            "-c:v", profile.video_codec, "-crf", str(profile.crf), "-pix_fmt", profile.pixel_format,
            "-c:a", profile.audio_codec, "-ar", str(profile.audio_sample_rate), "-movflags", "+faststart",
            str(assembled),
        ]
    )
    _run(command)

    if subtitle_file and profile.subtitle_mode == "mux":
        _run([
            ffmpeg, "-y", "-i", str(assembled), "-i", str(subtitle_file), "-map", "0", "-map", "1:0",
            "-c", "copy", "-c:s", "mov_text", str(destination),
        ])
        assembled.unlink(missing_ok=True)
    elif subtitle_file and profile.subtitle_mode == "burn":
        escaped = str(subtitle_file).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        _run([
            ffmpeg, "-y", "-i", str(assembled), "-vf", f"subtitles='{escaped}'", "-c:v",
            profile.video_codec, "-crf", str(profile.crf), "-c:a", "copy", str(destination),
        ])
        assembled.unlink(missing_ok=True)
    else:
        shutil.move(assembled, destination)

    qc = probe_media(destination)
    video = next(stream for stream in qc["streams"] if stream.get("codec_type") == "video")
    audio = next((stream for stream in qc["streams"] if stream.get("codec_type") == "audio"), None)
    if video.get("width") != profile.width or video.get("height") != profile.height or audio is None:
        raise VideoRuntimeError("Final video QC failed: dimensions or audio stream do not match profile")
    return {
        "path": str(destination),
        "duration_sec": qc["format"].get("duration"),
        "width": video.get("width"),
        "height": video.get("height"),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
    }
