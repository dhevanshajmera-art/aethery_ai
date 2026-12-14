import json
import sqlite3
from contextlib import contextmanager
import os
import re
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

DATABASE_DIR = Path.home() / ".bilge_ai"
DATABASE_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_PATH = Path(
    os.getenv("AETHERY_DB_PATH") or (DATABASE_DIR / "bilge.db")
)
DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)


def get_connection():
    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def db():
    connection = get_connection()

    try:
        with connection:
            yield connection
    finally:
        connection.close()


# --------------------------------------------------
# VALIDATION AND NORMALIZATION
# --------------------------------------------------

def validate_memory(content, category="general"):

    if not isinstance(content, str):
        raise ValueError("Memory content must be text.")

    if not isinstance(category, str):
        raise ValueError("Memory category must be text.")

    content = content.strip()
    category = category.strip() or "general"

    if not content:
        raise ValueError("Memory content cannot be empty.")

    if len(content) > 2000:
        raise ValueError("Memory cannot exceed 2000 characters.")

    if len(category) > 40:
        raise ValueError("Memory category cannot exceed 40 characters.")

    return content, category


def normalize_memory(content):
    """Normalize text for case- and punctuation-insensitive comparison."""

    return " ".join(
        re.findall(r"[a-zA-Z0-9]+", content.lower())
    )


def _ensure_column(connection, table, column, definition):

    columns = [
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table})")
    ]

    if column not in columns:
        connection.execute(
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
        )


# --------------------------------------------------
# DATABASE INITIALIZATION
# --------------------------------------------------

def initialize_database():

    with db() as connection:

        connection.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT 'New Chat',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (conversation_id)
                    REFERENCES conversations(id)
                    ON DELETE CASCADE
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_messages_conversation
            ON messages(conversation_id, id)
        """)

        connection.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_memories_category
            ON memories(category)
        """)

        # New table for memory suggestions awaiting user approval.
        connection.execute("""
            CREATE TABLE IF NOT EXISTS memory_suggestions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'approved', 'rejected')),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                reviewed_at TIMESTAMP
            )
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_memory_suggestions_status
            ON memory_suggestions(status)
        """)

        # Files attached to a conversation, so follow-up questions about a
        # document still work in later messages.
        connection.execute("""
            CREATE TABLE IF NOT EXISTS conversation_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                file_id TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (conversation_id, file_id),
                FOREIGN KEY (conversation_id)
                    REFERENCES conversations(id)
                    ON DELETE CASCADE
            )
        """)

        # ---------------- ACCOUNTS ----------------

        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                settings TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Older databases (before accounts) get an owner column.
        # Rows that existed before accounts stay unowned (NULL) until the
        # first account is created, which then takes them over.
        _ensure_column(connection, "memories", "user_id", "INTEGER")
        _ensure_column(connection, "memory_suggestions", "user_id", "INTEGER")

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_memories_user
            ON memories(user_id)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_memory_suggestions_user
            ON memory_suggestions(user_id, status)
        """)


# --------------------------------------------------
# CONVERSATION FUNCTIONS
# --------------------------------------------------

def conversation_exists(conversation_id):

    with db() as connection:

        result = connection.execute(
            "SELECT id FROM conversations WHERE id = ?",
            (conversation_id,)
        ).fetchone()

        return result is not None


def create_conversation(conversation_id, title="New Chat"):

    with db() as connection:

        connection.execute(
            """
            INSERT OR IGNORE INTO conversations (id, title)
            VALUES (?, ?)
            """,
            (conversation_id, title)
        )


def _insert_message(connection, conversation_id, role, content):

    connection.execute(
        """
        INSERT INTO messages (conversation_id, role, content)
        VALUES (?, ?, ?)
        """,
        (conversation_id, role, content)
    )

    connection.execute(
        """
        UPDATE conversations
        SET updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (conversation_id,)
    )


def save_message(conversation_id, role, content):

    with db() as connection:

        _insert_message(connection, conversation_id, role, content)


