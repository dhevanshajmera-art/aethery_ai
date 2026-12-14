"""SQLite FTS5 document index for private, per-user Library retrieval."""
from __future__ import annotations

import logging
import re

from database import db

logger = logging.getLogger(__name__)
FTS_AVAILABLE = True


def initialize_document_index():
    global FTS_AVAILABLE

    with db() as connection:
        try:
            connection.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS document_chunks USING fts5(
                    user_id UNINDEXED,
                    file_id UNINDEXED,
                    file_name UNINDEXED,
                    content,
                    tokenize='unicode61'
                )
            """)

            FTS_AVAILABLE = True

        except Exception:
            logger.warning(
                "SQLite FTS5 is unavailable; using the LIKE-based document index."
            )

            connection.execute("""
                CREATE TABLE IF NOT EXISTS document_chunks (
                    user_id TEXT NOT NULL,
                    file_id TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    content TEXT NOT NULL
                )
            """)

            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_document_user "
                "ON document_chunks(user_id)"
            )

            FTS_AVAILABLE = False


def _chunks(text, size=1200, overlap=180):
    text = " ".join((text or "").split())

    if not text:
        return []

    output = []
    start = 0

    while start < len(text):
        end = min(len(text), start + size)

        if end < len(text):
            boundary = text.rfind(
                " ",
                start + size // 2,
                end
            )

            if boundary > start:
                end = boundary

        output.append(text[start:end].strip())

        if end >= len(text):
            break

        start = max(start + 1, end - overlap)

    return [part for part in output if part]


def index_file(file_id, user_id):
    """Extract and index one owned text document. Images are skipped."""
    from file_service import get_stored_file

    initialize_document_index()

    with db() as connection:
        existing = connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM document_chunks
            WHERE user_id = ? AND file_id = ?
            """,
            (str(user_id), file_id),
        ).fetchone()["total"]

    if existing:
        return {
            "indexed": True,
            "chunks": int(existing),
            "file_id": file_id,
            "already_indexed": True,
        }

    stored = get_stored_file(file_id, user_id)

    if not stored:
        return {
            "indexed": False,
            "reason": "not_found",
        }

    path, metadata = stored

    if path.suffix.lower() in {
        ".png", ".jpg", ".jpeg", ".gif", ".webp",
        ".tif", ".tiff", ".bmp"
    }:
        return {
            "indexed": False,
            "reason": "image",
        }

    from attachment_reader import load_chat_attachments

    context, _ = load_chat_attachments(
        [file_id],
        user_id
    )

    marker = "CONTENT:\n"

    content = (
        context.split(marker, 1)[1]
        if marker in context
        else context
    )

    chunks = _chunks(content)

    initialize_document_index()

    with db() as connection:
        connection.execute(
            """
            DELETE FROM document_chunks
            WHERE user_id = ? AND file_id = ?
            """,
            (str(user_id), file_id),
        )

        name = str(
            metadata.get("original_name")
            or metadata.get("name")
            or path.name
        )[:250]

        connection.executemany(
            """
            INSERT INTO document_chunks(
                user_id,
                file_id,
                file_name,
                content
            )
            VALUES (?, ?, ?, ?)
            """,
            [
                (str(user_id), file_id, name, chunk)
                for chunk in chunks
            ],
        )

    return {
        "indexed": bool(chunks),
        "chunks": len(chunks),
        "file_id": file_id,
    }


def index_files(file_ids, user_id):
    results = []

    for file_id in file_ids or []:
        try:
            results.append(
                index_file(file_id, user_id)
            )

        except Exception as error:
            logger.warning(
                "Could not index file %s (%s).",
                str(file_id)[:12],
                type(error).__name__,
            )

            results.append({
                "indexed": False,
                "file_id": file_id,
                "reason": "extraction_failed",
            })

    return results


def search_document_chunks(
    user_id,
    query,
    limit=5,
    exclude_file_ids=None
):
    terms = list(
        dict.fromkeys(
            re.findall(
                r"[A-Za-z0-9]{3,}",
                (query or "").lower()
            )
        )
    )[:12]

    if not terms:
        return ""

    initialize_document_index()

    exclude_file_ids = set(exclude_file_ids or [])

    with db() as connection:
        rows = []

        if FTS_AVAILABLE:
            match = " OR ".join(
                '"' + term.replace('"', '') + '"'
                for term in terms
            )

            rows = connection.execute(
                """
                SELECT file_id, file_name, content
                FROM document_chunks
                WHERE document_chunks MATCH ? AND user_id = ?
                ORDER BY bm25(document_chunks)
                LIMIT ?
                """,
                (
                    match,
                    str(user_id),
                    max(1, min(limit * 3, 15)),
                ),
            ).fetchall()

        else:
            clauses = " OR ".join(
                "content LIKE ?"
                for _ in terms
            )

            params = (
                ["%" + term + "%" for term in terms]
                + [str(user_id), max(1, min(limit * 3, 15))]
            )

            rows = connection.execute(
                f"""
                SELECT file_id, file_name, content
                FROM document_chunks
                WHERE ({clauses}) AND user_id = ?
                LIMIT ?
                """,
                params,
            ).fetchall()

    selected = []

    for row in rows:
        if row["file_id"] in exclude_file_ids:
            continue

        selected.append(row)

        if len(selected) >= limit:
            break

    if not selected:
        return ""

    return "\n\n".join(
        f"LIBRARY DOCUMENT: {row['file_name']}\n"
        f"EXCERPT: {row['content']}"
        for row in selected
    )


def delete_indexed_file(file_id, user_id):
    initialize_document_index()

    with db() as connection:
        connection.execute(
            """
            DELETE FROM document_chunks
            WHERE user_id = ? AND file_id = ?
            """,
            (str(user_id), file_id),
        )


def delete_user_index(user_id):
    initialize_document_index()

    with db() as connection:
        connection.execute(
            """
            DELETE FROM document_chunks
            WHERE user_id = ?
            """,
            (str(user_id),),
        )