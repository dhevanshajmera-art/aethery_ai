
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
    """An image could not be created."""


class ImageRefused(ImageGenerationError):
    """The image model declined the request."""


# --------------------------------------------------
# IMAGE USAGE LIMITS
# --------------------------------------------------

def check_image_quota(user_id):
    used = count_recent_usage(user_id, "images", 3600)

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
# IMAGE HELPERS
# --------------------------------------------------

def _sniff_mime(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"

    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"

    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"

    return None


def _clean_prompt(prompt):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Please enter an image prompt.")

    prompt = prompt.strip()

    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(
            f"The image description is too long "
            f"(maximum {MAX_PROMPT_LENGTH} characters)."
        )

    return prompt


def _classify(error):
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

    if "timed out" in text or "timeout" in text:
        return "timeout"

    return "other"


def _image_result_from_response(response):
    """Extract actual image bytes from a Gemini response."""

    for candidate in getattr(response, "candidates", None) or []:
        content = getattr(candidate, "content", None)

        for part in getattr(content, "parts", None) or []:
            inline = getattr(part, "inline_data", None)

            if inline is None or not inline.data:
                continue

            data = inline.data

            if isinstance(data, str):
                try:
                    data = base64.b64decode(data)
                except Exception:
                    continue

            mime = _sniff_mime(data)

            if mime and len(data) <= MAX_IMAGE_BYTES:
                return data, mime

    feedback = getattr(response, "prompt_feedback", None)
    blocked = bool(getattr(feedback, "block_reason", None))

    reasons = [
        str(getattr(candidate, "finish_reason", "") or "").upper()
        for candidate in getattr(response, "candidates", None) or []
    ]

    if blocked or any(
        word in reason
        for reason in reasons
        for word in ("SAFETY", "PROHIBITED", "BLOCK")
    ):
        raise ImageRefused(
            "The image model declined this request. "
            "Try describing the picture differently."
        )

    raise ImageGenerationError("Gemini returned no image.")


# --------------------------------------------------
# GEMINI CLIENT AND KEY ROTATION
# --------------------------------------------------

_gemini_pool = None
_gemini_pool_lock = threading.Lock()


def _get_gemini_pool():
    global _gemini_pool

    with _gemini_pool_lock:
        if _gemini_pool is None:
            _gemini_pool = KeyPool(GEMINI_API_KEYS)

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


def _gemini_with_key(key, prompt, image_data=None, mime_type=None):
    from google.genai import types

    if image_data is None:
        contents = prompt
    else:
        image_part = types.Part.from_bytes(
            data=image_data,
            mime_type=mime_type
        )

        contents = [
            prompt,
            image_part,
        ]

    response = _gemini_client(key).models.generate_content(
        model=IMAGE_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            response_modalities=["TEXT", "IMAGE"]
        )
    )

    return _image_result_from_response(response)


def _run_gemini(prompt, image_data=None, mime_type=None):
    if not GEMINI_API_KEYS:
        raise ImageGenerationError(
            "No Gemini API key is configured."
        )

    pool = _get_gemini_pool()
    last_error = None

    for key in pool.keys_to_try(MAX_KEYS_PER_REQUEST):
        try:
            return _gemini_with_key(
                key,
                prompt,
                image_data=image_data,
                mime_type=mime_type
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
                "A Gemini image request failed: %s: %s",
                type(error).__name__,
                str(error)[:300]
            )

    failure = ImageGenerationError(
        "Gemini could not process the image request "
        f"({type(last_error).__name__ if last_error else 'UnknownError'})."
    )

    failure.category = _classify(last_error) if last_error else "other"

    raise failure from last_error


# --------------------------------------------------
# POLLINATIONS GENERATION BACKUP
# --------------------------------------------------

def _pollinations(prompt):
    last_error = None

    for attempt in range(2):
        url = (
            "https://image.pollinations.ai/prompt/"
            + urllib.parse.quote(prompt[:1500], safe="")
            + "?width=1024&height=1024&nologo=true&private=true"
            + f"&seed={random.randint(1, 999999)}"
        )

        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Aethery/1.0"}
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=IMAGE_TIMEOUT_SECONDS
            ) as response:
                data = response.read(MAX_IMAGE_BYTES + 1)

            mime = _sniff_mime(data)

            if mime and len(data) <= MAX_IMAGE_BYTES:
                return data, mime

            last_error = ValueError(
                "The backup service returned invalid image data."
            )

        except (
            urllib.error.URLError,
            TimeoutError,
            OSError
        ) as error:
            last_error = error

        if attempt == 0:
            time.sleep(4)

    failure = ImageGenerationError(
        "The backup image service failed."
    )

    failure.category = _classify(last_error)

    raise failure from last_error


