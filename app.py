from __future__ import annotations

from collections import defaultdict, deque
from datetime import timedelta
from functools import wraps
from io import BytesIO
import base64
import json
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any, Sequence

from flask import (
    Flask,
    Response,
    abort,
    g,
    jsonify,
    request,
    send_file,
    send_from_directory,
    session,
    stream_with_context,
)
from flask_cors import CORS
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

from config import (
    ALLOWED_ORIGIN_PATTERNS,
    COOKIE_SECURE,
    SECRET_KEY,
    SESSION_DAYS,
)

from database import (
    initialize_database,
    delete_conversation,
    get_connection,
    conversation_prefix,
    create_user,
    get_user,
    get_user_by_email,
    get_password_hash,
    update_display_name,
    update_password_hash,
    update_user_settings,
    delete_user_conversations,
    delete_user_account,
    export_user_data,
    get_memories,
    save_memory,
    update_memory,
    delete_memory,
    delete_all_memories,
    get_pending_memory_suggestions,
    approve_memory_suggestion,
    reject_memory_suggestion,
)

from chat_service import process_message, process_message_stream
from ai_router import AIProviderError, provider_status

from file_service import (
    initialize_file_storage,
    save_uploaded_files,
    list_stored_files,
    get_stored_file,
    delete_stored_file,
    claim_unowned_files,
    delete_user_files,
)

from image_generator import (
    ImageGenerationError,
    check_image_quota,
    generate_image,
    image_status,
    record_image_use,
)
from search_service import search_status


# --------------------------------------------------
# APP CONFIGURATION
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)

app = Flask(__name__)

app.secret_key = SECRET_KEY

app.config.update(
    # A unique cookie name. Browsers share cookies between ALL apps on
    # 127.0.0.1 / localhost (the port is ignored), so another Flask project
    # using the default name "session" would overwrite this login cookie
    # and log you out on every visit.
    SESSION_COOKIE_NAME="aethery_session",
    SESSION_COOKIE_PATH="/",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=COOKIE_SECURE,
    PERMANENT_SESSION_LIFETIME=timedelta(days=SESSION_DAYS),
    # Every request pushes the expiry forward, so active users stay
    # logged in for another SESSION_DAYS days.
    SESSION_REFRESH_EACH_REQUEST=True,
    MAX_CONTENT_LENGTH=100 * 1024 * 1024,
)

if COOKIE_SECURE:
    logging.getLogger(__name__).warning(
        "AETHERY_HTTPS=1 is set, so the login cookie is only sent over "
        "HTTPS. On plain http://127.0.0.1 you will be logged out on every "
        "visit. Remove AETHERY_HTTPS from .env for local use."
    )

CORS(
    app,
    supports_credentials=True,
    origins=ALLOWED_ORIGIN_PATTERNS
)


# --------------------------------------------------
# INITIALIZE STORAGE
# --------------------------------------------------

initialize_database()
initialize_file_storage()


# --------------------------------------------------
# SECURITY HELPERS
# --------------------------------------------------

def origin_is_allowed(origin):

    if origin == request.host_url.rstrip("/"):
        return True

    return any(
        re.fullmatch(pattern, origin, re.IGNORECASE)
        for pattern in ALLOWED_ORIGIN_PATTERNS
    )


@app.before_request
def block_foreign_origins():

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):

        origin = request.headers.get("Origin")

        if origin and not origin_is_allowed(origin):

            return jsonify({
                "success": False,
                "error": "This request came from an unknown website."
            }), 403


@app.after_request
def add_security_headers(response):

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")

    if response.mimetype in ("application/json", "text/event-stream"):
        response.headers["Cache-Control"] = "no-store"

    return response


# --------------------------------------------------
# LOGIN RATE LIMITING
# --------------------------------------------------

_attempts = defaultdict(deque)
_attempts_lock = threading.Lock()

LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 10 * 60
SIGNUP_MAX_PER_HOUR = 10


def _recent(key, window):

    now = time.time()
    attempts = _attempts[key]

    while attempts and now - attempts[0] > window:
        attempts.popleft()

    return attempts


def is_locked_out(key, limit, window):

    with _attempts_lock:
        return len(_recent(key, window)) >= limit


def record_attempt(key, window):

    with _attempts_lock:
        _recent(key, window).append(time.time())


def clear_attempts(key):

    with _attempts_lock:
        _attempts.pop(key, None)


DUMMY_PASSWORD_HASH = generate_password_hash("not-a-real-password")


# --------------------------------------------------
# VALIDATION
# --------------------------------------------------

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def clean_email(value):

    if not isinstance(value, str):
        raise ValueError("Please enter your email address.")

    email = value.strip().lower()

    if len(email) > 254 or not EMAIL_PATTERN.match(email):
        raise ValueError("Please enter a valid email address.")

    return email


def clean_display_name(value):

    if not isinstance(value, str):
        raise ValueError("Please enter your name.")

    name = " ".join(value.split())

    if not name:
        raise ValueError("Please enter your name.")

    if len(name) > 40:
        raise ValueError("Your name can have at most 40 characters.")

    return name


def check_new_password(value):

    if not isinstance(value, str):
        raise ValueError("Please enter a password.")

    if len(value) < 8:
        raise ValueError("Your password must have at least 8 characters.")

    if len(value) > 128:
        raise ValueError("Your password is too long (128 characters max).")

    if not value.strip():
        raise ValueError("Your password cannot be only spaces.")

    return value


def read_json_body():

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        raise ValueError("Invalid JSON data.")

    return data


# --------------------------------------------------
# LOGIN HELPERS
# --------------------------------------------------

def current_user():

    user_id = session.get("user_id")

    if not isinstance(user_id, int):
        return None

    return get_user(user_id)


