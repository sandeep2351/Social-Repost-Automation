
import os
import io
import time
import uuid
import logging
import requests

from typing import Optional
from urllib.parse import urljoin

from dotenv import load_dotenv
from fastapi import FastAPI, UploadFile, File, Form, Header
from fastapi.responses import Response, JSONResponse

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("watermark-gateway")

app = FastAPI(
    title="Watermark Removal Gateway",
    version="1.0.0"
)

# ============================================================
# CONFIGURATION
# ============================================================

CLEANVID_KEY = os.getenv("CLEANVID_API_KEY", "")
PIXMIND_KEY = os.getenv("PIXMIND_API_KEY", "")
DEWATERMARK_KEY = os.getenv("DEWATERMARK_API_KEY", "")
ERASE_KEY = os.getenv("ERASEWATERMARK_API_KEY", "")

# Public URL of this gateway, required for PixMind.
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

# Optional authentication for your own gateway.
GATEWAY_API_KEY = os.getenv("GATEWAY_API_KEY", "")

MAX_FILE_SIZE = 200 * 1024 * 1024
POLL_INTERVAL = 5
MAX_POLL_TIME = 300

HTTP = requests.Session()


class ProviderError(Exception):
    pass


# ============================================================
# COMMON HELPERS
# ============================================================

def request_json(method, url, **kwargs):

    try:
        response = HTTP.request(
            method,
            url,
            timeout=(15, 60),
            **kwargs
        )

        try:
            data = response.json()
        except Exception:
            data = {}

        if response.status_code >= 400:
            raise ProviderError(
                f"HTTP {response.status_code}: "
                f"{data.get('msg') or data.get('detail') or response.text[:300]}"
            )

        return data

    except requests.RequestException as exc:
        raise ProviderError(str(exc))


def download_video(url, headers=None):

    response = HTTP.get(
        url,
        headers=headers or {},
        timeout=(20, 180),
        stream=True
    )

    response.raise_for_status()

    chunks = []
    total = 0

    for chunk in response.iter_content(1024 * 1024):

        if not chunk:
            continue

        total += len(chunk)

        if total > MAX_FILE_SIZE * 3:
            raise ProviderError("Output video exceeds configured limit")

        chunks.append(chunk)

    content = b"".join(chunks)

    if len(content) < 1024:
        raise ProviderError("Provider returned an empty or invalid video")

    return content


def poll_task(url, headers, success_states, failure_states):

    start = time.time()

    while time.time() - start < MAX_POLL_TIME:

        data = request_json(
            "GET",
            url,
            headers=headers
        )

        status = str(data.get("status", "")).lower()

        if status in success_states:
            return data

        if status in failure_states:
            raise ProviderError(
                str(data.get("error") or data.get("message") or status)
            )

        time.sleep(POLL_INTERVAL)

    raise ProviderError("Provider processing timeout")


def require_key(key, provider):

    if not key:
        raise ProviderError(f"{provider} API key is not configured")


# ============================================================
# PROVIDER 1: CLEANVID
# ============================================================

def cleanvid_remove(video_bytes, filename, options):

    require_key(CLEANVID_KEY, "CleanVid")

    base = "https://api.cleanvid.pro"

    headers = {
        "Authorization": f"Bearer {CLEANVID_KEY}"
    }

    extension = filename.rsplit(".", 1)[-1].lower()

    if extension not in ("mp4", "mov"):
        raise ProviderError("CleanVid supports MP4 and MOV")

    # Step 1: Obtain upload URL.

    upload = request_json(
        "GET",
        f"{base}/asset_uploadurl",
        headers=headers,
        params={"ext": extension}
    )

    if upload.get("code") != 0:
        raise ProviderError(upload.get("msg", "Upload URL failed"))

    data = upload["data"]

    upload_url = data["upload_url"]
    object_path = data["object_path"]
    upload_headers = data.get("headers", {})

    # Step 2: Upload video.

    response = HTTP.put(
        upload_url,
        data=video_bytes,
        headers=upload_headers,
        timeout=(30, 180)
    )

    response.raise_for_status()

    # Step 3: Create task.

    rect = options.get("rect")

    if rect:
        method = "box_removal"
    else:
        method = "fullvideo_removal"

    payload = {
        "task_name": f"gateway-{uuid.uuid4().hex[:12]}",
        "video_path": object_path,
        "method": method
    }

    if rect:
        payload["rect"] = rect

    created = request_json(
        "POST",
        f"{base}/videowatermark_removal",
        headers=headers,
        json=payload
    )

    if created.get("code") != 0:
        raise ProviderError(created.get("msg", "Task creation failed"))

    task_id = created["data"]["task_id"]

    # Step 4: Start task.

    started = request_json(
        "POST",
        f"{base}/task_start/{task_id}",
        headers=headers
    )

    if started.get("code") != 0:
        raise ProviderError(
            started.get("msg", "Insufficient credits or task failure")
        )

    # Step 5: Poll task.

    result = poll_task(
        f"{base}/task_result/{task_id}",
        headers,
        {"finished"},
        {"error", "failed", "cancelled"}
    )

    output_url = result.get("download_url")

    if not output_url:
        raise ProviderError("CleanVid returned no download URL")

    return download_video(output_url), "CleanVid"


