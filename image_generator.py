import base64
import importlib.util
import logging
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path

from ai_router import AIProviderError, KeyPool, cooldown_for
from usage_service import record_usage, count_recent_usage

from config import (
    GEMINI_API_KEYS,
    IMAGE_GENERATION_ENABLED,
    IMAGE_MAX_PER_HOUR,
    IMAGE_MODEL,
    IMAGE_PROVIDER_ORDER,
    IMAGE_TIMEOUT_SECONDS,
    MAX_KEYS_PER_REQUEST,
)

logger = logging.getLogger(__name__)

MAX_PROMPT_LENGTH = 5000
MAX_IMAGE_BYTES = 15 * 1024 * 1024


class ImageGenerationError(AIProviderError):
    """An image could not be created. The message is safe to show."""


class ImageRefused(ImageGenerationError):
    """The image model declined the request (safety rules)."""


# --------------------------------------------------
# PERSISTENT PER-USER LIMIT
# --------------------------------------------------

def check_image_quota(user_id):
    """Enforce the hourly image limit across restarts and workers."""
    used = count_recent_usage(
        user_id,
        "images",
        3600
    )

    if used >= IMAGE_MAX_PER_HOUR:
        raise ValueError(
            f"You have reached the limit of {IMAGE_MAX_PER_HOUR} "
            "images per hour. Please try again later."
        )


def record_image_use(user_id):
    record_usage(
        user_id,
        "images",
        provider="image_generation"
    )


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def _sniff_mime(data):
    """Identify real image bytes, so an error page is never saved."""

    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"

    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"

    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"

    return None


def _clean_prompt(prompt):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(
            "Please enter an image prompt."
        )

    prompt = prompt.strip()

    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(
            f"The image description is too long "
            f"(maximum {MAX_PROMPT_LENGTH} characters)."
        )

    return prompt


def _classify(error):
    """Turn an engine error into a short, safe category."""

    text = str(error).lower()

    status = (
        getattr(error, "status_code", None)
        or getattr(error, "code", None)
    )

    if (
        "limit: 0" in text
        or "billing" in text
        or "free tier" in text
    ):
        return "access"

    if (
        str(status) == "429"
        or "429" in text
        or "quota" in text
        or "rate limit" in text
        or "resource_exhausted" in text
        or "too many" in text
    ):
        return "rate"

    if (
        str(status) in ("401", "403")
        or "permission" in text
    ):
        return "access"

    if (
        "timed out" in text
        or "timeout" in text
    ):
        return "timeout"

    return "other"


# --------------------------------------------------
# GEMINI
# --------------------------------------------------

_gemini_pool = None
_gemini_pool_lock = threading.Lock()


def _get_gemini_pool():
    """Image keys rest separately from the chat keys."""

    global _gemini_pool

    with _gemini_pool_lock:
        if _gemini_pool is None:
            _gemini_pool = KeyPool(
                GEMINI_API_KEYS
            )

        return _gemini_pool


@lru_cache(maxsize=16)
def _gemini_client(api_key):
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=int(IMAGE_TIMEOUT_SECONDS * 1000)
        )
    )


def _gemini_with_key(key, prompt):
    from google.genai import types

    response = _gemini_client(key).models.generate_content(
        model=IMAGE_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_modalities=["TEXT", "IMAGE"]
        )
    )

    for candidate in (
        getattr(response, "candidates", None) or []
    ):
        content = getattr(
            candidate,
            "content",
            None
        )

        for part in (
            getattr(content, "parts", None) or []
        ):
            inline = getattr(
                part,
                "inline_data",
                None
            )

            if inline is not None and inline.data:
                data = inline.data

                mime = _sniff_mime(data)

                if mime:
                    return data, mime

    # No picture came back. Was it a deliberate refusal?
    feedback = getattr(
        response,
        "prompt_feedback",
        None
    )

    blocked = bool(
        getattr(feedback, "block_reason", None)
    )

    reasons = [
        str(
            getattr(candidate, "finish_reason", "") or ""
        ).upper()
        for candidate in (
            getattr(response, "candidates", None) or []
        )
    ]

    if blocked or any(
        word in reason
        for reason in reasons
        for word in (
            "SAFETY",
            "PROHIBITED",
            "BLOCK",
        )
    ):
        raise ImageRefused(
            "The image model declined this request. "
            "Try describing the picture differently."
        )

    raise ImageGenerationError(
        "Gemini returned no image."
    )


def _gemini(prompt):
    if not GEMINI_API_KEYS:
        raise ImageGenerationError(
            "No Gemini key is configured."
        )

    pool = _get_gemini_pool()
    last_error = None

    for key in pool.keys_to_try(
        MAX_KEYS_PER_REQUEST
    ):
        try:
            return _gemini_with_key(
                key,
                prompt
            )

        except ImageRefused:
            raise

        except Exception as error:
            last_error = error

            pool.penalize(
                key,
                cooldown_for(error)
            )

            logger.warning(
                "A Gemini image key failed: %s: %s",
                type(error).__name__,
                str(error)[:300]
            )

    failure = ImageGenerationError(
        "Gemini could not create the image "
        f"({type(last_error).__name__})."
    )

    failure.category = _classify(last_error)

    raise failure from last_error