def login_required(view):

    @wraps(view)
    def wrapper(*args, **kwargs):

        user = current_user()

        if not user:

            session.pop("user_id", None)

            return jsonify({
                "success": False,
                "error": "Please log in to continue.",
                "auth_required": True
            }), 401

        g.user = user

        return view(*args, **kwargs)

    return wrapper


def start_session(user_id):

    session.clear()
    session["user_id"] = user_id
    session.permanent = True


def scoped_conversation_id(user_id, client_id):

    client_id = str(client_id)

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client_id):
        raise ValueError("Invalid conversation ID.")

    return conversation_prefix(user_id) + client_id


# --------------------------------------------------
# WEBSITE FILES
# --------------------------------------------------

FRONTEND_DIR = Path(__file__).resolve().parent

PUBLIC_EXTENSIONS = {
    ".html", ".css", ".js",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
}


@app.route("/")
def home():

    if (FRONTEND_DIR / "index.html").is_file():
        return send_from_directory(FRONTEND_DIR, "index.html", max_age=0)

    return "Welcome to Aethery AI Backend!"


@app.route("/about")
def about():

    return "Aethery AI - Your Personal AI Assistant"


@app.route("/<path:filename>")
def website_file(filename):

    if (
        "/" in filename
        or filename.startswith(".")
        or Path(filename).suffix.lower() not in PUBLIC_EXTENSIONS
    ):
        abort(404)

    return send_from_directory(FRONTEND_DIR, filename, max_age=0)


@app.route("/health")
def health():

    try:
        connection = get_connection()
        connection.execute("SELECT 1")
        connection.close()
        database_ok = True

    except Exception:
        database_ok = False

    providers = provider_status()

    ready = database_ok and any(
        item["configured"] for item in providers.values()
    )

    return jsonify({
        "status": "ok" if ready else "needs_attention",
        "database": database_ok,
        "providers": providers,
        "web_search": search_status(),
        "image_generation": image_status()
    })


# --------------------------------------------------
# ACCOUNT ROUTES
# --------------------------------------------------

@app.route("/auth/signup", methods=["POST"])
def signup():

    try:
        data = read_json_body()

        email = clean_email(data.get("email"))

        name = clean_display_name(
            data.get("display_name") or email.split("@")[0]
        )

        password = check_new_password(data.get("password"))

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400

    key = ("signup", request.remote_addr or "unknown")

    if is_locked_out(key, SIGNUP_MAX_PER_HOUR, 3600):
        return jsonify({
            "success": False,
            "error": "Too many accounts were created from this device. "
                     "Please try again later."
        }), 429

    try:
        user_id, is_first = create_user(
            email,
            name,
            generate_password_hash(password)
        )

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 409

    record_attempt(key, 3600)

    if is_first:
        claim_unowned_files(user_id)

    start_session(user_id)

    return jsonify({
        "success": True,
        "user": get_user(user_id),
        "claimed_legacy": is_first
    }), 201


@app.route("/auth/login", methods=["POST"])
def login():

    try:
        data = read_json_body()

        email = clean_email(data.get("email"))
        password = data.get("password")

        if not isinstance(password, str) or not password:
            raise ValueError("Please enter your password.")

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400

    key = ("login", request.remote_addr or "unknown", email)

    if is_locked_out(key, LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS):
        return jsonify({
            "success": False,
            "error": "Too many failed attempts. "
                     "Please wait 10 minutes and try again."
        }), 429

    user = get_user_by_email(email)

    stored_hash = user["password_hash"] if user else DUMMY_PASSWORD_HASH

    password_ok = check_password_hash(stored_hash, password)

    if not user or not password_ok:

        record_attempt(key, LOGIN_WINDOW_SECONDS)

        return jsonify({
            "success": False,
            "error": "Incorrect email or password."
        }), 401

    clear_attempts(key)

    start_session(user["id"])

    return jsonify({
        "success": True,
        "user": get_user(user["id"])
    })


@app.route("/auth/logout", methods=["POST"])
def logout():

    session.clear()

    return jsonify({"success": True})


@app.route("/auth/me", methods=["GET"])
def who_am_i():

    user = current_user()

    return jsonify({
        "authenticated": user is not None,
        "user": user
    })


@app.route("/account", methods=["PUT"])
@login_required
def edit_account():

    try:
        data = read_json_body()
        name = clean_display_name(data.get("display_name"))

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400

    update_display_name(g.user["id"], name)

    return jsonify({
        "success": True,
        "user": get_user(g.user["id"])
    })


@app.route("/account/password", methods=["POST"])
@login_required
def change_password():

    try:
        data = read_json_body()

        current = data.get("current_password")
        new_password = check_new_password(data.get("new_password"))

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400

    key = ("password", g.user["id"])

    if is_locked_out(key, LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS):
        return jsonify({
            "success": False,
            "error": "Too many failed attempts. Please wait 10 minutes."
        }), 429

    stored_hash = get_password_hash(g.user["id"])

    if (
        not isinstance(current, str)
        or not stored_hash
        or not check_password_hash(stored_hash, current)
    ):
        record_attempt(key, LOGIN_WINDOW_SECONDS)

        return jsonify({
            "success": False,
            "error": "Your current password is not correct."
        }), 400

    clear_attempts(key)

    update_password_hash(
        g.user["id"],
        generate_password_hash(new_password)
    )

    return jsonify({
        "success": True,
        "message": "Password changed."
    })


@app.route("/account", methods=["DELETE"])
@login_required
def delete_account():

    try:
        data = read_json_body()
        password = data.get("password")

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400

    key = ("password", g.user["id"])

    if is_locked_out(key, LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS):
        return jsonify({
            "success": False,
            "error": "Too many failed attempts. Please wait 10 minutes."
        }), 429

    stored_hash = get_password_hash(g.user["id"])

    if (
        not isinstance(password, str)
        or not stored_hash
        or not check_password_hash(stored_hash, password)
    ):
        record_attempt(key, LOGIN_WINDOW_SECONDS)

        return jsonify({
            "success": False,
            "error": "Your password is not correct."
        }), 400

    user_id = g.user["id"]

    delete_user_files(user_id)
    delete_user_account(user_id)

    session.clear()

    return jsonify({
        "success": True,
        "message": "Account deleted."
    })