# ============================================================
# PROVIDER 2: DEWATERMARK.AI
# ============================================================

def dewatermark_remove(video_bytes, filename, options):

    require_key(DEWATERMARK_KEY, "Dewatermark")

    base = "https://platform.dewatermark.ai"

    headers = {
        "X-API-KEY": DEWATERMARK_KEY
    }

    # Step 1: Generate upload URL.

    upload = request_json(
        "POST",
        f"{base}/api/video/v1/upload",
        headers=headers
    )

    task_id = upload["task_id"]
    upload_url = upload["upload_signed_url"]

    # Step 2: Upload video.

    response = HTTP.put(
        upload_url,
        data=video_bytes,
        headers={
            "Content-Type": "application/octet-stream"
        },
        timeout=(30, 180)
    )

    response.raise_for_status()

    # Step 3: Submit task.

    request_json(
        "POST",
        f"{base}/api/video/v1/tasks",
        headers=headers,
        json={"task_id": task_id}
    )

    # Step 4: Poll task.

    result = poll_task(
        f"{base}/api/video/v1/tasks/{task_id}",
        headers,
        {"completed"},
        {"failed"}
    )

    output_url = result.get("download_signed_url")

    if not output_url:
        raise ProviderError("Dewatermark returned no output URL")

    return download_video(output_url), "Dewatermark"


# ============================================================
# PROVIDER 3: ERASEWATERMARK.IO
# ============================================================

def erasewatermark_remove(video_bytes, filename, options):

    require_key(ERASE_KEY, "EraseWatermark")

    base = "https://api.erasewatermark.io"

    headers = {
        "Authorization": f"Bearer {ERASE_KEY}"
    }

    # Step 1: Submit video.

    mime = "video/mp4"

    response = HTTP.post(
        f"{base}/api/v1/watermark/video",
        headers=headers,
        files={
            "file": (
                filename,
                io.BytesIO(video_bytes),
                mime
            )
        },
        timeout=(30, 180)
    )

    response.raise_for_status()

    created = response.json()
    task_id = created["task_id"]

    # Step 2: Poll task.

    result = poll_task(
        f"{base}/api/v1/watermark/tasks/{task_id}",
        headers,
        {"completed"},
        {"failed"}
    )

    # Step 3: Download output.

    output_url = result.get("download_url")

    if output_url:
        if output_url.startswith("/"):
            output_url = urljoin(base, output_url)

        return download_video(output_url, headers), "EraseWatermark"

    file_id = result.get("file_id")

    if file_id:
        return download_video(
            f"{base}/api/v1/watermark/download/{file_id}",
            headers
        ), "EraseWatermark"

    raise ProviderError("EraseWatermark returned no output")


# ============================================================
# PROVIDER 4: PIXMIND
# ============================================================

def pixmind_remove(video_bytes, filename, options):

    require_key(PIXMIND_KEY, "PixMind")

    if not PUBLIC_BASE_URL:
        raise ProviderError(
            "PixMind skipped: PUBLIC_BASE_URL is not configured"
        )

    source_url = options.get("source_url")
    rect = options.get("rect")

    if not source_url or not rect:
        raise ProviderError(
            "PixMind requires public source_url and watermark rect"
        )

    base = "https://aihub-admin.aimix.pro/api-platform/v1"

    headers = {
        "Authorization": f"Bearer {PIXMIND_KEY}",
        "Idempotency-Key": str(uuid.uuid4())
    }

    payload = {
        "videoUrl": source_url,
        "engine": options.get("pixmind_engine", "base"),
        "method": "inpaint",
        "region": {
            "x1": rect["x"],
            "y1": rect["y"],
            "x2": rect["x"] + rect["w"],
            "y2": rect["y"] + rect["h"]
        }
    }

    created = request_json(
        "POST",
        f"{base}/video/remove-watermark",
        headers=headers,
        json=payload
    )

    if created.get("code") != 1000:
        raise ProviderError(
            created.get("message", "PixMind task creation failed")
        )

    data = created["data"]

    task_id = data["taskId"]

    status_url = data.get("statusUrl")

    if not status_url:
        status_url = (
            f"{base}/video/cleanup/tasks/{task_id}"
        )

    result = poll_task(
        status_url,
        headers,
        {"ready"},
        {"failed"}
    )

    output_url = result.get("videoUrl")

    if not output_url:
        raise ProviderError("PixMind returned no output URL")

    return download_video(output_url), "PixMind"


