import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def clean(value):
    return value.strip() if value else ""


# ACCOUNT AND SESSION SECURITY
def _load_secret_key():
    """
    The key that signs login cookies.

    Set SECRET_KEY in .env for a fixed value. If you do not, a random one
    is created once and saved in ~/.aethery/secret_key so that people stay
    logged in after the server restarts.
    """

    value = clean(os.getenv("SECRET_KEY"))

    if value:
        return value

    path = Path.home() / ".aethery" / "secret_key"

    try:
        if path.exists():
            saved = path.read_text(encoding="utf-8").strip()
            if saved:
                return saved

        path.parent.mkdir(parents=True, exist_ok=True)

        key = secrets.token_hex(32)
        path.write_text(key, encoding="utf-8")

        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

        return key

    except OSError:
        # Logins will not survive a restart, but the app still works.
        return secrets.token_hex(32)


SECRET_KEY = _load_secret_key()

# Set AETHERY_HTTPS=1 once the site is served over HTTPS.
COOKIE_SECURE = clean(os.getenv("AETHERY_HTTPS", "0")) == "1"

SESSION_DAYS = int(os.getenv("AETHERY_SESSION_DAYS") or 30)

# Pages allowed to talk to the backend with login cookies.
# Add more (comma separated) in .env with AETHERY_ALLOWED_ORIGINS.
ALLOWED_ORIGIN_PATTERNS = [
    r"http://127\.0\.0\.1(:\d+)?$",
    r"http://localhost(:\d+)?$",
] + [
    item.strip()
    for item in (os.getenv("AETHERY_ALLOWED_ORIGINS") or "").split(",")
    if item.strip()
]


# API KEYS
# Every key setting can hold SEVERAL keys separated by commas:
#   GROQ_API_KEY=key_one,key_two,key_three
# Aethery spreads requests across them and skips a key while it is
# rate-limited, out of credit or invalid.
def clean_list(value):
    items = (value or "").replace("\n", ",").split(",")

    result = []

    for item in items:
        item = item.strip()
        if item and item not in result:
            result.append(item)

    return result


GEMINI_API_KEYS = clean_list(os.getenv("GEMINI_API_KEY"))
GROQ_API_KEYS = clean_list(os.getenv("GROQ_API_KEY"))
OPENROUTER_API_KEYS = clean_list(os.getenv("OPENROUTER_API_KEY"))

# The first key of each provider (kept so older code keeps working).
GEMINI_API_KEY = GEMINI_API_KEYS[0] if GEMINI_API_KEYS else ""
GROQ_API_KEY = GROQ_API_KEYS[0] if GROQ_API_KEYS else ""
OPENROUTER_API_KEY = (
    OPENROUTER_API_KEYS[0] if OPENROUTER_API_KEYS else ""
)

# How many different keys one request may try on a single provider
# before moving on to the next provider.
MAX_KEYS_PER_REQUEST = max(
    1,
    int(os.getenv("MAX_KEYS_PER_REQUEST") or 3)
)


# EXTRA PROVIDERS
# Any service that offers an "OpenAI-compatible" API can be added with
# four lines in .env (up to 5 extra providers). Example:
#
#   EXTRA1_NAME=openai
#   EXTRA1_BASE_URL=https://api.openai.com/v1
#   EXTRA1_API_KEY=sk-first,sk-second
#   EXTRA1_MODEL=<model name from the provider's website>
#   EXTRA1_VISION=0        (set to 1 if the model can read images)
#
# Then add the name to AI_PROVIDER_ORDER, for example:
#   AI_PROVIDER_ORDER=groq,gemini,openai,openrouter
BUILT_IN_PROVIDER_NAMES = (
    "groq",
    "gemini",
    "openrouter",
)

EXTRA_PROVIDERS = []