@app.route("/account/export", methods=["GET"])
@login_required
def export_account():

    return jsonify({
        "success": True,
        "data": export_user_data(g.user["id"])
    })


@app.route("/settings", methods=["GET"])
@login_required
def get_settings():

    return jsonify({
        "success": True,
        "settings": g.user["settings"]
    })


@app.route("/settings", methods=["PUT"])
@login_required
def save_settings():

    try:
        settings = update_user_settings(
            g.user["id"],
            read_json_body()
        )

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400

    return jsonify({
        "success": True,
        "settings": settings
    })


# --------------------------------------------------
# CHAT ROUTES
# --------------------------------------------------

def read_chat_request():
    """
    Validate the JSON sent to /chat and /chat/stream.
    Returns (payload, None) or (None, error_response).
    """

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return None, (jsonify({"error": "Invalid request"}), 400)

    conversation_id = data.get("conversation_id")
    message = data.get("message", "")
    history = data.get("history", [])
    regenerate = data.get("regenerate", False)
    file_ids = data.get("file_ids", [])
    search_mode = data.get("search_mode", "balanced")

    # "auto" lets Aethery decide. "search" or "image" force that tool
    # (for example when the page has a "Create image" button).
    tool = data.get("tool", "auto")

    if not isinstance(message, str):
        return None, (jsonify({"error": "Invalid message"}), 400)

    if not isinstance(file_ids, list):
        return None, (jsonify({"error": "Invalid attachment list"}), 400)

    if len(file_ids) > 10:
        return None, (jsonify({
            "error": "You can attach a maximum of 10 files per message."
        }), 400)

    if not all(isinstance(file_id, str) for file_id in file_ids):
        return None, (jsonify({"error": "Invalid attachment ID"}), 400)

    if not message.strip() and not file_ids:
        return None, (jsonify({
            "error": "Please enter a message or attach a file."
        }), 400)

    if not isinstance(conversation_id, (str, int)):
        return None, (jsonify({"error": "Invalid conversation ID"}), 400)

    if not isinstance(history, list):
        return None, (jsonify({"error": "Invalid conversation history"}), 400)

    if not isinstance(regenerate, bool):
        return None, (jsonify({"error": "Invalid regenerate flag"}), 400)

    if (
        not isinstance(search_mode, str)
        or search_mode not in ("quick", "balanced", "research")
    ):
        return None, (jsonify({
            "error": "Invalid search mode. Choose quick, balanced, or research."
        }), 400)

    if not isinstance(tool, str) or tool not in ("auto", "search", "image"):
        return None, (jsonify({
            "error": "Invalid tool. Choose auto, search, or image."
        }), 400)

    try:
        scoped_id = scoped_conversation_id(
            g.user["id"],
            conversation_id
        )

    except ValueError as error:
        return None, (jsonify({"error": str(error)}), 400)

    return {
        "user_id": g.user["id"],
        "conversation_id": scoped_id,
        "message": message,
        "history": history,
        "regenerate": regenerate,
        "file_ids": file_ids,
        "search_mode": search_mode,
        "tool": tool,
    }, None


@app.route("/chat", methods=["POST"])
@login_required
def chat():
    """Normal reply, returned all at once (used by Regenerate)."""

    payload, error = read_chat_request()

    if error:
        return error

    try:
        result = process_message(
            payload["user_id"],
            payload["conversation_id"],
            payload["message"],
            payload["history"],
            regenerate=payload["regenerate"],
            file_ids=payload["file_ids"],
            search_mode=payload["search_mode"],
            tool=payload["tool"]
        )

        return jsonify({"success": True, **result})

    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    except AIProviderError as error:
        return jsonify({"error": str(error)}), 503

    except Exception:
        app.logger.exception("Aethery chat error")

        return jsonify({
            "error": "An unexpected backend error occurred."
        }), 500


def sse(event):
    """Format one Server-Sent Event."""

    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


@app.route("/chat/stream", methods=["POST"])
@login_required
def chat_stream():
    """Streaming reply: the answer appears word by word."""

    payload, error = read_chat_request()

    if error:
        return error

    def generate():

        try:
            for event in process_message_stream(
                payload["user_id"],
                payload["conversation_id"],
                payload["message"],
                payload["history"],
                regenerate=payload["regenerate"],
                file_ids=payload["file_ids"],
                search_mode=payload["search_mode"],
                tool=payload["tool"]
            ):
                yield sse(event)

        except ValueError as error:
            yield sse({"type": "error", "error": str(error)})

        except AIProviderError as error:
            yield sse({"type": "error", "error": str(error)})

        except Exception:
            app.logger.exception("Aethery streaming chat error")

            yield sse({
                "type": "error",
                "error": "An unexpected backend error occurred."
            })

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        }
    )


# --------------------------------------------------
# IMAGE GENERATION
# --------------------------------------------------

@app.route("/generate-image", methods=["POST"])
@login_required
def generate_image_route():
    """
    Create one image from a prompt (for an explicit "Create image" button).
    In normal chat, Aethery makes images by itself when you ask for one.
    """

    try:
        data = read_json_body()

        prompt = data.get("prompt")

        if not isinstance(prompt, str) or not prompt.strip():
            return jsonify({
                "success": False,
                "error": "Please provide an image prompt."
            }), 400

        prompt = prompt.strip()

        if len(prompt) > 5000:
            return jsonify({
                "success": False,
                "error": "Image prompt is too long. Maximum 5000 characters."
            }), 400

        check_image_quota(g.user["id"])

        result = generate_image(prompt)

        record_image_use(g.user["id"])

        return jsonify({
            "success": True,
            "image": (
                "data:"
                + result["mime_type"]
                + ";base64,"
                + result["image"]
            ),
            "message": "Image generated successfully."
        })

    except ValueError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 400

    except ImageGenerationError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 503

    except Exception:
        app.logger.exception("Aethery image generation error")

        return jsonify({
            "success": False,
            "error": "Unable to generate the image. Please try again."
        }), 500