def save_exchange(conversation_id, user_content, assistant_content):

    with db() as connection:

        _insert_message(connection, conversation_id, "user", user_content)

        _insert_message(
            connection,
            conversation_id,
            "assistant",
            assistant_content
        )

def replace_last_exchange(conversation_id, user_content, assistant_content):
    with db() as connection:

        rows = connection.execute(
            """
            SELECT id, role, content
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT 2
            """,
            (conversation_id,)
        ).fetchall()

        if (
            len(rows) == 2
            and rows[0]["role"] == "assistant"
            and rows[1]["role"] == "user"
            and rows[1]["content"] == user_content
        ):

            connection.execute(
                "DELETE FROM messages WHERE id IN (?, ?)",
                (rows[0]["id"], rows[1]["id"])
            )

        _insert_message(connection, conversation_id, "user", user_content)

        _insert_message(
            connection,
            conversation_id,
            "assistant",
            assistant_content
        )


def get_messages(conversation_id, limit=20):

    with db() as connection:

        rows = connection.execute(
            """
            SELECT role, content
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (conversation_id, limit)
        ).fetchall()

        return [
            {"role": row["role"], "content": row["content"]}
            for row in reversed(rows)
        ]


def delete_conversation(conversation_id):

    with db() as connection:

        connection.execute(
            "DELETE FROM conversations WHERE id = ?",
            (conversation_id,)
        )


# --------------------------------------------------
# CONVERSATION FILE FUNCTIONS
# --------------------------------------------------

def add_conversation_files(conversation_id, file_ids):

    with db() as connection:

        for file_id in file_ids:

            connection.execute(
                """
                INSERT OR IGNORE INTO conversation_files
                    (conversation_id, file_id)
                VALUES (?, ?)
                """,
                (conversation_id, file_id)
            )


def get_conversation_file_ids(conversation_id, limit=10):
    """Return the most recently attached file IDs, oldest first."""

    with db() as connection:

        rows = connection.execute(
            """
            SELECT file_id
            FROM conversation_files
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (conversation_id, limit)
        ).fetchall()

        return [row["file_id"] for row in reversed(rows)]


# --------------------------------------------------
# ACCOUNT FUNCTIONS
# --------------------------------------------------

DEFAULT_SETTINGS = {
    "memory_suggestions": True,
    "answer_style": "balanced",
}

ANSWER_STYLES = ("balanced", "concise", "detailed")


def conversation_prefix(user_id):
    """Every conversation of a user has an ID starting with this."""

    return f"u{int(user_id)}-"


def _public_user(row):

    try:
        stored = json.loads(row["settings"] or "{}")
    except json.JSONDecodeError:
        stored = {}

    settings = dict(DEFAULT_SETTINGS)

    if isinstance(stored, dict):
        settings.update(
            {key: value for key, value in stored.items()
             if key in DEFAULT_SETTINGS}
        )

    return {
        "id": row["id"],
        "email": row["email"],
        "display_name": row["display_name"],
        "settings": settings,
        "created_at": row["created_at"],
    }


def create_user(email, display_name, password_hash):
    """
    Create an account.

    Returns (user_id, is_first_user). The very first account takes over
    memories created before accounts existed.
    """

    try:

        with db() as connection:

            cursor = connection.execute(
                """
                INSERT INTO users (email, display_name, password_hash)
                VALUES (?, ?, ?)
                """,
                (email, display_name, password_hash)
            )

            user_id = cursor.lastrowid

            total = connection.execute(
                "SELECT COUNT(*) AS total FROM users"
            ).fetchone()["total"]

            is_first = total == 1

            if is_first:

                connection.execute(
                    "UPDATE memories SET user_id = ? WHERE user_id IS NULL",
                    (user_id,)
                )

                connection.execute(
                    """
                    UPDATE memory_suggestions
                    SET user_id = ?
                    WHERE user_id IS NULL
                    """,
                    (user_id,)
                )

            return user_id, is_first

    except sqlite3.IntegrityError:

        raise ValueError(
            "An account with this email already exists."
        )


