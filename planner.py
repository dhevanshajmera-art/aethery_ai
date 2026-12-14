"""
The "planner" runs before the real answer and decides what Aethery should do:

    answer  - reply from the model's own knowledge
    search  - search the web first, then answer with sources
    image   - create an image

It asks a small, fast AI call to decide (like ChatGPT and Claude do), and
rewrites follow-up questions into standalone search queries. If that call is
slow or fails, simple keyword rules take over, so chat never breaks.
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from ai_router import complete_text
from config import PLANNER_ENABLED, PLANNER_TIMEOUT_SECONDS
from tool_registry import list_tools

logger = logging.getLogger(__name__)

VALID_TOOLS = ("auto", "search", "image")

_executor = ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="planner"
)


# --------------------------------------------------
# KEYWORD RULES (used when the planner is unavailable)
# --------------------------------------------------

SEARCH_TERMS = (
    "latest", "recent", "today", "yesterday", "currently", "current",
    "now", "news", "updates", "update", "2026", "2027", "price",
    "prices", "cost", "weather", "release date", "new version",
    "this week", "this month", "this year", "search the web",
    "search online", "search for", "web search", "browse the web",
    "look it up", "look up", "look online", "check online",
    "find online", "verify online", "verify this online", "use the web",
    "recent developments",
)

EXPLICIT_SEARCH = re.compile(
    r"\b(search (the )?(web|internet|online)|search for|web search|"
    r"browse (the )?(web|internet)|look (it )?up|look online|"
    r"check online|find online|verify (this )?online|use the web|"
    r"google (it|this|that))\b",
    re.IGNORECASE
)

_IMAGE_NOUNS = (
    r"(?:image|picture|photo|photograph|illustration|drawing|painting|"
    r"sketch|logo|wallpaper|poster|icon|portrait|artwork|avatar|sticker|"
    r"banner|thumbnail|cartoon)"
)

_IMAGE_REQUEST = re.compile(
    r"\b(?:draw|paint|sketch|illustrate|render|generate|create|make|"
    r"design|produce)\b[^.?!\n]{0,60}?\b" + _IMAGE_NOUNS + r"s?\b",
    re.IGNORECASE
)

_DRAW_START = re.compile(
    r"^\s*(?:please\s+)?(?:draw|paint|sketch|illustrate)\b",
    re.IGNORECASE
)

# Words that usually mean "write code / explain" rather than "make a picture".
_NOT_IMAGE_CONTEXT = re.compile(
    r"\b(code|script|function|program|python|javascript|typescript|java|"
    r"html|css|react|flask|api|sql|library|package|upload|download|"
    r"resize|compress|convert|ocr|recogni[sz]e|classif\w*|dataset|model|"
    r"prompt|alt text|caption|describe|explain|analy[sz]e|how (?:do|can|to)|"
    r"how does|what is|what are|why)\b",
    re.IGNORECASE
)


# Short follow-ups that only make sense right after Aethery made an image:
# "another one", "try again", "make it blue", "now with a hat" ...
_IMAGE_FOLLOWUP = re.compile(
    r"\b(another|again|one more|different one|variation|redo|regenerate|"
    r"retry|try again|make (?:it|them|this|that)|change (?:it|the|its)|"
    r"now (?:draw|make|do|show|with|in)|but (?:with|in|make)|instead|"
    r"bigger|smaller|darker|brighter|lighter|more \w+|less \w+|"
    r"add (?:a|an|some|the)|remove (?:the|a|an)|without)\b",
    re.IGNORECASE
)

_GENERATED_IMAGE_LINK = re.compile(
    r"/files/[0-9a-f]{32}/view"
)


def _last_assistant_was_image(history):
    for item in reversed(history or []):
        if (
            isinstance(item, dict)
            and item.get("role") == "assistant"
        ):
            return bool(
                _GENERATED_IMAGE_LINK.search(
                    str(item.get("content") or "")
                )
            )

    return False


def keyword_wants_search(message):
    lower = (message or "").lower()

    return any(
        re.search(
            r"\b" + re.escape(term) + r"\b",
            lower
        )
        for term in SEARCH_TERMS
    )


def looks_like_image_request(message):
    message = message or ""

    return bool(
        _DRAW_START.search(message)
        or _IMAGE_REQUEST.search(message)
    )


def _planner_worthwhile(message):
    """Skip the extra AI call for tiny or code-heavy messages."""

    if len(message) < 15:
        return False

    if message.count("```") >= 2:
        return False

    return (
        "?" in message
        or len(message) >= 40
        or keyword_wants_search(message)
    )


# --------------------------------------------------
# THE PLANNER AI CALL
# --------------------------------------------------

PLANNER_PROMPT = """
You are the routing step of an AI chat assistant called Aethery.
Read the latest user message (and the short conversation before it) and
choose ONE action.