# --------------------------------------------------
# MEMORY ROUTES
# --------------------------------------------------

def read_memory_body():

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        raise ValueError("Invalid JSON data.")

    return data.get("content"), data.get("category", "general")


@app.route("/memories", methods=["GET"])
@login_required
def list_memories():

    return jsonify({
        "success": True,
        "memories": get_memories(g.user["id"])
    })


@app.route("/memories", methods=["POST"])
@login_required
def add_memory():

    try:
        content, category = read_memory_body()

        memory_id = save_memory(
            g.user["id"],
            content,
            category
        )

        return jsonify({
            "success": True,
            "id": memory_id
        }), 201

    except ValueError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 400


@app.route("/memories", methods=["DELETE"])
@login_required
def clear_memories():

    delete_all_memories(g.user["id"])

    return jsonify({"success": True})


@app.route("/memories/<int:memory_id>", methods=["PUT"])
@login_required
def edit_memory(memory_id):

    try:
        content, category = read_memory_body()

        if not update_memory(
            g.user["id"],
            memory_id,
            content,
            category
        ):
            return jsonify({
                "success": False,
                "error": "Memory not found."
            }), 404

        return jsonify({"success": True})

    except ValueError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 400


@app.route("/memories/<int:memory_id>", methods=["DELETE"])
@login_required
def remove_memory(memory_id):

    if not delete_memory(g.user["id"], memory_id):
        return jsonify({
            "success": False,
            "error": "Memory not found."
        }), 404

    return jsonify({"success": True})


@app.route("/memory/suggestions", methods=["GET"])
@login_required
def list_memory_suggestions():

    return jsonify({
        "success": True,
        "suggestions": get_pending_memory_suggestions(g.user["id"])
    })


@app.route("/memory/suggestions/<int:suggestion_id>/approve", methods=["POST"])
@login_required
def approve_suggestion(suggestion_id):

    result = approve_memory_suggestion(
        g.user["id"],
        suggestion_id
    )

    if not result:
        return jsonify({
            "success": False,
            "error": "Suggestion not found."
        }), 404

    return jsonify({
        "success": True,
        **result
    })


@app.route("/memory/suggestions/<int:suggestion_id>/reject", methods=["POST"])
@login_required
def reject_suggestion(suggestion_id):

    if not reject_memory_suggestion(g.user["id"], suggestion_id):
        return jsonify({
            "success": False,
            "error": "Suggestion not found."
        }), 404

    return jsonify({"success": True})


# --------------------------------------------------
# CONVERSATION DELETE
# --------------------------------------------------

@app.route("/conversations/<conversation_id>", methods=["DELETE"])
@login_required
def remove_conversation(conversation_id):

    try:
        scoped_id = scoped_conversation_id(
            g.user["id"],
            conversation_id
        )

    except ValueError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 400

    delete_conversation(scoped_id)

    return jsonify({
        "success": True,
        "message": "Conversation deleted."
    })


@app.route("/conversations", methods=["DELETE"])
@login_required
def remove_all_conversations():

    delete_user_conversations(g.user["id"])

    return jsonify({
        "success": True,
        "message": "All conversations deleted."
    })


# --------------------------------------------------
# FILE UPLOAD
# --------------------------------------------------

@app.route("/files/upload", methods=["POST"])
@login_required
def upload_files():

    uploaded_files = request.files.getlist("files")
    relative_paths = request.form.getlist("relative_paths")

    try:
        saved_files = save_uploaded_files(
            uploaded_files,
            relative_paths,
            owner_id=g.user["id"]
        )

        return jsonify({
            "success": True,
            "message": f"{len(saved_files)} file(s) uploaded successfully.",
            "files": saved_files
        }), 201

    except ValueError as error:
        return jsonify({
            "success": False,
            "error": str(error)
        }), 400

    except Exception:
        app.logger.exception("Aethery file upload error")

        return jsonify({
            "success": False,
            "error": "Unable to upload the selected files."
        }), 500


# --------------------------------------------------
# LIST LIBRARY FILES
# --------------------------------------------------

@app.route("/files", methods=["GET"])
@login_required
def get_library_files():

    try:
        files = list_stored_files(g.user["id"])

        return jsonify({
            "success": True,
            "files": files
        })

    except Exception:
        app.logger.exception("Aethery Library loading error")

        return jsonify({
            "success": False,
            "error": "Unable to load Library files."
        }), 500


# --------------------------------------------------
# DOWNLOAD LIBRARY FILE
# --------------------------------------------------

@app.route("/files/<file_id>/download", methods=["GET"])
@login_required
def download_library_file(file_id):

    result = get_stored_file(file_id, g.user["id"])

    if not result:
        return jsonify({
            "success": False,
            "error": "File not found."
        }), 404

    file_path, metadata = result

    response = send_file(
        file_path,
        as_attachment=True,
        download_name=metadata["name"]
    )

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, no-store"

    return response


# --------------------------------------------------
# VIEW A LIBRARY IMAGE (used by generated images in the chat)
# --------------------------------------------------

IMAGE_VIEW_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


@app.route("/files/<file_id>/view", methods=["GET"])
@login_required
def view_library_image(file_id):

    result = get_stored_file(file_id, g.user["id"])

    if not result:
        return jsonify({
            "success": False,
            "error": "File not found."
        }), 404

    file_path, metadata = result

    mimetype = IMAGE_VIEW_TYPES.get(file_path.suffix.lower())

    # Only real images are shown inline. Everything else must be downloaded.
    if not mimetype:
        return jsonify({
            "success": False,
            "error": "This file is not an image."
        }), 404

    response = send_file(
        file_path,
        mimetype=mimetype,
        as_attachment=False,
        download_name=metadata["name"]
    )

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, max-age=3600"

    return response


