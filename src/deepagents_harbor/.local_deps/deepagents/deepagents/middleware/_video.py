import base64
import importlib.util
import io
import logging
import math
import time
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from langchain_core.messages.content import ContentBlock
else:
    ContentBlock = dict

logger = logging.getLogger(__name__)


MISSING_VIDEO_HINT = "Reading video files requires the optional video dependencies. Install them with `uv add 'deepagents[video]'`."
"""User-facing message shown when a video read is attempted without the `[video]` extra installed."""


@lru_cache(maxsize=1)
def video_dependencies_available() -> bool:

    try:
        return importlib.util.find_spec("av") is not None and importlib.util.find_spec("PIL.Image") is not None
    except (ImportError, ValueError):


        logger.warning("Video dependency probe failed; treating the [video] extra as unavailable.", exc_info=True)
        return False


MAX_VIDEO_SAMPLED_FRAMES: Final = 64
"""Upper bound on the number of frames emitted per video read."""

MAX_VIDEO_FRAME_PIXELS: Final = 1920 * 1080
"""Maximum pixel count a decoded frame may have before being downscaled."""

MAX_VIDEO_FRAME_SIDE: Final = 4096
"""Maximum width or height of a decoded frame before it is rejected."""

MAX_VIDEO_OUTPUT_WIDTH: Final = 1920
"""Target width (pixels) for frames emitted to the model."""

MAX_VIDEO_OUTPUT_HEIGHT: Final = 1080
"""Target height (pixels) for frames emitted to the model."""

MAX_VIDEO_EMITTED_BYTES: Final = 4 * 1024 * 1024
"""Maximum total encoded byte size for the frame set returned from one read."""

MAX_VIDEO_DECODE_SECONDS: Final = 10.0
"""Wall-clock deadline (seconds) for decoding frames in a single read call."""

_JPEG_QUALITY: Final = 85
"""JPEG quality (1-100) used when encoding sampled frames."""


class VideoExtractionError(RuntimeError):
    pass


def _import_av() -> Any:  # noqa: ANN401

    try:
        import av  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover
        msg = f"{MISSING_VIDEO_HINT} (underlying error: {exc})"
        raise VideoExtractionError(msg) from exc
    return av