# --------------------------------------------------
# POLLINATIONS (free backup, no key, best effort)
# --------------------------------------------------

def _pollinations(prompt):
    last_error = None

    # Two tries: the free service sometimes answers "busy" for a moment.
    for attempt in range(2):
        url = (
            "https://image.pollinations.ai/prompt/"
            + urllib.parse.quote(
                prompt[:1500],
                safe=""
            )
            + "?width=1024&height=1024&nologo=true&private=true"
            + f"&seed={random.randint(1, 999999)}"
        )

        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Aethery/1.0"
            }
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=IMAGE_TIMEOUT_SECONDS
            ) as response:
                data = response.read(
                    MAX_IMAGE_BYTES + 1
                )

            mime = _sniff_mime(data)

            if mime and len(data) <= MAX_IMAGE_BYTES:
                return data, mime

            last_error = ValueError(
                "the backup service returned no picture"
            )

        except (
            urllib.error.URLError,
            TimeoutError,
            OSError
        ) as error:
            last_error = error

        if attempt == 0:
            time.sleep(4)

    logger.warning(
        "Backup image service failed: %s: %s",
        type(last_error).__name__,
        str(last_error)[:300]
    )

    failure = ImageGenerationError(
        "The backup image service failed."
    )

    failure.category = _classify(last_error)

    raise failure from last_error


PROVIDERS = {
    "gemini": _gemini,
    "pollinations": _pollinations,
}


def _provider_ready(name):
    if name == "gemini":
        if not GEMINI_API_KEYS:
            return False

        try:
            return (
                importlib.util.find_spec("google.genai")
                is not None
            )

        except (ImportError, ValueError):
            # The google-genai package is not installed.
            return False

    return name == "pollinations"


# --------------------------------------------------
# MAIN FUNCTIONS
# --------------------------------------------------

def generate_image_bytes(prompt):
    """
    Create an image.

    Returns (image_bytes, mime_type, provider_name).
    Raises ValueError for a bad prompt and ImageGenerationError
    (with a message that is safe to show) when no engine could do it.
    """

    if not IMAGE_GENERATION_ENABLED:
        raise ImageGenerationError(
            "Image generation is turned off on this server."
        )

    prompt = _clean_prompt(prompt)

    usable = [
        name
        for name in IMAGE_PROVIDER_ORDER
        if (
            name in PROVIDERS
            and _provider_ready(name)
        )
    ]

    if not usable:
        raise ImageGenerationError(
            "Image generation is not set up. Add GEMINI_API_KEY to the "
            "backend .env file (or enable the pollinations backup)."
        )

    categories = []

    for name in usable:
        try:
            data, mime = PROVIDERS[name](prompt)

            logger.info(
                "%s created an image.",
                name
            )

            return data, mime, name

        except ImageRefused:
            # A refusal is final. Do not shop around for another engine.
            raise

        except Exception as error:
            categories.append(
                getattr(error, "category", None)
                or _classify(error)
            )

            logger.warning(
                "Image engine %s failed (%s). Trying the next one.",
                name,
                type(error).__name__
            )

    if "rate" in categories:
        raise ImageGenerationError(
            "The image service is busy or has reached its limit. "
            "Please wait a minute and try again."
        )

    if "access" in categories:
        raise ImageGenerationError(
            "Your Gemini key cannot create images right now. Image models "
            "often need billing enabled in Google AI Studio, or the "
            "daily free allowance is used up."
        )

    if "timeout" in categories:
        raise ImageGenerationError(
            "The image took too long to create. Please try again."
        )

    raise ImageGenerationError(
        "Image generation is unavailable right now. "
        "Please try again in a moment."
    )


def generate_image(prompt):
    """
    Older interface used by the /generate-image route.

    Returns {"image": base64 text, "mime_type": "...", "provider": "..."}.
    """

    data, mime, provider = generate_image_bytes(prompt)

    return {
        "image": base64.b64encode(data).decode("utf-8"),
        "mime_type": mime,
        "provider": provider,
    }


def image_status():
    return {
        "enabled": IMAGE_GENERATION_ENABLED,
        "model": IMAGE_MODEL,
        "engines": {
            name: _provider_ready(name)
            for name in IMAGE_PROVIDER_ORDER
            if name in PROVIDERS
        },
    }


# Run this file directly to test image generation:
#     python image_generator.py
if __name__ == "__main__":
    test_prompt = (
        "A beautiful futuristic city at sunset, "
        "cinematic lighting, highly detailed digital art."
    )

    print("Generating a test image...")

    image_bytes, mime_type, provider = generate_image_bytes(
        test_prompt
    )

    extension = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
    }.get(mime_type, ".webp")

    output_path = (
        Path(__file__).resolve().parent
        / ("image_test" + extension)
    )

    output_path.write_bytes(image_bytes)

    print(f"Created with {provider}.")
    print(f"Saved to: {output_path}")