# ============================================================
# PROVIDER FALLBACK MANAGER
# ============================================================

PROVIDERS = [
    ("CleanVid", cleanvid_remove),
    ("Dewatermark", dewatermark_remove),
    ("EraseWatermark", erasewatermark_remove),
    ("PixMind", pixmind_remove)
]


def process_with_fallback(video_bytes, filename, options):

    failures = []

    for provider_name, provider_function in PROVIDERS:

        logger.info("Trying provider: %s", provider_name)

        try:

            output, provider = provider_function(
                video_bytes,
                filename,
                options
            )

            if not output:
                raise ProviderError("Empty output received")

            logger.info(
                "Watermark removal successful: %s",
                provider
            )

            return {
                "video": output,
                "removed": True,
                "provider": provider,
                "failures": failures
            }

        except Exception as exc:

            error = str(exc)

            logger.warning(
                "%s failed: %s",
                provider_name,
                error
            )

            failures.append({
                "provider": provider_name,
                "reason": error[:300]
            })

    # All providers failed.
    # Return original bytes without raising an error.

    logger.warning("All providers failed. Returning original video.")

    return {
        "video": video_bytes,
        "removed": False,
        "provider": None,
        "failures": failures
    }


# ============================================================
# SINGLE PUBLIC ENDPOINT
# ============================================================

@app.post("/api/v1/remove-watermark")
async def remove_watermark(
    video: UploadFile = File(...),

    # Optional public URL for PixMind.
    source_url: Optional[str] = Form(None),

    # Optional watermark rectangle.
    x: Optional[int] = Form(None),
    y: Optional[int] = Form(None),
    w: Optional[int] = Form(None),
    h: Optional[int] = Form(None),

    # Optional authentication for your gateway.
    x_gateway_key: Optional[str] = Header(None)
):

    # Gateway authentication.

    if GATEWAY_API_KEY:
        if x_gateway_key != GATEWAY_API_KEY:
            return JSONResponse(
                status_code=401,
                content={"error": "Unauthorized"}
            )

    filename = video.filename or "input.mp4"

    extension = filename.rsplit(".", 1)[-1].lower()

    if extension not in ("mp4", "mov"):
        return JSONResponse(
            status_code=400,
            content={"error": "Only MP4 and MOV are supported"}
        )

    # Read original video.

    original = await video.read()

    if not original:
        return JSONResponse(
            status_code=400,
            content={"error": "Empty video"}
        )

    if len(original) > MAX_FILE_SIZE:
        return JSONResponse(
            status_code=413,
            content={"error": "Video exceeds 200 MB"}
        )

    options = {
        "source_url": source_url
    }

    if None not in (x, y, w, h):
        if min(x, y, w, h) < 0 or w == 0 or h == 0:
            return JSONResponse(
                status_code=400,
                content={"error": "Invalid watermark rectangle"}
            )

        options["rect"] = {
            "x": x,
            "y": y,
            "w": w,
            "h": h
        }

    # Run fallback.

    result = process_with_fallback(
        original,
        filename,
        options
    )

    # Return MP4/MOV bytes.
    # Even when all providers fail, the original is returned.

    output_filename = (
        f"cleaned_{filename}"
        if result["removed"]
        else f"original_{filename}"
    )

    return Response(
        content=result["video"],
        media_type=(
            "video/quicktime"
            if extension == "mov"
            else "video/mp4"
        ),
        headers={
            "Content-Disposition":
                f'attachment; filename="{output_filename}"',

            "X-Watermark-Removed":
                str(result["removed"]).lower(),

            "X-Provider":
                result["provider"] or "original",

            "X-Fallback":
                str(not result["removed"]).lower()
        }
    )


# ============================================================
# HEALTH CHECK
# ============================================================

@app.get("/health")
def health():

    return {
        "status": "healthy",
        "providers": {
            "cleanvid": bool(CLEANVID_KEY),
            "dewatermark": bool(DEWATERMARK_KEY),
            "erasewatermark": bool(ERASE_KEY),
            "pixmind": bool(PIXMIND_KEY)
        }
    }


if __name__ == "__main__":

    import uvicorn

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8000
    )
