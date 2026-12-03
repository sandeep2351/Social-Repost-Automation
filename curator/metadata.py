"""Generate YouTube title, description (with source credit), tags, and thumbnail text via Amazon Bedrock."""

from dataclasses import dataclass
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .config import Config
from .sources import DownloadedVideo


@dataclass
class VideoMetadata:
    title: str
    description: str
    tags: list[str]
    thumbnail_headline: str
    model_used: str = "fallback"


def _candidates(model_id: str, region: str) -> list[str]:
    options = [model_id]
    if region.startswith("ap-southeast") and "claude-haiku" in model_id:
        options.append("au.anthropic.claude-haiku-4-5-20251001-v1:0")
    if model_id.startswith("amazon.nova") or model_id.startswith("meta."):
        options.append("us." + model_id)
    if "claude-haiku" in model_id:
        options.extend(
            [
                "global.anthropic.claude-haiku-4-5-20251001-v1:0",
                "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            ]
        )
    unique: list[str] = []
    for option in options:
        if option and option not in unique:
            unique.append(option)
    return unique


def _converse(config: Config, model_id: str, prompt: str, max_tokens: int = 800) -> str:
    encoded = urllib.parse.quote(model_id, safe="")
    url = (
        f"https://bedrock-runtime.{config.bedrock_region}.amazonaws.com"
        f"/model/{encoded}/converse"
    )
    system_text = (
        "You package curated social videos for a YouTube channel. "
        "Reply with exactly one valid JSON object and no markdown."
    )
    body = {
        "system": [{"text": system_text}],
        "messages": [{"role": "user", "content": [{"text": prompt}]}],
        "inferenceConfig": {"maxTokens": max_tokens, "temperature": 0.6},
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {config.bedrock_token}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Bedrock {model_id} returned {error.code}: {detail}") from error

    parts = payload.get("output", {}).get("message", {}).get("content", [])
    text = "".join(part.get("text", "") for part in parts if isinstance(part, dict)).strip()
    if not text:
        raise RuntimeError(f"Bedrock {model_id} returned empty content")
    return text


def _ask_bedrock(config: Config, prompt: str) -> tuple[str, str]:
    models_to_try = _candidates(config.model_metadata, config.bedrock_region)
    for extra in _candidates(config.model_title, config.bedrock_region):
        if extra not in models_to_try:
            models_to_try.append(extra)

    last_error: Exception | None = None
    for candidate in models_to_try:
        try:
            return _converse(config, candidate, prompt), candidate
        except RuntimeError as error:
            last_error = error
            msg = str(error).lower()
            retryable = any(
                phrase in msg
                for phrase in (
                    "inference profile",
                    "on-demand",
                    "model identifier",
                    "not found",
                    "validationexception",
                    "access denied",
                    "not subscribed",
                    "unsupported",
                )
            )
            if not retryable:
                raise
    raise RuntimeError(str(last_error))


def _parse_json_object(raw: str) -> dict:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _credit_block(video: DownloadedVideo) -> str:
    urls = video.part_urls if len(video.part_urls) > 1 else [video.source_url]
    if len(urls) == 1:
        source_lines = f"Original Video: {urls[0]}"
    else:
        source_lines = "\n".join(
            f"Original Video (Part {idx + 1}): {u}" for idx, u in enumerate(urls)
        )
    return (
        "--- Source Credit ---\n"
        f"Creator / Channel: {video.channel_name} ({video.platform.title()})\n"
        f"Channel URL: {video.channel_url}\n"
        f"{source_lines}"
    )


def _fallback_metadata(video: DownloadedVideo) -> VideoMetadata:
    base_title = (video.original_title or f"{video.channel_name} Highlight").strip()
    base_title = re.sub(r"\s+", " ", base_title)[:95]
    summary = (video.original_description or base_title).strip()
    if len(summary) > 400:
        summary = summary[:397].rstrip() + "..."
    description = f"{summary}\n\n{_credit_block(video)}"
    headline_words = re.sub(r"[^a-zA-Z0-9\s!?'-]", "", base_title).split()[:5]
    headline = " ".join(headline_words).upper() or "WATCH THIS NOW"
    tags = video.tags[:10] if video.tags else [video.channel_name, video.platform, "shorts", "viral"]
    return VideoMetadata(
        title=base_title,
        description=description,
        tags=tags,
        thumbnail_headline=headline,
        model_used="fallback",
    )


def generate_metadata(
    config: Config, video: DownloadedVideo, *, use_ai: bool = True
) -> VideoMetadata:
    """Create YouTube title, description with source credit, tags, and thumbnail headline."""
    if not use_ai or not config.bedrock_token:
        return _fallback_metadata(video)

    is_short = video.duration is not None and video.duration <= 60
    prompt = f"""Generate YouTube packaging JSON for this curated public video.

Source platform: {video.platform}
Source channel: {video.channel_name} ({video.channel_url})
Niche/topic hint: {video.niche or "general"}
Duration seconds: {video.duration if video.duration is not None else "unknown"}
Original title/caption: {video.original_title[:250]}
Original description snippet: {video.original_description[:800]}
Existing tags: {", ".join(video.tags[:10])}

Return ONLY a JSON object with keys:
- "title": catchy, accurate YouTube title (max 85 characters; {"include #Shorts at end" if is_short else "no hashtags in title"})
- "description": 2-3 clear sentences describing what viewers will see, plus 3-5 relevant hashtags at the end of the paragraph (do NOT write the credit block; it will be appended automatically)
- "tags": list of 6 to 10 short search keywords
- "thumbnail_headline": 3 to 5 punchy uppercase words for the thumbnail overlay (never duplicate the full title verbatim; highlight the hook)
"""
    try:
        raw_reply, model_used = _ask_bedrock(config, prompt)
        data = _parse_json_object(raw_reply)
        title = re.sub(r"\s+", " ", str(data.get("title") or "")).strip()[:95]
        body_desc = str(data.get("description") or "").strip()
        tags_raw = data.get("tags") or []
        tags = [str(t).strip() for t in tags_raw if isinstance(t, str) and t.strip()][:12]
        headline = re.sub(r"\s+", " ", str(data.get("thumbnail_headline") or "")).strip()[:45]

        fallback = _fallback_metadata(video)
        if not title:
            title = fallback.title
        if not body_desc:
            body_desc = video.original_description[:300] or title
        if not tags:
            tags = fallback.tags
        if not headline:
            headline = fallback.thumbnail_headline

        full_description = f"{body_desc}\n\n{_credit_block(video)}"
        return VideoMetadata(
            title=title,
            description=full_description,
            tags=tags,
            thumbnail_headline=headline,
            model_used=model_used,
        )
    except Exception as exc:
        print(f"Bedrock metadata generation failed ({exc}); using fallback metadata.")
        return _fallback_metadata(video)
