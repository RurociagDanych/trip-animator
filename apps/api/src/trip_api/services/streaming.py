"""Range-aware video streaming responses."""

from __future__ import annotations

import logging

from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from trip_object_store import InvalidRangeError, ObjectStore

logger = logging.getLogger(__name__)


def stream_video_response(
    *,
    request: Request,
    store: ObjectStore,
    object_key: str,
    missing_detail: str,
    content_disposition: str,
    extra_headers: dict[str, str] | None = None,
) -> Response:
    range_header = request.headers.get("range")
    try:
        stream = store.open_stream(object_key, range_header=range_header)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=missing_detail) from exc
    except InvalidRangeError as exc:
        return Response(
            status_code=416,
            headers={"Content-Range": f"bytes */{exc.total_size}"},
        )

    headers: dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(stream.content_length),
        "Content-Disposition": content_disposition,
    }
    if extra_headers:
        headers.update(extra_headers)
    if stream.is_partial:
        headers["Content-Range"] = f"bytes {stream.start}-{stream.end}/{stream.total_size}"

    return StreamingResponse(
        stream.chunks,
        status_code=206 if stream.is_partial else 200,
        media_type="video/mp4",
        headers=headers,
    )