"search" - the answer depends on information that is recent, changing or
that you may not reliably know: news, sports, prices, availability,
weather, releases and versions, who currently holds a role, laws and
rules, statistics, events after 2024, specific products, companies or
people you are unsure about, or the user asks to search, look up, verify
or find sources. Only choose it when CAPABILITIES says search=yes.

"image" - the user wants a NEW picture created: draw, paint, illustrate,
generate or design an image, logo, poster, wallpaper, avatar and so on
(also follow-ups such as "make it darker" right after an image). Only
choose it when CAPABILITIES says image=yes. Do NOT choose it when the user
wants code, instructions, a description or analysis of an existing image,
or a text-based diagram.

"tool" - use a registered safe tool only when the calculation should be
performed exactly by a tool. The only tool currently available to you is
calculator, and it accepts one arithmetic expression. Do not use it for
word problems that require interpretation or for general explanations.

"answer" - everything else: general knowledge, explanations, coding,
writing, translation, brainstorming, advice, chit-chat, and questions
about attached files or about the conversation itself.

If a factual question could have changed since 2024, prefer "search".

For "search": write 1 to MAX_QUERIES short, standalone web search queries
(2-8 words each). Resolve words like "it" or "that" using the
conversation. Add the current year only when recency matters. Use one
query for simple questions; use several only when they cover different
angles.

For "image": write image_prompt - a vivid, standalone description of the
picture (subject, style, setting, lighting, composition) in the user's
language. Resolve "it" or "that" from the conversation. Keep the user's
intent and do not add written text to the image unless they ask for it.

For "tool": return tool_name="calculator" and tool_arguments={"expression": "..."}.