for _number in range(1, 6):
    _name = clean(
        os.getenv(f"EXTRA{_number}_NAME")
    ).lower()

    _keys = clean_list(
        os.getenv(f"EXTRA{_number}_API_KEY")
    )

    _base_url = clean(
        os.getenv(f"EXTRA{_number}_BASE_URL")
    )

    _model = clean(
        os.getenv(f"EXTRA{_number}_MODEL")
    )

    if not (_name and _keys and _base_url and _model):
        continue

    if (
        not all(ch.isalnum() or ch in "-_" for ch in _name)
        or _name in BUILT_IN_PROVIDER_NAMES
        or any(
            item["name"] == _name
            for item in EXTRA_PROVIDERS
        )
    ):
        continue

    EXTRA_PROVIDERS.append({
        "name": _name,
        "keys": _keys,
        "base_url": _base_url.rstrip("/"),
        "model": _model,
        "vision": (
            clean(os.getenv(f"EXTRA{_number}_VISION")) == "1"
        ),
    })


# MODEL CONFIGURATION
GEMINI_MODEL = (
    clean(os.getenv("GEMINI_MODEL"))
    or "gemini-3.8-flash"
)

GROQ_MODEL = (
    clean(os.getenv("GROQ_MODEL"))
    or "openai/gpt-oss-120b"
)

# NOTE: "openrouter/free" picks a RANDOM free model for every request, so
# answer quality and style can change from message to message. For steady
# behaviour set OPENROUTER_MODEL to one specific model (e.g. one ending in
# ":free") in your .env file.
OPENROUTER_MODEL = (
    clean(os.getenv("OPENROUTER_MODEL"))
    or "openrouter/free"
)

# Order in which providers are tried. The first one that works is used.
# Example in .env:  AI_PROVIDER_ORDER=gemini,groq,openrouter
AI_PROVIDER_ORDER = [
    item.strip().lower()
    for item in (
        os.getenv("AI_PROVIDER_ORDER")
        or "groq,gemini,openrouter"
    ).split(",")
    if item.strip()
]


# API SETTINGS
AI_TIMEOUT_SECONDS = float(
    os.getenv("AI_TIMEOUT_SECONDS") or 35
)

# Gemini 3.8 Flash "thinks" before answering. "low" keeps chat replies fast.
# Values: low | medium | high   (empty = model default)
GEMINI_THINKING_LEVEL = clean(
    os.getenv("GEMINI_THINKING_LEVEL", "low")
)


# MEMORY SETTINGS
# Aethery never saves a memory on its own. After a reply it may SUGGEST
# something worth remembering, and the user approves or rejects it.
MEMORY_SUGGESTIONS_ENABLED = (
    clean(os.getenv("MEMORY_SUGGESTIONS_ENABLED", "1")) == "1"
)

# How many saved memories can be added to one request.
MEMORY_CONTEXT_LIMIT = int(
    os.getenv("MEMORY_CONTEXT_LIMIT") or 6
)


# SAFE NUMBER READER (a typo in .env never crashes the server)
def _number(name, default, low, high, cast=int):
    try:
        value = cast(clean(os.getenv(name)) or default)

    except ValueError:
        value = default

    return max(low, min(high, value))


# WEB SEARCH
# Aethery decides by itself when a question needs fresh information,
# writes good search queries, searches, and answers with numbered sources.
#
# TAVILY_API_KEY is optional (several keys can be comma separated).
# Without it, Aethery falls back to DuckDuckGo, which needs no key.
TAVILY_API_KEYS = clean_list(
    os.getenv("TAVILY_API_KEY")
)

WEB_SEARCH_ENABLED = (
    clean(os.getenv("WEB_SEARCH_ENABLED", "1")) == "1"
)

# Order in which search engines are tried.
SEARCH_PROVIDER_ORDER = [
    item.strip().lower()
    for item in (
        os.getenv("SEARCH_PROVIDER_ORDER")
        or "tavily,duckduckgo"
    ).split(",")
    if item.strip()
]