def get_user_by_email(email):
    """Returns the user INCLUDING the password hash, or None."""

    with db() as connection:

        row = connection.execute(
            "SELECT * FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        return dict(row) if row else None


def get_user(user_id):
    """Returns the public user (no password hash), or None."""

    with db() as connection:

        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()

        return _public_user(row) if row else None


def get_password_hash(user_id):

    with db() as connection:

        row = connection.execute(
            "SELECT password_hash FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()

        return row["password_hash"] if row else None


def update_display_name(user_id, display_name):

    with db() as connection:

        connection.execute(
            "UPDATE users SET display_name = ? WHERE id = ?",
            (display_name, user_id)
        )


def update_password_hash(user_id, password_hash):

    with db() as connection:

        connection.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, user_id)
        )


def get_user_settings(user_id):

    user = get_user(user_id)

    return user["settings"] if user else dict(DEFAULT_SETTINGS)


def update_user_settings(user_id, updates):

    if not isinstance(updates, dict):
        raise ValueError("Invalid settings.")

    settings = get_user_settings(user_id)

    if "memory_suggestions" in updates:

        if not isinstance(updates["memory_suggestions"], bool):
            raise ValueError("Invalid memory setting.")

        settings["memory_suggestions"] = updates["memory_suggestions"]

    if "answer_style" in updates:

        if updates["answer_style"] not in ANSWER_STYLES:
            raise ValueError("Invalid answer style.")

        settings["answer_style"] = updates["answer_style"]

    with db() as connection:

        connection.execute(
            "UPDATE users SET settings = ? WHERE id = ?",
            (json.dumps(settings), user_id)
        )

    return settings


def delete_user_conversations(user_id):

    with db() as connection:

        connection.execute(
            "DELETE FROM conversations WHERE id LIKE ?",
            (conversation_prefix(user_id) + "%",)
        )


def delete_user_account(user_id):
    """Delete the user and everything stored for them in the database."""

    delete_user_conversations(user_id)

    with db() as connection:

        connection.execute(
            "DELETE FROM memories WHERE user_id = ?", (user_id,)
        )

        connection.execute(
            "DELETE FROM memory_suggestions WHERE user_id = ?", (user_id,)
        )

        connection.execute(
            "DELETE FROM users WHERE id = ?", (user_id,)
        )


def export_user_data(user_id):
    """Everything stored on the server for this user, as plain data."""

    user = get_user(user_id)

    if not user:
        return None

    conversations = []

    with db() as connection:

        rows = connection.execute(
            """
            SELECT id, title, created_at, updated_at
            FROM conversations
            WHERE id LIKE ?
            ORDER BY created_at
            """,
            (conversation_prefix(user_id) + "%",)
        ).fetchall()

        for row in rows:

            messages = connection.execute(
                """
                SELECT role, content, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY id
                """,
                (row["id"],)
            ).fetchall()

            conversations.append({
                "id": row["id"][len(conversation_prefix(user_id)):],
                "title": row["title"],
                "created_at": row["created_at"],
                "messages": [dict(message) for message in messages],
            })

    return {
        "profile": {
            "email": user["email"],
            "display_name": user["display_name"],
            "created_at": user["created_at"],
        },
        "settings": user["settings"],
        "memories": get_memories(user_id),
        "conversations": conversations,
    }


# --------------------------------------------------
# LONG-TERM MEMORY FUNCTIONS (PER USER)
# --------------------------------------------------

def save_memory(user_id, content, category="general"):

    content, category = validate_memory(content, category)
    normalized = normalize_memory(content)

    with db() as connection:

        existing = connection.execute(
            "SELECT id, content FROM memories WHERE user_id = ?",
            (user_id,)
        ).fetchall()

        for row in existing:

            if normalize_memory(row["content"]) == normalized:
                return row["id"]

        cursor = connection.execute(
            """
            INSERT INTO memories (user_id, content, category)
            VALUES (?, ?, ?)
            """,
            (user_id, content, category)
        )

        return cursor.lastrowid