# --------------------------------------------------
# DELETE LIBRARY FILE
# --------------------------------------------------

@app.route("/files/<file_id>", methods=["DELETE"])
@login_required
def remove_library_file(file_id):

    deleted = delete_stored_file(file_id, g.user["id"])

    if not deleted:
        return jsonify({
            "success": False,
            "error": "File not found."
        }), 404

    return jsonify({
        "success": True,
        "message": "File deleted successfully."
    })


# --------------------------------------------------
# DATA VISUALIZATION (PLOTLY / BOKEH / MATPLOTLIB)
# --------------------------------------------------

CHART_PALETTES: dict[str, list[str]] = {
    "vivid": ["#2563EB", "#10B981", "#F59E0B", "#EC4899", "#8B5CF6", "#06B6D4"],
    "colorblind": ["#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9", "#D55E00"],
    "dark": ["#38BDF8", "#34D399", "#FBBF24", "#F472B6", "#A78BFA", "#22D3EE"],
}


def _chart_colors(palette: str) -> list[str]:
    return CHART_PALETTES.get(palette, CHART_PALETTES["vivid"])


def make_chart_png(
    labels: list[str] | None = None,
    values: list[float] | None = None,
    title: str = "Objective Chart",
    chart_type: str = "bar",
    x_label: str = "",
    y_label: str = "",
    data: dict[str, Any] | None = None,
    palette: str = "vivid",
    dark_mode: bool = False,
) -> bytes:
    """Create a static chart and return raw PNG bytes."""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    import numpy as np

    ctype = (chart_type or "bar").lower().strip()
    payload = data if isinstance(data, dict) else {}
    colors = _chart_colors(palette)
    bg = "#0F172A" if dark_mode else "#FFFFFF"
    fg = "#F8FAFC" if dark_mode else "#0F172A"
    grid = "#1E293B" if dark_mode else "#E2E8F0"

    fig, ax = plt.subplots(figsize=(7.5, 4.5), dpi=150)
    fig.patch.set_facecolor(bg)
    ax.set_facecolor(bg)
    ax.tick_params(colors=fg)
    ax.xaxis.label.set_color(fg)
    ax.yaxis.label.set_color(fg)
    ax.title.set_color(fg)

    if ctype == "histogram":
        hist_vals = payload.get("values") if payload.get("values") is not None else values
        if not hist_vals:
            raise ValueError("values must be non-empty for a histogram.")
        bins = payload.get("bins", 15)
        ax.grid(True, color=grid, linestyle="--", linewidth=0.6, alpha=0.8)
        ax.hist(hist_vals, bins=bins, color=colors[0], edgecolor=bg, alpha=0.9)

    elif ctype == "scatter":
        ax.grid(True, color=grid, linestyle="--", linewidth=0.6, alpha=0.8)
        if "x" in payload and "y" in payload:
            groups = {y_label or "Series": {"x": payload["x"], "y": payload["y"]}}
        elif isinstance(payload.get("points"), dict):
            groups = payload["points"]
        else:
            if not labels or not values or len(labels) != len(values):
                raise ValueError("Provide x and y points, or matching labels and values.")
            groups = {y_label or "Series": {"x": list(range(len(values))), "y": values}}
        for idx, (name, grp) in enumerate(groups.items()):
            ax.scatter(
                grp.get("x", []),
                grp.get("y", []),
                color=colors[idx % len(colors)],
                edgecolors=fg,
                linewidths=0.6,
                alpha=0.85,
                label=name,
            )
        if len(groups) > 1:
            ax.legend()

    elif ctype == "heatmap":
        matrix = np.asarray(payload.get("z", [[]]), dtype=float)
        if matrix.size == 0:
            raise ValueError("z matrix must be non-empty for a heatmap.")
        im = ax.imshow(matrix, cmap="viridis", aspect="auto")
        cbar = fig.colorbar(im, ax=ax)
        cbar.ax.yaxis.set_tick_params(color=fg)
        if payload.get("x_labels"):
            ax.set_xticks(np.arange(len(payload["x_labels"])))
            ax.set_xticklabels([str(v) for v in payload["x_labels"]])
        if payload.get("y_labels"):
            ax.set_yticks(np.arange(len(payload["y_labels"])))
            ax.set_yticklabels([str(v) for v in payload["y_labels"]])

    elif ctype == "pie":
        if not labels or not values or len(labels) != len(values):
            raise ValueError("labels and values must be non-empty and the same length.")
        ax.pie(
            values,
            labels=labels,
            colors=[colors[i % len(colors)] for i in range(len(values))],
            autopct="%1.1f%%",
            startangle=140,
            textprops={"color": fg},
        )
        ax.axis("equal")

    else:
        series_map: dict[str, Sequence[float]] | None = (
            payload.get("series") if isinstance(payload.get("series"), dict) else None
        )
        x_labels = list(payload.get("labels") or labels or [])
        ax.grid(True, color=grid, linestyle="--", linewidth=0.6, alpha=0.8)

        if series_map:
            if not x_labels:
                raise ValueError("labels must be non-empty when using series.")
            if ctype == "line":
                for idx, (name, vals) in enumerate(series_map.items()):
                    ax.plot(
                        x_labels,
                        list(vals),
                        marker="o",
                        linewidth=2.2,
                        color=colors[idx % len(colors)],
                        label=name,
                    )
            else:
                names = list(series_map.keys())
                x_idx = np.arange(len(x_labels))
                width = 0.8 / max(len(names), 1)
                for idx, name in enumerate(names):
                    offset = (idx - (len(names) - 1) / 2) * width
                    ax.bar(
                        x_idx + offset,
                        list(series_map[name]),
                        width=width,
                        color=colors[idx % len(colors)],
                        label=name,
                    )
                ax.set_xticks(x_idx)
                ax.set_xticklabels([str(x) for x in x_labels])
            ax.legend()
        else:
            if not x_labels or values is None or len(x_labels) != len(values):
                raise ValueError("labels and values must be non-empty and the same length.")
            if ctype == "line":
                ax.plot(x_labels, values, marker="o", linewidth=2.2, color=colors[0])
            else:
                ax.bar(x_labels, values, color=colors[0])

    if ctype not in ("pie", "heatmap"):
        if x_label:
            ax.set_xlabel(x_label)
        if y_label:
            ax.set_ylabel(y_label)

    ax.set_title(title)
    fig.tight_layout()

    buf = BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()