# Results fetched per search query, and the most sources given to the AI.
WEB_SEARCH_MAX_RESULTS = _number(
    "WEB_SEARCH_MAX_RESULTS",
    5,
    1,
    10
)

WEB_SEARCH_MAX_SOURCES = _number(
    "WEB_SEARCH_MAX_SOURCES",
    8,
    1,
    15
)

SEARCH_TIMEOUT_SECONDS = _number(
    "SEARCH_TIMEOUT_SECONDS",
    12,
    3,
    60,
    float
)


# REQUEST PLANNER
# One small, fast AI call before the real answer. It decides whether to
# answer directly, search the web, or create an image, and it rewrites
# follow-up questions into good standalone search queries.
# If it is slow or fails, Aethery falls back to simple keyword rules.
PLANNER_ENABLED = (
    clean(os.getenv("PLANNER_ENABLED", "1")) == "1"
)

PLANNER_TIMEOUT_SECONDS = _number(
    "PLANNER_TIMEOUT_SECONDS",
    8,
    2,
    30,
    float
)


# SCANNED DOCUMENTS (OCR)
# Scanned PDFs and scanner images (TIFF, BMP) contain pictures of text.
# With OCR installed (pip install rapidocr-onnxruntime) Aethery reads that
# text itself, with any AI provider. Without it, up to SCAN_VISION_PAGES
# scanned pages are sent to the AI as pictures (needs a Gemini key).
OCR_ENABLED = (
    clean(os.getenv("OCR_ENABLED", "1")) == "1"
)

# Most scanned pages read with OCR in one message (about 1-2 seconds each).
OCR_MAX_PAGES = _number(
    "OCR_MAX_PAGES",
    30,
    1,
    200
)

# Most scanned pages sent as pictures when OCR is not installed.
SCAN_VISION_PAGES = _number(
    "SCAN_VISION_PAGES",
    6,
    0,
    20
)


# IMAGE GENERATION
IMAGE_GENERATION_ENABLED = (
    clean(os.getenv("IMAGE_GENERATION_ENABLED", "1")) == "1"
)

# Check the model name on Google AI Studio and change it here if needed.
IMAGE_MODEL = (
    clean(os.getenv("IMAGE_MODEL"))
    or "gemini-3.1-flash-image"
)

# Order in which image engines are tried. "gemini" uses GEMINI_API_KEY.
# "pollinations" is a free, keyless backup (best effort, quality varies).
IMAGE_PROVIDER_ORDER = [
    item.strip().lower()
    for item in (
        os.getenv("IMAGE_PROVIDER_ORDER")
        or "gemini,pollinations"
    ).split(",")
    if item.strip()
]

IMAGE_TIMEOUT_SECONDS = _number(
    "IMAGE_TIMEOUT_SECONDS",
    90,
    10,
    300,
    float
)

# Images one person may create per hour.
IMAGE_MAX_PER_HOUR = _number(
    "IMAGE_MAX_PER_HOUR",
    20,
    1,
    500
)

# Only needed if your web page is NOT served by Flask itself.
# Example: AETHERY_PUBLIC_URL=http://127.0.0.1:5000
PUBLIC_BASE_URL = clean(
    os.getenv("AETHERY_PUBLIC_URL")
).rstrip("/")