def get_memories(user_id):

    with db() as connection:

        rows = connection.execute(
            """
            SELECT id, content, category, created_at, updated_at
            FROM memories
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            (user_id,)
        ).fetchall()

        return [dict(row) for row in rows]


def update_memory(user_id, memory_id, content, category="general"):

    content, category = validate_memory(content, category)
    normalized = normalize_memory(content)

    with db() as connection:

        rows = connection.execute(
            """
            SELECT id, content
            FROM memories
            WHERE id != ? AND user_id = ?
            """,
            (memory_id, user_id)
        ).fetchall()

        for row in rows:

            if normalize_memory(row["content"]) == normalized:
                raise ValueError(
                    "An identical memory already exists."
                )

        cursor = connection.execute(
            """
            UPDATE memories
            SET content = ?,
                category = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            (content, category, memory_id, user_id)
        )

        return cursor.rowcount > 0


def delete_memory(user_id, memory_id):

    with db() as connection:

        cursor = connection.execute(
            "DELETE FROM memories WHERE id = ? AND user_id = ?",
            (memory_id, user_id)
        )

        return cursor.rowcount > 0


def delete_all_memories(user_id):

    with db() as connection:

        connection.execute(
            "DELETE FROM memories WHERE user_id = ?",
            (user_id,)
        )

        connection.execute(
            """
            UPDATE memory_suggestions
            SET status = 'rejected', reviewed_at = CURRENT_TIMESTAMP
            WHERE user_id = ? AND status = 'pending'
            """,
            (user_id,)
        )


def search_memories(user_id, query, limit=5):
    """
    Find memories that share meaningful keywords with the user's message.

    This is a lightweight first version of memory retrieval.
    It does not use AI embeddings.
    """

    stop_words = {
        "a", "an", "the", "is", "am", "are", "was", "were",
        "what", "when", "where", "who", "why", "how",
        "do", "does", "did", "can", "could", "would",
        "should", "will", "my", "me", "i", "we", "you",
        "your", "our", "and", "or", "but", "to", "of",
        "in", "on", "for", "with", "about", "tell",
        "please", "it", "this", "that", "have", "has",
        "had", "be", "been", "being", "called", "named"
    }

    query_words = {
        word for word in re.findall(r"[a-zA-Z0-9]+", query.lower())
        if len(word) > 1 and word not in stop_words
    }

    if not query_words:
        return []

    with db() as connection:

        rows = connection.execute(
            """
            SELECT id, content, category, created_at, updated_at
            FROM memories
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            (user_id,)
        ).fetchall()

    ranked_memories = []

    for row in rows:

        memory = dict(row)

        memory_words = {
            word for word in re.findall(
                r"[a-zA-Z0-9]+",
                memory["content"].lower()
            )
            if len(word) > 1
        }

        matching_words = query_words.intersection(memory_words)

        if not matching_words:
            continue

        score = len(matching_words) / len(query_words)

        if query.lower().strip() in memory["content"].lower():
            score += 1

        memory["relevance"] = round(score, 3)

        ranked_memories.append(memory)

    ranked_memories.sort(
        key=lambda item: item["relevance"],
        reverse=True
    )

    return ranked_memories[:max(1, min(limit, 10))]


# --------------------------------------------------
# MEMORY SUGGESTION FUNCTIONS (PER USER)
# --------------------------------------------------

def create_memory_suggestion(user_id, content, category="general"):
    """
    Create a suggestion that requires user approval.

    This function does NOT save anything to long-term memory.
    """

    content, category = validate_memory(content, category)
    normalized = normalize_memory(content)

    with db() as connection:

        # Do not suggest information already saved.
        existing_memories = connection.execute(
            "SELECT content FROM memories WHERE user_id = ?",
            (user_id,)
        ).fetchall()

        for memory in existing_memories:

            if normalize_memory(memory["content"]) == normalized:

                return {
                    "created": False,
                    "reason": "already_saved",
                    "suggestion_id": None
                }

        # Avoid repeating an identical pending suggestion.
        pending = connection.execute(
            """
            SELECT id, content
            FROM memory_suggestions
            WHERE status = 'pending' AND user_id = ?
            """,
            (user_id,)
        ).fetchall()

        for suggestion in pending:

            if normalize_memory(suggestion["content"]) == normalized:

                return {
                    "created": False,
                    "reason": "already_pending",
                    "suggestion_id": suggestion["id"]
                }

        cursor = connection.execute(
            """
            INSERT INTO memory_suggestions (user_id, content, category)
            VALUES (?, ?, ?)
            """,
            (user_id, content, category)
        )

        return {
            "created": True,
            "reason": "created",
            "suggestion_id": cursor.lastrowid
        }


def get_pending_memory_suggestions(user_id):

    with db() as connection:

        rows = connection.execute(
            """
            SELECT id, content, category, created_at
            FROM memory_suggestions
            WHERE status = 'pending' AND user_id = ?
            ORDER BY id DESC
            """,
            (user_id,)
        ).fetchall()

        return [dict(row) for row in rows]


def approve_memory_suggestion(user_id, suggestion_id):
    """
    Approve a suggestion and move it into long-term memory.
    Duplicate memories are reused instead of inserted again.
    """

    with db() as connection:

        suggestion = connection.execute(
            """
            SELECT id, content, category, status
            FROM memory_suggestions
            WHERE id = ? AND user_id = ?
            """,
            (suggestion_id, user_id)
        ).fetchone()

        if not suggestion or suggestion["status"] != "pending":
            return None

        normalized = normalize_memory(suggestion["content"])

        existing_memories = connection.execute(
            "SELECT id, content FROM memories WHERE user_id = ?",
            (user_id,)
        ).fetchall()

        memory_id = None

        for memory in existing_memories:

            if normalize_memory(memory["content"]) == normalized:
                memory_id = memory["id"]
                break

        if memory_id is None:

            cursor = connection.execute(
                """
                INSERT INTO memories (user_id, content, category)
                VALUES (?, ?, ?)
                """,
                (user_id, suggestion["content"], suggestion["category"])
            )

            memory_id = cursor.lastrowid

        connection.execute(
            """
            UPDATE memory_suggestions
            SET status = 'approved',
                reviewed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (suggestion_id,)
        )

        return {
            "suggestion_id": suggestion_id,
            "memory_id": memory_id
        }