PROVIDERS = {
    "gemini": _run_gemini,
    "pollinations": _pollinations,
}


def _provider_ready(name):
    if name == "gemini":
        if not GEMINI_API_KEYS:
            return False

        try:
            return importlib.util.find_spec("google.genai") is not None
        except (ImportError, ValueError):
            return False

    return name == "pollinations"


# --------------------------------------------------
# IMAGE GENERATION
# --------------------------------------------------

def generate_image_bytes(prompt):
    """
    Generate a new image.

    Returns:
        (image_bytes, mime_type, provider_name)
    """

    if not IMAGE_GENERATION_ENABLED:
        raise ImageGenerationError(
            "Image generation is turned off on this server."
        )

    prompt = _clean_prompt(prompt)

    usable = [
        name
        for name in IMAGE_PROVIDER_ORDER
        if name in PROVIDERS and _provider_ready(name)
    ]

    if not usable:
        raise ImageGenerationError(
            "Image generation is not configured. "
            "Check your Gemini API key and image provider settings."
        )

    categories = []

    for name in usable:
        try:
            data, mime = PROVIDERS[name](prompt)

            logger.info("%s created an image.", name)

            return data, mime, name

        except ImageRefused:
            raise

        except Exception as error:
            categories.append(
                getattr(error, "category", None) or _classify(error)
            )

            logger.warning(
                "Image provider %s failed: %s",
                name,
                type(error).__name__
            )

    if "rate" in categories:
        message = (
            "The image service is busy or has reached its limit. "
            "Please try again later."
        )
    elif "access" in categories:
        message = (
            "Your image provider cannot create images right now. "
            "Check its API access and billing settings."
        )
    elif "timeout" in categories:
        message = "The image took too long to create. Please try again."
    else:
        message = (
            "Image generation is unavailable right now. "
            "Please try again later."
        )

    raise ImageGenerationError(message)


# --------------------------------------------------
# IMAGE EDITING
# --------------------------------------------------

def edit_image_bytes(image_bytes, instruction, mime_type="image/png"):
    """
    Edit an existing image using Gemini.

    Returns:
        (edited_image_bytes, output_mime_type, provider_name)

    Pollinations is not used for editing because it is only
    configured here as a text-to-image provider.
    """

    if not IMAGE_GENERATION_ENABLED:
        raise ImageGenerationError(
            "Image editing is turned off on this server."
        )

    instruction = _clean_prompt(instruction)

    if not isinstance(image_bytes, bytes) or not image_bytes:
        raise ValueError("The attached image is empty or invalid.")

    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("The attached image is too large to edit.")

    detected_mime = _sniff_mime(image_bytes)

    if not detected_mime:
        raise ValueError(
            "The attached file is not a supported PNG, JPEG, or WebP image."
        )

    mime_type = detected_mime

    if not _provider_ready("gemini"):
        raise ImageGenerationError(
            "Image editing requires a configured Gemini API key "
            "and the google-genai package."
        )

    edit_prompt = (
        "Edit the supplied image according to the following instructions. "
        "Preserve the original subject and any details not specifically "
        "requested to change. Return the edited image.\n\n"
        f"EDIT INSTRUCTIONS:\n{instruction}"
    )

    data, output_mime = _run_gemini(
        edit_prompt,
        image_data=image_bytes,
        mime_type=mime_type
    )

    logger.info("Gemini edited an image successfully.")

    return data, output_mime, "gemini"


# --------------------------------------------------
# LEGACY INTERFACE
# --------------------------------------------------

def generate_image(prompt):
    """
    Older interface used by the /generate-image route.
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
        "editing": _provider_ready("gemini"),
    }


# --------------------------------------------------
# DIRECT TEST
# --------------------------------------------------

if __name__ == "__main__":
    test_prompt = (
        "A futuristic city at sunset, cinematic lighting, "
        "highly detailed digital art."
    )

    print("Generating a test image...")

    image_bytes, mime_type, provider = generate_image_bytes(test_prompt)

    extension = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
    }.get(mime_type, ".png")

    output_path = (
        __import__("pathlib").Path(__file__).resolve().parent
        / ("image_test" + extension)
    )

    output_path.write_bytes(image_bytes)

    print(f"Created with {provider}.")
    print(f"Saved to: {output_path}")