def make_chart_plotly_html(
    labels: list[str] | None = None,
    values: list[float] | None = None,
    title: str = "Interactive Chart",
    chart_type: str = "line",
    x_label: str = "X",
    y_label: str = "Y",
    data: dict[str, Any] | None = None,
    palette: str = "vivid",
    dark_mode: bool = False,
) -> str:
    """Create an interactive Plotly chart HTML snippet with zoom, pan, and exact hover."""
    import plotly.graph_objects as go

    ctype = (chart_type or "line").lower().strip()
    payload = data if isinstance(data, dict) else {}
    colors = _chart_colors(palette)
    fig = go.Figure()

    if ctype == "histogram":
        hist_vals = payload.get("values") if payload.get("values") is not None else values
        if not hist_vals:
            raise ValueError("values must be non-empty for a histogram.")
        nbins = payload.get("bins", 15)
        fig.add_trace(
            go.Histogram(
                x=list(hist_vals),
                nbinsx=nbins if isinstance(nbins, int) else None,
                name=y_label or "Count",
                marker=dict(color=colors[0], line=dict(width=1, color="#FFFFFF")),
                hovertemplate=f"{x_label}: %{{x}}<br>Count: %{{y}}<extra></extra>",
            )
        )

    elif ctype == "scatter":
        if "x" in payload and "y" in payload:
            groups = {y_label or "Series": {"x": payload["x"], "y": payload["y"]}}
        elif isinstance(payload.get("points"), dict):
            groups = payload["points"]
        else:
            if not labels or not values or len(labels) != len(values):
                raise ValueError("Provide x and y points, or matching labels and values.")
            groups = {y_label or "Series": {"x": list(range(len(values))), "y": values}}
        for idx, (name, grp) in enumerate(groups.items()):
            c = colors[idx % len(colors)]
            fig.add_trace(
                go.Scatter(
                    x=grp.get("x", []),
                    y=grp.get("y", []),
                    name=name,
                    mode="markers",
                    marker=dict(size=9, color=c, line=dict(width=1.2, color="#FFFFFF")),
                    hovertemplate=(
                        f"<b>{name}</b><br>"
                        f"{x_label}: %{{x:,.4f}}<br>"
                        f"{y_label}: %{{y:,.4f}}<extra></extra>"
                    ),
                )
            )

    elif ctype == "heatmap":
        z = payload.get("z")
        if not z:
            raise ValueError("z matrix must be non-empty for a heatmap.")
        fig.add_trace(
            go.Heatmap(
                z=z,
                x=payload.get("x_labels"),
                y=payload.get("y_labels"),
                colorscale="Viridis",
                hovertemplate=(
                    f"{x_label}: %{{x}}<br>"
                    f"{y_label}: %{{y}}<br>"
                    f"Value: %{{z:,.4f}}<extra></extra>"
                ),
            )
        )

    elif ctype == "pie":
        if not labels or not values or len(labels) != len(values):
            raise ValueError("labels and values must be non-empty and the same length.")
        fig.add_trace(
            go.Pie(
                labels=labels,
                values=values,
                marker=dict(colors=[colors[i % len(colors)] for i in range(len(values))]),
                hovertemplate="%{label}<br>Value: %{value:,.4f} (%{percent})<extra></extra>",
            )
        )

    else:
        series_map: dict[str, Sequence[float]] | None = (
            payload.get("series") if isinstance(payload.get("series"), dict) else None
        )
        x_labels = list(payload.get("labels") or labels or [])
        trace_cls = go.Bar if ctype == "bar" else go.Scatter

        if series_map:
            if not x_labels:
                raise ValueError("labels must be non-empty when using series.")
            for idx, (name, vals) in enumerate(series_map.items()):
                c = colors[idx % len(colors)]
                if trace_cls is go.Bar:
                    fig.add_trace(
                        go.Bar(
                            x=x_labels,
                            y=list(vals),
                            name=name,
                            marker_color=c,
                            hovertemplate=(
                                f"<b>{name}</b><br>"
                                f"{x_label}: %{{x}}<br>"
                                f"{y_label}: %{{y:,.4f}}<extra></extra>"
                            ),
                        )
                    )
                else:
                    fig.add_trace(
                        go.Scatter(
                            x=x_labels,
                            y=list(vals),
                            name=name,
                            mode="lines+markers",
                            line=dict(color=c, width=3),
                            marker=dict(size=8, color=c, line=dict(width=1.5, color="#FFFFFF")),
                            hovertemplate=(
                                f"<b>{name}</b><br>"
                                f"{x_label}: %{{x}}<br>"
                                f"{y_label}: %{{y:,.4f}}<extra></extra>"
                            ),
                        )
                    )
            if trace_cls is go.Bar:
                fig.update_layout(barmode="group")
            else:
                fig.update_layout(hovermode="x unified")
        else:
            if not x_labels or values is None or len(x_labels) != len(values):
                raise ValueError("labels and values must be non-empty and the same length.")
            if trace_cls is go.Bar:
                fig.add_trace(
                    go.Bar(
                        x=x_labels,
                        y=values,
                        name=y_label or "Value",
                        marker_color=colors[0],
                        hovertemplate=(
                            f"{x_label}: %{{x}}<br>"
                            f"{y_label}: %{{y:,.4f}}<extra></extra>"
                        ),
                    )
                )
            else:
                fig.add_trace(
                    go.Scatter(
                        x=x_labels,
                        y=values,
                        name=y_label or "Value",
                        mode="lines+markers",
                        line=dict(color=colors[0], width=3),
                        marker=dict(size=8, color=colors[0], line=dict(width=1.5, color="#FFFFFF")),
                        hovertemplate=(
                            f"{x_label}: %{{x}}<br>"
                            f"{y_label}: %{{y:,.4f}}<extra></extra>"
                        ),
                    )
                )
                fig.update_layout(hovermode="x unified")

    bg = "#0F172A" if dark_mode else "#FFFFFF"
    grid = "#1E293B" if dark_mode else "#E2E8F0"
    fg = "#F8FAFC" if dark_mode else "#0F172A"

    fig.update_layout(
        title=dict(text=title, font=dict(size=18, color=fg)),
        xaxis=dict(title=x_label, gridcolor=grid, showspikes=True, spikemode="across"),
        yaxis=dict(title=y_label, gridcolor=grid, showspikes=True, spikemode="across"),
        paper_bgcolor=bg,
        plot_bgcolor=bg,
        font=dict(color=fg),
        dragmode="zoom",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(l=50, r=30, t=70, b=50),
    )

    return fig.to_html(
        full_html=False,
        include_plotlyjs="cdn",
        config={
            "displayModeBar": True,
            "scrollZoom": True,
            "displaylogo": False,
            "modeBarButtonsToAdd": ["toggleSpikelines"],
        },
    )


