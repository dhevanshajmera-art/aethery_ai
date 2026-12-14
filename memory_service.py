import json
import logging
import re

from ai_router import complete_text
from config import (
    MEMORY_CONTEXT_LIMIT,
    MEMORY_EXTRACTION_PROMPT,
    MEMORY_SUGGESTIONS_ENABLED,
)
from database import (
    create_memory_suggestion,
    get_memories,
    get_user_settings,
    search_memories,
)

logger = logging.getLogger(__name__)

# Memories in these categories are always offered to the AI,
# because they describe the user in general.
ALWAYS_INCLUDED_CATEGORIES = {
    "profile",
    "preference",
}

ALLOWED_CATEGORIES = {
    "profile",
    "preference",
    "project",
    "goal",
    "general",
}

# Safety net: never even suggest memories that look like secrets or
# sensitive personal data, whatever the AI returned.
SENSITIVE_PATTERN = re.compile(
    r"(password|passcode|api[\s_-]?key|secret|token|private key|"
    r"credit card|card number|cvv|iban|ssn|social security|"
    r"passport|aadhaar|aadhar|\bpan\b|\botp\b|"
    r"\b\d{9,}\b|"
    r"diagnos|medication|depress|anxiety|therapy|"
    r"salary|income|debt|loan|"
    r"religio|politic|sexual)",
    re.IGNORECASE
)


# --------------------------------------------------
# MEMORY CONTEXT FOR A REQUEST
# --------------------------------------------------

def build_memory_context(user_id, message):
    """
    Return the saved memories that may help answer this message,
    formatted as text for the AI, or None when there are none.
    """

    try:
        selected = {}

        for memory in get_memories(user_id):
            if memory["category"] in ALWAYS_INCLUDED_CATEGORIES:
                selected[memory["id"]] = memory

            if len(selected) >= 4:
                break

        for memory in search_memories(
            user_id,
            message,
            limit=MEMORY_CONTEXT_LIMIT
        ):
            selected.setdefault(
                memory["id"],
                memory
            )

        memories = list(
            selected.values()
        )[:MEMORY_CONTEXT_LIMIT]

        if not memories:
            return None

        return "\n".join(
            f"- ({memory['category']}) {memory['content']}"
            for memory in memories
        )

    except Exception:
        # Memory must never stop a normal reply.
        logger.exception(
            "Could not load saved memories."
        )

        return None


# --------------------------------------------------
# MEMORY SUGGESTIONS (USER MUST APPROVE)
# --------------------------------------------------

def _parse_suggestions(text):
    text = (text or "").strip()

    # Remove ```json fences if the model added them.
    text = re.sub(
        r"^```(?:json)?|```$",
        "",
        text,
        flags=re.MULTILINE
    ).strip()

    start = text.find("[")
    end = text.rfind("]")

    if start == -1 or end == -1 or end < start:
        return []

    try:
        data = json.loads(
            text[start:end + 1]
        )

    except json.JSONDecodeError:
        return []

    if not isinstance(data, list):
        return []

    return data


def suggest_memories(user_id, user_message):
    """
    Look at what the USER said and queue up to 3 memory suggestions.
    Nothing is saved to long-term memory until the user approves it.

    Returns a list of the new pending suggestions.
    """

    if not MEMORY_SUGGESTIONS_ENABLED:
        return []

    # Each person can switch suggestions off in Settings.
    if not get_user_settings(user_id).get(
        "memory_suggestions",
        True
    ):
        return []

    user_message = (user_message or "").strip()

    # Very short messages ("thanks", "ok") hold nothing worth keeping.
    if len(user_message) < 25:
        return []

    try:
        raw = complete_text(
            MEMORY_EXTRACTION_PROMPT,
            "USER MESSAGE:\n" + user_message[:4000]
        )

    except Exception:
        logger.exception(
            "Memory suggestion request failed."
        )

        return []

    created = []

    for item in _parse_suggestions(raw)[:3]:
        if not isinstance(item, dict):
            continue

        content = item.get("content")
        category = item.get("category", "general")

        if not isinstance(content, str) or not content.strip():
            continue

        content = content.strip()

        if len(content) > 300:
            continue

        if SENSITIVE_PATTERN.search(content):
            continue

        if category not in ALLOWED_CATEGORIES:
            category = "general"

        try:
            result = create_memory_suggestion(
                user_id,
                content,
                category
            )

        except ValueError:
            continue

        if result["created"]:
            created.append({
                "id": result["suggestion_id"],
                "content": content,
                "category": category,
            })

    return created