def _format_timestamp(seconds: float) -> str:

    if seconds < 0:
        seconds = 0.0
    total_ms = round(seconds * 1000)
    hours, rem_ms = divmod(total_ms, 3_600_000)
    minutes, rem_ms = divmod(rem_ms, 60_000)
    secs, ms = divmod(rem_ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def extract_video_frames(
    content: bytes,
    *,
    offset_seconds: float,
    duration_seconds: float,
    sampling_rate: float,
) -> list[ContentBlock]:

    try:
        _validate_video_window(
            offset_seconds=offset_seconds,
            duration_seconds=duration_seconds,
            sampling_rate=sampling_rate,
        )
    except ValueError as exc:
        raise VideoExtractionError(str(exc)) from exc
    rate = float(sampling_rate)
    duration = float(duration_seconds)

    av = _import_av()
    container = _open_video_container(av, content)
    backend_error_types = _video_backend_error_types(av)
    try:
        try:
            video_stream = _find_video_stream(container)
            raw_time_base = video_stream.time_base
            if raw_time_base is None:
                msg = "Video stream has no time_base; cannot determine frame timestamps"
                raise VideoExtractionError(msg)
            time_base = float(raw_time_base)
            if time_base == 0.0:
                msg = "Video stream time_base is zero; cannot determine frame timestamps"
                raise VideoExtractionError(msg)
            stream_start_seconds = _stream_start_seconds(video_stream, time_base)
            if offset_seconds > 0:


                start_pts = _stream_start_pts(video_stream) + int(offset_seconds / time_base)
                container.seek(start_pts, any_frame=False, backward=True, stream=video_stream)

            blocks = list(
                _sample_frames_in_window(
                    container.decode(video_stream),
                    offset_seconds=offset_seconds,
                    duration_seconds=float(duration),
                    sampling_rate=rate,
                    time_base=time_base,
                    stream_start_seconds=stream_start_seconds,
                    deadline_seconds=time.monotonic() + MAX_VIDEO_DECODE_SECONDS,
                    decode_error_types=backend_error_types,
                )
            )
        except backend_error_types as exc:
            msg = f"Failed to decode video frames: {exc}"
            raise VideoExtractionError(msg) from exc
    finally:
        container.close()

    if not blocks:
        end_seconds = offset_seconds + duration
        msg = f"No frames decoded for window [{offset_seconds:.3f}s, {end_seconds:.3f}s)"
        raise VideoExtractionError(msg)
    return blocks


def _validate_video_window(*, offset_seconds: float, duration_seconds: float, sampling_rate: float) -> None:

    if offset_seconds < 0:
        msg = f"offset_seconds must be >= 0, got {offset_seconds!r}"
        raise ValueError(msg)
    if sampling_rate <= 0:
        msg = f"sampling_rate must be > 0, got {sampling_rate!r}"
        raise ValueError(msg)
    if duration_seconds <= 0:
        msg = f"duration_seconds must be > 0, got {duration_seconds!r}"
        raise ValueError(msg)


def _open_video_container(av: Any, content: bytes) -> Any:  # noqa: ANN401

    try:
        return av.open(io.BytesIO(content))
    except _video_backend_error_types(av) as exc:  # pragma: no cover
        msg = f"Failed to open video payload: {exc}"
        raise VideoExtractionError(msg) from exc


def _video_backend_error_types(av: Any) -> tuple[type[BaseException], ...]:  # noqa: ANN401

    errors: list[type[BaseException]] = [OSError]
    av_error = getattr(av, "error", None)
    for name in ("FFmpegError", "InvalidDataError"):
        error_type = getattr(av_error, name, None)
        if (
            isinstance(error_type, type)
            and issubclass(error_type, BaseException)
            and not any(issubclass(error_type, existing) for existing in errors)
        ):
            errors.append(error_type)
    return tuple(errors)


def _find_video_stream(container: Any) -> Any:  # noqa: ANN401

    video_stream = next((s for s in container.streams if s.type == "video"), None)
    if video_stream is None:
        msg = "Video payload contains no video stream"
        raise VideoExtractionError(msg)
    return video_stream


def _stream_start_pts(video_stream: Any) -> int:  # noqa: ANN401

    start_time = getattr(video_stream, "start_time", None)
    return int(start_time) if start_time is not None else 0


def _stream_start_seconds(video_stream: Any, time_base: float) -> float:  # noqa: ANN401

    return _stream_start_pts(video_stream) * time_base


def _frame_seconds(frame: Any, *, time_base: float, stream_start_seconds: float) -> float | None:  # noqa: ANN401

    pts = getattr(frame, "pts", None)
    if pts is not None:
        return max(0.0, float(pts) * time_base - stream_start_seconds)
    frame_time = getattr(frame, "time", None)
    if frame_time is not None:
        return max(0.0, float(frame_time) - stream_start_seconds)
    return None


def _frame_dimensions(frame: Any) -> tuple[int, int] | None:  # noqa: ANN401

    width = getattr(frame, "width", None)
    height = getattr(frame, "height", None)
    if width is None or height is None:
        return None
    return int(width), int(height)


def _validate_dimensions(width: int, height: int) -> None:

    if width <= 0 or height <= 0:
        return
    if width > MAX_VIDEO_FRAME_SIDE or height > MAX_VIDEO_FRAME_SIDE:
        msg = f"Video frame dimensions {width}x{height} exceed the maximum {MAX_VIDEO_FRAME_SIDE}px side"
        raise VideoExtractionError(msg)


def _check_decode_deadline(deadline_seconds: float | None) -> None:

    if deadline_seconds is not None and time.monotonic() > deadline_seconds:
        msg = f"Video decoding exceeded the {MAX_VIDEO_DECODE_SECONDS:.1f}s safety budget"
        raise VideoExtractionError(msg)


def _sample_frames_in_window(
    decoded_frames: Any,  # noqa: ANN401
    *,
    offset_seconds: float,
    duration_seconds: float,
    sampling_rate: float,
    time_base: float,
    stream_start_seconds: float = 0.0,
    deadline_seconds: float | None = None,
    decode_error_types: tuple[type[BaseException], ...] = (),
) -> list[ContentBlock]:

    frame_interval_seconds = 1.0 / sampling_rate
    end_seconds = offset_seconds + float(duration_seconds)
    next_emit_seconds = offset_seconds
    blocks: list[ContentBlock] = []
    emitted_frames = 0
    emitted_bytes = 0
    last_emitted_seconds: float | None = None
    truncated = False
    try:
        for frame in decoded_frames:
            _check_decode_deadline(deadline_seconds)
            frame_seconds = _frame_seconds(frame, time_base=time_base, stream_start_seconds=stream_start_seconds)
            if frame_seconds is None:
                continue
            if frame_seconds >= end_seconds:
                break
            if frame_seconds + 1e-6 < next_emit_seconds:
                continue
            if emitted_frames >= MAX_VIDEO_SAMPLED_FRAMES:
                truncated = True
                break

            jpeg_bytes = _encode_jpeg(frame)
            image_base64 = base64.b64encode(jpeg_bytes)
            ts = _format_timestamp(frame_seconds)
            text = f"Frame at t={ts}"
            next_block_bytes = len(text.encode()) + len(image_base64)
            if emitted_bytes + next_block_bytes > MAX_VIDEO_EMITTED_BYTES:
                if emitted_frames == 0:
                    msg = f"Video frame output exceeded the {MAX_VIDEO_EMITTED_BYTES} byte safety budget before emitting a frame"
                    raise VideoExtractionError(msg)
                truncated = True
                break

            blocks.append({"type": "text", "text": text})
            blocks.append(
                {
                    "type": "image",
                    "base64": image_base64.decode("ascii"),
                    "mime_type": "image/jpeg",
                }
            )
            emitted_frames += 1
            emitted_bytes += next_block_bytes
            last_emitted_seconds = frame_seconds
            emitted_index = math.floor((frame_seconds - offset_seconds) / frame_interval_seconds) + 1
            next_emit_seconds = max(
                next_emit_seconds + frame_interval_seconds,
                offset_seconds + frame_interval_seconds * emitted_index,
            )
    except decode_error_types as exc:
        msg = f"Failed to decode video frames: {exc}"
        raise VideoExtractionError(msg) from exc
    if truncated and last_emitted_seconds is not None:
        last_ts = _format_timestamp(last_emitted_seconds)
        blocks.append(
            {
                "type": "text",
                "text": (
                    f"Coverage truncated at t={last_ts}: the output or frame cap was reached "
                    f"before the full window was decoded. Continue from "
                    f"offset={last_emitted_seconds:.3f} to see the remaining frames."
                ),
            }
        )
    return blocks


def _encode_jpeg(frame: Any) -> bytes:  # noqa: ANN401

    try:
        from PIL import Image  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover
        msg = f"{MISSING_VIDEO_HINT} (underlying error: {exc})"
        raise VideoExtractionError(msg) from exc

    if dimensions := _frame_dimensions(frame):
        _validate_dimensions(*dimensions)

    img = frame.to_image() if hasattr(frame, "to_image") else Image.fromarray(frame.to_ndarray(format="rgb24"))
    _validate_dimensions(*img.size)
    width, height = img.size
    if width * height > MAX_VIDEO_FRAME_PIXELS or width > MAX_VIDEO_OUTPUT_WIDTH or height > MAX_VIDEO_OUTPUT_HEIGHT:
        img = img.copy()
        img.thumbnail((MAX_VIDEO_OUTPUT_WIDTH, MAX_VIDEO_OUTPUT_HEIGHT), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=_JPEG_QUALITY)
    return buf.getvalue()