def make_chart_bokeh_components(
    labels: list[str] | None = None,
    values: list[float] | None = None,
    title: str = "Interactive Chart",
    chart_type: str = "line",
    x_label: str = "X",
    y_label: str = "Y",
    data: dict[str, Any] | None = None,
    palette: str = "vivid",
) -> dict[str, str]:
    """Create an interactive Bokeh chart {'script': ..., 'div': ...} with hover & zoom."""
    from bokeh.embed import components
    from bokeh.models import ColumnDataSource, HoverTool, LinearColorMapper, WheelZoomTool
    from bokeh.palettes import Viridis256
    from bokeh.plotting import figure
    from bokeh.transform import dodge
    import numpy as np

    ctype = (chart_type or "line").lower().strip()
    payload = data if isinstance(data, dict) else {}
    colors = _chart_colors(palette)
    hover_renderers = []

    if ctype == "histogram":
        hist_vals = payload.get("values") if payload.get("values") is not None else values
        if not hist_vals:
            raise ValueError("values must be non-empty for a histogram.")
        arr = np.asarray(hist_vals, dtype=float)
        bins = payload.get("bins", 15)
        counts, edges = np.histogram(arr, bins=bins)
        src = ColumnDataSource(data={"left": edges[:-1], "right": edges[1:], "top": counts})
        p = figure(
            title=title,
            x_axis_label=x_label,
            y_axis_label=y_label,
            height=420,
            sizing_mode="stretch_width",
            tools="pan,box_zoom,reset,save",
        )
        qd = p.quad(
            top="top",
            bottom=0,
            left="left",
            right="right",
            source=src,
            fill_color=colors[0],
            line_color="#FFFFFF",
        )
        p.add_tools(
            HoverTool(
                renderers=[qd],
                tooltips=[
                    ("Bin Range", "@left{0,0.00} to @right{0,0.00}"),
                    ("Count", "@top{0,0}"),
                ],
            )
        )

    elif ctype == "scatter":
        if "x" in payload and "y" in payload:
            groups = {y_label or "Series": {"x": payload["x"], "y": payload["y"]}}
        elif isinstance(payload.get("points"), dict):
            groups = payload["points"]
        else:
            if not labels or not values or len(labels) != len(values):
                raise ValueError("Provide x and y points, or matching labels and values.")
            groups = {y_label or "Series": {"x": list(range(len(values))), "y": values}}
        p = figure(
            title=title,
            x_axis_label=x_label,
            y_axis_label=y_label,
            height=420,
            sizing_mode="stretch_width",
            tools="pan,box_zoom,reset,save",
        )
        for idx, (name, grp) in enumerate(groups.items()):
            c = colors[idx % len(colors)]
            xs = list(grp.get("x", []))
            ys = list(grp.get("y", []))
            src = ColumnDataSource(data={"x": xs, "y": ys, "group": [name] * len(xs)})
            sc = p.scatter(
                "x", "y", source=src, size=9, color=c,
                line_color="#FFFFFF", legend_label=name,
            )
            hover_renderers.append(sc)
        p.add_tools(
            HoverTool(
                renderers=hover_renderers,
                tooltips=[
                    ("Group", "@group"),
                    (x_label, "@x{0,0.0000}"),
                    (y_label, "@y{0,0.0000}"),
                ],
            )
        )
        if len(groups) > 1:
            p.legend.click_policy = "hide"

    elif ctype == "heatmap":
        matrix = np.asarray(payload.get("z", [[]]), dtype=float)
        if matrix.size == 0:
            raise ValueError("z matrix must be non-empty for a heatmap.")
        rows, cols = matrix.shape
        x_labels = [str(v) for v in (payload.get("x_labels") or range(cols))]
        y_labels = [str(v) for v in (payload.get("y_labels") or range(rows))]
        xs, ys, zs = [], [], []
        for r_idx, y_val in enumerate(y_labels):
            for c_idx, x_val in enumerate(x_labels):
                xs.append(x_val)
                ys.append(y_val)
                zs.append(float(matrix[r_idx, c_idx]))
        mapper = LinearColorMapper(
            palette=Viridis256,
            low=min(zs) if zs else 0.0,
            high=max(zs) if zs else 1.0,
        )
        src = ColumnDataSource(data={"x": xs, "y": ys, "z": zs})
        p = figure(
            title=title,
            x_range=x_labels,
            y_range=y_labels,
            x_axis_label=x_label,
            y_axis_label=y_label,
            height=420,
            sizing_mode="stretch_width",
            tools="pan,box_zoom,reset,save",
        )
        rt = p.rect(
            x="x", y="y", width=1, height=1, source=src,
            fill_color={"field": "z", "transform": mapper},
            line_color=None,
        )
        p.add_tools(
            HoverTool(
                renderers=[rt],
                tooltips=[
                    (x_label, "@x"),
                    (y_label, "@y"),
                    ("Value", "@z{0,0.0000}"),
                ],
            )
        )

    else:
        series_map: dict[str, Sequence[float]] | None = (
            payload.get("series") if isinstance(payload.get("series"), dict) else None
        )
        x_labels = [str(x) for x in (payload.get("labels") or labels or [])]
        if not x_labels:
            raise ValueError("labels must be non-empty.")

        if series_map:
            groups = {k: list(v) for k, v in series_map.items()}
        else:
            if values is None or len(x_labels) != len(values):
                raise ValueError("labels and values must be non-empty and the same length.")
            groups = {y_label or "Value": list(values)}

        p = figure(
            title=title,
            x_range=x_labels,
            x_axis_label=x_label,
            y_axis_label=y_label,
            height=420,
            sizing_mode="stretch_width",
            tools="pan,box_zoom,reset,save",
        )
        names = list(groups.keys())
        n_series = max(len(names), 1)
        for idx, name in enumerate(names):
            c = colors[idx % len(colors)]
            vals = groups[name]
            src = ColumnDataSource(
                data={"x": x_labels, "y": vals, "series_name": [name] * len(x_labels)}
            )
            if ctype == "bar":
                offset = (idx - (n_series - 1) / 2) * (0.75 / n_series)
                x_pos = dodge("x", offset, range=p.x_range) if n_series > 1 else "x"
                br = p.vbar(
                    x=x_pos,
                    top="y",
                    width=0.75 / n_series,
                    source=src,
                    color=c,
                    legend_label=name,
                )
                hover_renderers.append(br)
            else:
                p.line("x", "y", source=src, line_width=3, color=c, legend_label=name)
                sc = p.scatter(
                    "x", "y", source=src, size=8, color=c,
                    line_color="#FFFFFF", legend_label=name,
                )
                hover_renderers.append(sc)

        p.add_tools(
            HoverTool(
                renderers=hover_renderers,
                tooltips=[
                    ("Series", "@series_name"),
                    (x_label, "@x"),
                    (y_label, "@y{0,0.0000}"),
                ],
            )
        )
        p.legend.click_policy = "hide"

    wheel = WheelZoomTool(dimensions="both")
    p.add_tools(wheel)
    p.toolbar.active_scroll = wheel

    script, div = components(p)
    return {"script": script, "div": div}


