"""Resource-bounded PyAV probe for attacker-controlled forum video files."""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path


MAX_VIDEO_DURATION_SECONDS = 30.0
MAX_VIDEO_WIDTH = 1920
MAX_VIDEO_HEIGHT = 1080
MAX_VIDEO_FRAMES = 1800
MAX_AUDIO_FRAMES = 3000
MAX_MEDIA_PACKETS = 10_000
MAX_VIDEO_FRAME_RATE = 60.0
MAX_AUDIO_SAMPLE_RATE = 48_000
MAX_AUDIO_CHANNELS = 2
EXPECTED_CONTAINER_NAMES = {"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}
MAX_PROBE_ADDRESS_SPACE_BYTES = 512 * 1024 * 1024
MAX_PROBE_CPU_SECONDS = 4
MAX_PROBE_OPEN_FILES = 32


class InvalidForumVideo(ValueError):
    """Represent media that cannot satisfy the bounded forum contract."""


def probe_video(path: Path) -> dict[str, object]:
    """Parse and completely decode a local, quarantined MP4 file.

    :param path: Exact temporary path created by the parent web process.
    :return: Small JSON-serializable metadata record for a valid video.
    :raises InvalidForumVideo: If the container, streams, dimensions, duration,
        codecs, or any decoded frame are invalid.
    """
    try:
        import av
    except ImportError as exc:
        raise RuntimeError("PyAV is not installed") from exc

    av.logging.set_level(av.logging.PANIC)
    try:
        with av.open(
            str(path),
            mode="r",
            options={"protocol_whitelist": "file"},
        ) as container:
            container_names = {
                name.strip().lower()
                for name in str(container.format.name or "").split(",")
                if name.strip()
            }
            if not container_names & EXPECTED_CONTAINER_NAMES:
                raise InvalidForumVideo("unsupported container")
            all_streams = tuple(container.streams)
            video_streams = tuple(container.streams.video)
            audio_streams = tuple(container.streams.audio)
            if len(video_streams) != 1:
                raise InvalidForumVideo("exactly one video stream is required")
            if len(audio_streams) > 1 or len(all_streams) != (
                len(video_streams) + len(audio_streams)
            ):
                raise InvalidForumVideo("unsupported or excessive media streams")

            stream = video_streams[0]
            stream.codec_context.thread_count = 1
            video_codec = str(stream.codec_context.codec.name or "").lower()
            if video_codec != "h264":
                raise InvalidForumVideo("the video codec must be H.264")
            width = int(stream.codec_context.width or 0)
            height = int(stream.codec_context.height or 0)
            if (
                width <= 0
                or height <= 0
                or width > MAX_VIDEO_WIDTH
                or height > MAX_VIDEO_HEIGHT
            ):
                raise InvalidForumVideo("video dimensions are outside policy")
            pixel_format = getattr(stream.codec_context.format, "name", "")
            if pixel_format not in {"yuv420p", "yuvj420p"}:
                raise InvalidForumVideo("the video pixel format is unsupported")
            frame_rate = _finite_positive_float(
                stream.average_rate or stream.base_rate
            )
            if frame_rate is None or frame_rate > MAX_VIDEO_FRAME_RATE:
                raise InvalidForumVideo("video frame rate is outside policy")

            audio_stream = audio_streams[0] if audio_streams else None
            if audio_stream is not None:
                audio_stream.codec_context.thread_count = 1
                audio_codec = str(
                    audio_stream.codec_context.codec.name or ""
                ).lower()
                if audio_codec != "aac":
                    raise InvalidForumVideo("the audio codec must be AAC")
                sample_rate = int(audio_stream.codec_context.sample_rate or 0)
                layout = audio_stream.codec_context.layout
                channel_count = len(layout.channels) if layout is not None else 0
                if (
                    sample_rate <= 0
                    or sample_rate > MAX_AUDIO_SAMPLE_RATE
                    or channel_count <= 0
                    or channel_count > MAX_AUDIO_CHANNELS
                ):
                    raise InvalidForumVideo("audio properties are outside policy")

            duration_seconds = _duration_seconds(
                container,
                all_streams,
                av.time_base,
            )
            if duration_seconds is None or not 0 < duration_seconds <= MAX_VIDEO_DURATION_SECONDS:
                raise InvalidForumVideo("video duration is outside policy")

            video_frame_count = 0
            audio_frame_count = 0
            audio_decoded_seconds = 0.0
            latest_decoded_timestamp = 0.0
            packet_count = 0
            try:
                for packet in container.demux(*all_streams):
                    packet_count += 1
                    if packet_count > MAX_MEDIA_PACKETS:
                        raise InvalidForumVideo("video contains too many packets")
                    for frame in packet.decode():
                        if isinstance(frame, av.VideoFrame):
                            video_frame_count += 1
                            if (
                                video_frame_count > MAX_VIDEO_FRAMES
                                or frame.width <= 0
                                or frame.height <= 0
                                or frame.width > MAX_VIDEO_WIDTH
                                or frame.height > MAX_VIDEO_HEIGHT
                                or frame.format.name not in {"yuv420p", "yuvj420p"}
                            ):
                                raise InvalidForumVideo(
                                    "decoded video frames are outside policy"
                                )
                            frame_time = _finite_nonnegative_float(frame.time)
                            if frame_time is not None:
                                latest_decoded_timestamp = max(
                                    latest_decoded_timestamp,
                                    frame_time,
                                )
                        elif isinstance(frame, av.AudioFrame):
                            audio_frame_count += 1
                            decoded_sample_rate = int(frame.sample_rate or 0)
                            decoded_channels = len(frame.layout.channels)
                            if (
                                audio_frame_count > MAX_AUDIO_FRAMES
                                or decoded_sample_rate <= 0
                                or decoded_sample_rate > MAX_AUDIO_SAMPLE_RATE
                                or decoded_channels <= 0
                                or decoded_channels > MAX_AUDIO_CHANNELS
                            ):
                                raise InvalidForumVideo(
                                    "decoded audio frames are outside policy"
                                )
                            audio_decoded_seconds += (
                                frame.samples / float(decoded_sample_rate)
                            )
                            frame_time = _finite_nonnegative_float(frame.time)
                            if frame_time is not None:
                                latest_decoded_timestamp = max(
                                    latest_decoded_timestamp,
                                    frame_time,
                                )
                        else:
                            raise InvalidForumVideo(
                                "the file decoded an unsupported frame type"
                            )
            except av.error.FFmpegError as exc:
                raise InvalidForumVideo(
                    "the complete video stream is not decodable"
                ) from exc
            if video_frame_count == 0:
                raise InvalidForumVideo("video has no decodable frame")
            if audio_stream is not None and audio_frame_count == 0:
                raise InvalidForumVideo("audio stream has no decodable frame")
            if (
                video_frame_count / frame_rate > MAX_VIDEO_DURATION_SECONDS + 0.1
                or audio_decoded_seconds > MAX_VIDEO_DURATION_SECONDS + 0.1
                or latest_decoded_timestamp > MAX_VIDEO_DURATION_SECONDS + 0.1
            ):
                raise InvalidForumVideo("decoded media exceeds the duration policy")
            return {
                "valid": True,
                "duration_seconds": round(duration_seconds, 3),
                "width": width,
                "height": height,
                "video_frames": video_frame_count,
                "has_audio": audio_stream is not None,
            }
    except InvalidForumVideo:
        raise
    except (OSError, ValueError, av.error.FFmpegError) as exc:
        raise InvalidForumVideo("video parser rejected the file") from exc


def _duration_seconds(
    container: object,
    streams: tuple[object, ...],
    time_base: int,
) -> float | None:
    """Return the maximum positive container or stream duration."""
    candidates: list[float] = []
    container_duration = getattr(container, "duration", None)
    if isinstance(container_duration, int) and container_duration > 0:
        candidates.append(container_duration / float(time_base))
    for stream in streams:
        stream_duration = getattr(stream, "duration", None)
        stream_time_base = getattr(stream, "time_base", None)
        if stream_duration is None or stream_time_base is None:
            continue
        try:
            duration = float(stream_duration * stream_time_base)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(duration) and duration > 0:
            candidates.append(duration)
    return max(candidates) if candidates else None


def _finite_positive_float(value: object) -> float | None:
    """Convert a rational-like value to a finite positive float."""
    try:
        normalized = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if normalized <= 0 or not math.isfinite(normalized):
        return None
    return normalized


def _finite_nonnegative_float(value: object) -> float | None:
    """Convert an optional timestamp to a finite nonnegative float."""
    try:
        normalized = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if normalized < 0 or not math.isfinite(normalized):
        return None
    return normalized


def _apply_process_limits() -> None:
    """Bound parser damage on POSIX before loading native FFmpeg libraries."""
    if os.name != "posix":
        return
    try:
        import resource

        resource.setrlimit(
            resource.RLIMIT_AS,
            (MAX_PROBE_ADDRESS_SPACE_BYTES, MAX_PROBE_ADDRESS_SPACE_BYTES),
        )
        resource.setrlimit(
            resource.RLIMIT_CPU,
            (MAX_PROBE_CPU_SECONDS, MAX_PROBE_CPU_SECONDS),
        )
        resource.setrlimit(
            resource.RLIMIT_NOFILE,
            (MAX_PROBE_OPEN_FILES, MAX_PROBE_OPEN_FILES),
        )
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, OSError, ValueError) as exc:
        raise RuntimeError("video probe resource limits are unavailable") from exc


def main(argv: list[str] | None = None) -> int:
    """Run the isolated probe and emit one bounded JSON result."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print(json.dumps({"valid": False, "error": "invalid arguments"}))
        return 3
    path = Path(arguments[0])
    try:
        _apply_process_limits()
        result = probe_video(path)
    except InvalidForumVideo as exc:
        print(json.dumps({"valid": False, "error": str(exc)}))
        return 2
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