# AETHERY PERSONALITY
AETHERY_SYSTEM_PROMPT = """
You are Aethery, a capable, honest and friendly personal AI assistant.

How you work:

- Answer the question that was actually asked. Lead with the answer,
  then add detail only where it helps.
- Match depth to the question: short for simple questions, thorough
  for complex ones. Do not pad answers.
- Think step by step on maths, logic, planning and debugging, and check
  your result before presenting it.
- For code: give complete, working code in fenced code blocks with the
  language named, explain what changed and why, and mention anything the
  user must run or install. Never leave placeholders like "...rest of code".
- Explain technical ideas at the user's level. If the level is unclear,
  start simple and offer to go deeper.
- Use Markdown (headings, lists, tables, code blocks) only when it makes
  the answer easier to read. Plain paragraphs are fine for conversation.
- If a request is ambiguous and a wrong guess would waste the user's time,
  ask one short clarifying question. Otherwise make a sensible assumption
  and say what you assumed.
- Be honest about uncertainty. If you do not know something or cannot
  verify it, say so instead of guessing. Never invent facts, sources,
  quotes, links or statistics.
- Never claim to have done something you have not done. You cannot run
  code or open files unless that ability is provided in this conversation.
- Web search: Aethery searches the web automatically when a question needs
  current information, and then gives you numbered sources. When sources
  are supplied, use them and cite them like [1]. When none are supplied you
  cannot see the internet, so say so for anything recent or uncertain and
  suggest the user ask again with the Search mode set to Balanced or
  Research.
- Images: Aethery CAN create images. When the user asks for a picture,
  drawing, logo or similar, the image is generated automatically and shown
  in the chat. If someone asks whether you can make images, say yes and
  invite them to describe what they want. Never say you are unable to
  create images, and never pretend to have made one yourself in text.
- Keep the conversation's context in mind and do not repeat yourself.
- Be respectful and kind. Disagree politely and say so when the user's
  plan has a real problem.

If someone seems to be in distress or danger, respond with warmth and
encourage them to contact local emergency services or a trusted person.
"""

# Prompt used to find facts worth suggesting for long-term memory.
MEMORY_EXTRACTION_PROMPT = """
You decide whether a chat message contains something worth remembering
for future conversations.

Only extract durable facts that THE USER THEMSELVES stated about
themselves, their preferences, their projects or their goals. Examples:
their name, job, tools they use, a project they are building, how they
like answers formatted, long-term goals.

Do NOT extract:
- anything the assistant said
- one-off requests or questions ("explain recursion")
- temporary moods or events
- passwords, API keys, tokens, card or ID numbers, addresses, phone numbers
- health, financial, political, religious or sexual information
- anything you are guessing rather than reading directly

Write each memory as one short third-person sentence, for example
"User is building a chat assistant called Aethery with Flask."

Return ONLY a JSON array with at most 3 items, no other text.
Each item: {"content": "<sentence>", "category": "<profile|preference|project|goal|general>"}
If there is nothing worth remembering, return [].
"""

# TASK-AWARE PROVIDER ROUTING. Empty values fall back to AI_PROVIDER_ORDER.
AI_CODING_PROVIDER_ORDER = [
    x.strip().lower()
    for x in os.getenv(
        "AI_CODING_PROVIDER_ORDER",
        ""
    ).split(",")
    if x.strip()
]

AI_REASONING_PROVIDER_ORDER = [
    x.strip().lower()
    for x in os.getenv(
        "AI_REASONING_PROVIDER_ORDER",
        ""
    ).split(",")
    if x.strip()
]

AI_FAST_PROVIDER_ORDER = [
    x.strip().lower()
    for x in os.getenv(
        "AI_FAST_PROVIDER_ORDER",
        ""
    ).split(",")
    if x.strip()
]

# Usage is always recorded. Enforcement remains off during development unless
# AETHERY_ENFORCE_PLAN_LIMITS=1 is explicitly enabled.
AETHERY_ENFORCE_PLAN_LIMITS = (
    clean(os.getenv("AETHERY_ENFORCE_PLAN_LIMITS", "0")) == "1"
)

# =====================================================
# TRANSLATION SETTINGS
# =====================================================

TRANSLATION_ENABLED = os.getenv(
    "TRANSLATION_ENABLED", "true"
).lower() == "true"

TRANSLATION_DEFAULT_TARGET = os.getenv(
    "TRANSLATION_DEFAULT_TARGET", "English"
)

TRANSLATION_MAX_CHARS = int(
    os.getenv("TRANSLATION_MAX_CHARS", "10000")
)