@app.route("/charts/generate", methods=["POST"])
@login_required
def generate_chart_route():
    """
    Generate interactive (Plotly/Bokeh) or static (Matplotlib) charts
    without consuming the image generation quota.
    """
    try:
        payload = read_json_body()
        engine = str(payload.get("engine", "plotly")).lower().strip()
        chart_type = str(payload.get("chart_type", "line")).lower().strip()
        title = str(payload.get("title") or "Chart")
        x_label = str(payload.get("x_label") or "X")
        y_label = str(payload.get("y_label") or "Y")
        palette = str(payload.get("palette") or "vivid")
        dark_mode = bool(payload.get("dark_mode", False))

        labels = payload.get("labels")
        values = payload.get("values")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else None

        if engine == "plotly":
            html = make_chart_plotly_html(
                labels=labels,
                values=values,
                title=title,
                chart_type=chart_type,
                x_label=x_label,
                y_label=y_label,
                data=data,
                palette=palette,
                dark_mode=dark_mode,
            )
            return jsonify({"success": True, "engine": "plotly", "html": html})

        if engine == "bokeh":
            comps = make_chart_bokeh_components(
                labels=labels,
                values=values,
                title=title,
                chart_type=chart_type,
                x_label=x_label,
                y_label=y_label,
                data=data,
                palette=palette,
            )
            return jsonify({"success": True, "engine": "bokeh", **comps})

        if engine == "matplotlib":
            png_bytes = make_chart_png(
                labels=labels,
                values=values,
                title=title,
                chart_type=chart_type,
                x_label=x_label,
                y_label=y_label,
                data=data,
                palette=palette,
                dark_mode=dark_mode,
            )
            b64_png = base64.b64encode(png_bytes).decode("utf-8")
            return jsonify({
                "success": True,
                "engine": "matplotlib",
                "mime_type": "image/png",
                "image": f"data:image/png;base64,{b64_png}",
            })

        return jsonify({
            "success": False,
            "error": "Unsupported engine. Choose plotly, bokeh, or matplotlib."
        }), 400

    except ValueError as error:
        return jsonify({"success": False, "error": str(error)}), 400

    except ImportError as error:
        return jsonify({
            "success": False,
            "error": f"Missing charting library dependency: {error}"
        }), 500

    except Exception:
        app.logger.exception("Aethery chart generation error")
        return jsonify({
            "success": False,
            "error": "Unable to generate the chart."
        }), 500


# --------------------------------------------------
# UPLOAD SIZE ERROR
# --------------------------------------------------

@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(error):

    return jsonify({
        "success": False,
        "error": "The total upload size cannot exceed 100 MB."
    }), 413

if __name__ == "__main__":
    app.run(host="0.0.0.0", 
        port=5000)