Return ONLY a JSON object, with no markdown and no other text:
{"action": "answer" | "search" | "image" | "tool", "queries": [], "image_prompt": "", "tool_name": "", "tool_arguments": {}}
"""


def _clip(text, limit):
    text = re.sub(
        r"!\[[^\]]*\]\([^)]*\)",
        "[image]",
        text or ""
    )

    text = " ".join(text.split())

    return text[:limit]


def _history_text(history):
    lines = []

    for item in (history or [])[-4:]:
        if not isinstance(item, dict):
            continue

        role = (
            "User"
            if item.get("role") == "user"
            else "Assistant"
        )

        content = item.get("content")

        if isinstance(content, str) and content.strip():
            lines.append(
                f"{role}: {_clip(content, 300)}"
            )

    return "\n".join(lines) or "(none)"


def _parse_plan(text):
    text = (text or "").strip()

    text = re.sub(
        r"^```(?:json)?|```$",
        "",
        text,
        flags=re.MULTILINE
    ).strip()

    start = text.find("{")
    end = text.rfind("}")

    if start == -1 or end < start:
        return None

    try:
        data = json.loads(
            text[start:end + 1]
        )

    except json.JSONDecodeError:
        return None

    return data if isinstance(data, dict) else None


def _ask_planner(
    message,
    history,
    max_queries,
    search_ok,
    image_ok
):
    payload = (
        f"TODAY: {datetime.now().strftime('%A, %d %B %Y')}\n"
        f"CAPABILITIES: search={'yes' if search_ok else 'no'}, "
        f"image={'yes' if image_ok else 'no'}, safe_tools=calculator\n"
        f"MAX_QUERIES: {max_queries}\n\n"
        f"RECENT CONVERSATION:\n{_history_text(history)}\n\n"
        f"LATEST USER MESSAGE:\n{_clip(message, 1500)}"
    )

    future = _executor.submit(
        complete_text,
        PLANNER_PROMPT,
        payload
    )

    try:
        raw = future.result(
            timeout=PLANNER_TIMEOUT_SECONDS
        )

    except Exception as error:
        logger.warning(
            "Planner unavailable (%s). Using keyword rules.",
            type(error).__name__
        )

        return None

    plan = _parse_plan(raw)

    if plan is None:
        logger.warning(
            "Planner returned unreadable output."
        )

    return plan


def _clean_queries(value, limit):
    if not isinstance(value, list):
        return []

    queries = []

    for item in value:
        if not isinstance(item, str):
            continue

        item = " ".join(item.split())[:200]

        if (
            item
            and item.lower() not in [
                q.lower() for q in queries
            ]
        ):
            queries.append(item)

    return queries[:limit]


# --------------------------------------------------
# MAIN ENTRY POINT
# --------------------------------------------------

def plan_request(
    message,
    history=None,
    search_mode="balanced",
    tool="auto",
    has_attachments=False,
    search_enabled=True,
    image_enabled=True
):
    """
    Decide what to do with this message.

    Returns a dictionary:
        action:        "answer" | "search" | "image"
        queries:       search queries (when action is "search")
        image_prompt:  picture description (when action is "image")
        source:        "rules" or "planner" (for the logs)

    This function never raises.
    """

    message = (message or "").strip()

    result = {
        "action": "answer",
        "queries": [],
        "image_prompt": "",
        "tool_name": "",
        "tool_arguments": {},
        "source": "rules",
    }

    if not message:
        return result

    if tool not in VALID_TOOLS:
        tool = "auto"

    try:
        return _plan(
            message,
            history,
            search_mode,
            tool,
            has_attachments,
            search_enabled,
            image_enabled,
            result
        )

    except Exception:
        logger.exception(
            "Planning failed. Answering normally."
        )

        return result


def _plan(
    message,
    history,
    search_mode,
    tool,
    has_attachments,
    search_enabled,
    image_enabled,
    result
):
    use_planner = PLANNER_ENABLED

    # ------------- FOLLOW-UP TO A PICTURE JUST MADE -------------

    if (
        image_enabled
        and tool == "auto"
        and len(message) <= 120
        and _last_assistant_was_image(history)
        and not looks_like_image_request(message)
        and _IMAGE_FOLLOWUP.search(message)
    ):
        result["action"] = "image"
        result["image_prompt"] = message

        if use_planner:
            plan = _ask_planner(
                message,
                history,
                1,
                False,
                True
            )

            if plan:
                if plan.get("action") == "image":
                    prompt = plan.get("image_prompt")

                    if (
                        isinstance(prompt, str)
                        and prompt.strip()
                    ):
                        result["image_prompt"] = (
                            prompt.strip()[:2000]
                        )

                    result["source"] = "planner"

                    return result

                # The planner says this is not about the picture.
                result["action"] = "answer"
                result["image_prompt"] = ""
                result["source"] = "planner"

                return result

        # Planner unavailable: the wording and the previous picture
        # make an image follow-up the best guess.
        return result

    # ---------------- IMAGE ----------------

    wants_image = image_enabled and (
        tool == "image"
        or (
            tool == "auto"
            and looks_like_image_request(message)
        )
    )

    ambiguous_image = (
        wants_image
        and tool != "image"
        and bool(_NOT_IMAGE_CONTEXT.search(message))
    )

    if wants_image and not ambiguous_image:
        result["action"] = "image"
        result["image_prompt"] = message

        # A short follow-up like "make it blue" needs the conversation.
        if use_planner and history:
            plan = _ask_planner(
                message,
                history,
                1,
                False,
                True
            )

            if plan and plan.get("action") == "image":
                prompt = plan.get("image_prompt")

                if (
                    isinstance(prompt, str)
                    and prompt.strip()
                ):
                    result["image_prompt"] = (
                        prompt.strip()[:2000]
                    )

                    result["source"] = "planner"

        return result

    # ---------------- SEARCH ----------------

    search_allowed = search_enabled and (
        tool == "search"
        or search_mode != "quick"
    )

    explicit = bool(
        EXPLICIT_SEARCH.search(message)
    )

    # In Balanced mode a question about an attached file is not a web
    # question, unless the user clearly asks to search.
    if (
        tool == "auto"
        and search_mode == "balanced"
        and has_attachments
        and not explicit
    ):
        search_allowed = False

    forced_search = search_allowed and (
        tool == "search"
        or search_mode == "research"
    )

    max_queries = (
        3 if search_mode == "research" else 2
    )

    need_planner = use_planner and (
        ambiguous_image
        or (
            search_allowed
            and (
                forced_search
                or _planner_worthwhile(message)
            )
        )
    )

    plan = None

    if need_planner:
        plan = _ask_planner(
            message,
            history,
            max_queries,
            search_allowed,
            image_enabled
        )

    if plan:
        action = plan.get("action")

        if action == "image" and image_enabled:
            prompt = plan.get("image_prompt")

            result["action"] = "image"

            result["image_prompt"] = (
                prompt.strip()[:2000]
                if isinstance(prompt, str) and prompt.strip()
                else message
            )

            result["source"] = "planner"

            return result

        if action == "tool":
            tool_name = plan.get("tool_name")
            arguments = plan.get("tool_arguments")

            available = {
                item["name"]
                for item in list_tools()
                if item["enabled"]
            }

            if (
                tool_name in available
                and tool_name == "calculator"
                and isinstance(arguments, dict)
                and isinstance(
                    arguments.get("expression"),
                    str
                )
                and 0 < len(arguments["expression"]) <= 180
            ):
                result["action"] = "tool"
                result["tool_name"] = tool_name
                result["tool_arguments"] = {
                    "expression": arguments["expression"]
                }
                result["source"] = "planner"

                return result

        queries = _clean_queries(
            plan.get("queries"),
            max_queries
        )

        if search_allowed and (
            action == "search"
            or forced_search
        ):
            result["action"] = "search"
            result["queries"] = (
                queries or [message[:300]]
            )
            result["source"] = "planner"

            return result

        # The planner says a normal answer is best.
        result["source"] = "planner"

        return result

    # ----- planner not used or failed: keyword rules -----

    if search_allowed and (
        forced_search
        or explicit
        or keyword_wants_search(message)
    ):
        result["action"] = "search"
        result["queries"] = [message[:300]]

    return result