def reject_memory_suggestion(user_id, suggestion_id):

    with db() as connection:

        cursor = connection.execute(
            """
            UPDATE memory_suggestions
            SET status = 'rejected',
                reviewed_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND user_id = ?
              AND status = 'pending'
            """,
            (suggestion_id, user_id)
        )

        return cursor.rowcount > 0

    # --------------------------------------------------
# ACCOUNT FUNCTIONS
# --------------------------------------------------

DEFAULT_SETTINGS = {
    "memory_suggestions": True,
    "answer_style": "balanced",
}

ANSWER_STYLES = ("balanced", "concise", "detailed")


def conversation_prefix(user_id):
    """Every conversation of a user has an ID starting with this."""

    return f"u{int(user_id)}-"


def _public_user(row):

    try:
        stored = json.loads(row["settings"] or "{}")
    except json.JSONDecodeError:
        stored = {}

    settings = dict(DEFAULT_SETTINGS)

    if isinstance(stored, dict):
        settings.update(
            {
                key: value
                for key, value in stored.items()
                if key in DEFAULT_SETTINGS
            }
        )

    return {
        "id": row["id"],
        "email": row["email"],
        "display_name": row["display_name"],
        "settings": settings,
        "created_at": row["created_at"],
    }


def create_user(email, display_name, password_hash):
    """
    Create an account.

    Returns (user_id, is_first_user). The very first account takes over
    memories created before accounts existed.
    """

    try:

        with db() as connection:

            cursor = connection.execute(
                """
                INSERT INTO users (email, display_name, password_hash)
                VALUES (?, ?, ?)
                """,
                (email, display_name, password_hash)
            )

            user_id = cursor.lastrowid

            total = connection.execute(
                "SELECT COUNT(*) AS total FROM users"
            ).fetchone()["total"]

            is_first = total == 1

            if is_first:

                connection.execute(
                    "UPDATE memories SET user_id = ? WHERE user_id IS NULL",
                    (user_id,)
                )

                connection.execute(
                    """
                    UPDATE memory_suggestions
                    SET user_id = ?
                    WHERE user_id IS NULL
                    """,
                    (user_id,)
                )

            return user_id, is_first

    except sqlite3.IntegrityError:

        raise ValueError(
            "An account with this email already exists."
        )


