"""Writes an H.264 MP4 from single pictures with PyAV, which brings its own encoder. No separate program is needed."""

from __future__ import annotations

import io
from collections.abc import Iterable
from fractions import Fraction
from pathlib import Path



def write_mp4(target: Path, frames: Iterable[bytes], width: int, height: int, fps: int) -> int:
    """`frames` are JPEG pictures of the given size. Returns how many were written."""
    count = 0
    # `faststart` puts the index first, so the preview plays before the file is loaded completely.
    import av  # loaded when a video is written, not at start

    with av.open(str(target), "w", format="mp4", options={"movflags": "+faststart"}) as output:
        stream = output.add_stream("libx264", rate=fps, options={"crf": "17", "preset": "medium"})
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.time_base = stream.codec_context.time_base = Fraction(1, fps)
        for data in frames:
            with av.open(io.BytesIO(data), format="jpeg_pipe") as picture:
                frame = next(picture.decode(video=0))
            if (frame.width, frame.height) != (width, height):
                raise ValueError(f"Frame {count} has {frame.width} x {frame.height} pixels, not {width} x {height}")
            frame = frame.reformat(format="yuv420p", src_colorspace="ITU601", dst_colorspace="ITU709",
                                   src_color_range="JPEG", dst_color_range="MPEG")
            frame.pts, frame.time_base = count, Fraction(1, fps)
            output.mux(stream.encode(frame))
            count += 1
        output.mux(stream.encode())
    return count