def get_user_by_email(email):
    """Returns the user INCLUDING the password hash, or None."""

    with db() as connection:

        row = connection.execute(
            "SELECT * FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        return dict(row) if row else None


def get_user(user_id):
    """Returns the public user (no password hash), or None."""

    with db() as connection:

        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()

        return _public_user(row) if row else None


def get_password_hash(user_id):

    with db() as connection:

        row = connection.execute(
            "SELECT password_hash FROM users WHERE id = ?",
            (user_id,)
        ).fetchone()

        return row["password_hash"] if row else None


def update_display_name(user_id, display_name):

    with db() as connection:

        connection.execute(
            "UPDATE users SET display_name = ? WHERE id = ?",
            (display_name, user_id)
        )


def update_password_hash(user_id, password_hash):

    with db() as connection:

        connection.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, user_id)
        )


def get_user_settings(user_id):

    user = get_user(user_id)

    return user["settings"] if user else dict(DEFAULT_SETTINGS)


def update_user_settings(user_id, updates):

    if not isinstance(updates, dict):
        raise ValueError("Invalid settings.")

    settings = get_user_settings(user_id)

    if "memory_suggestions" in updates:

        if not isinstance(updates["memory_suggestions"], bool):
            raise ValueError("Invalid memory setting.")

        settings["memory_suggestions"] = updates["memory_suggestions"]

    if "answer_style" in updates:

        if updates["answer_style"] not in ANSWER_STYLES:
            raise ValueError("Invalid answer style.")

        settings["answer_style"] = updates["answer_style"]

    with db() as connection:

        connection.execute(
            "UPDATE users SET settings = ? WHERE id = ?",
            (json.dumps(settings), user_id)
        )

    return settings


def delete_user_conversations(user_id):

    with db() as connection:

        connection.execute(
            "DELETE FROM conversations WHERE id LIKE ?",
            (conversation_prefix(user_id) + "%",)
        )


def delete_user_account(user_id):
    """Delete the user and everything stored for them in the database."""

    delete_user_conversations(user_id)

    with db() as connection:

        connection.execute(
            "DELETE FROM memories WHERE user_id = ?",
            (user_id,)
        )

        connection.execute(
            "DELETE FROM memory_suggestions WHERE user_id = ?",
            (user_id,)
        )

        connection.execute(
            "DELETE FROM users WHERE id = ?",
            (user_id,)
        )


def export_user_data(user_id):
    """Everything stored on the server for this user, as plain data."""

    user = get_user(user_id)

    if not user:
        return None

    conversations = []

    with db() as connection:

        rows = connection.execute(
            """
            SELECT id, title, created_at, updated_at
            FROM conversations
            WHERE id LIKE ?
            ORDER BY created_at
            """,
            (conversation_prefix(user_id) + "%",)
        ).fetchall()

        for row in rows:

            messages = connection.execute(
                """
                SELECT role, content, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY id
                """,
                (row["id"],)
            ).fetchall()

            conversations.append({
                "id": row["id"][len(conversation_prefix(user_id)):],
                "title": row["title"],
                "created_at": row["created_at"],
                "messages": [
                    dict(message)
                    for message in messages
                ],
            })

    return {
        "profile": {
            "email": user["email"],
            "display_name": user["display_name"],
            "created_at": user["created_at"],
        },
        "settings": user["settings"],
        "memories": get_memories(user_id),
        "conversations": conversations,
    }
