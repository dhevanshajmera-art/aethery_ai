import json
import threading
import uuid

from datetime import datetime

from pathlib import Path, PurePosixPath
from werkzeug.utils import secure_filename


# --------------------------------------------------
# STORAGE CONFIGURATION
# --------------------------------------------------

BASE_DIR = Path.home() / ".aethery"
FILES_DIR = BASE_DIR / "files"
INDEX_FILE = BASE_DIR / "files_index.json"

MAX_FILE_SIZE = 25 * 1024 * 1024  # 25 MB
MAX_FILES_PER_UPLOAD = 100
MAX_STORED_FILES = 1000

ALLOWED_EXTENSIONS = {
    # pictures and scans
    ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".tif", ".tiff", ".bmp",

    # documents
    ".pdf", ".doc", ".docx", ".pptx", ".xlsx",

    # text and data
    ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".log",
    ".html", ".htm", ".yaml", ".yml", ".ini", ".toml", ".sql",
    ".py", ".js", ".ts", ".css",
}

OCR_CACHE_DIR = BASE_DIR / "ocr_cache"


def _remove_ocr_cache(file_id):
    """Text read from a scanned file must disappear with the file."""

    try:
        (
            OCR_CACHE_DIR / f"{file_id}.txt"
        ).unlink(missing_ok=True)

    except OSError:
        pass


_storage_lock = threading.RLock()


# --------------------------------------------------
# INITIALIZATION
# --------------------------------------------------

def initialize_file_storage():
    BASE_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    FILES_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    with _storage_lock:
        if not INDEX_FILE.exists():
            INDEX_FILE.write_text(
                "[]",
                encoding="utf-8"
            )


# --------------------------------------------------
# INDEX HELPERS
# --------------------------------------------------

def _read_index():
    initialize_file_storage()

    try:
        data = json.loads(
            INDEX_FILE.read_text(
                encoding="utf-8"
            )
        )

        return data if isinstance(data, list) else []

    except (json.JSONDecodeError, OSError):
        return []


def _write_index(data):
    temporary_file = INDEX_FILE.with_suffix(".tmp")

    temporary_file.write_text(
        json.dumps(
            data,
            indent=4,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    temporary_file.replace(INDEX_FILE)


# --------------------------------------------------
# FILE VALIDATION
# --------------------------------------------------

def _validate_filename(filename):
    if not filename:
        raise ValueError("A file has no name.")

    extension = Path(filename).suffix.lower()

    if extension not in ALLOWED_EXTENSIONS:
        raise ValueError(
            f"File type not supported: {extension or 'unknown'}"
        )

    safe_name = secure_filename(
        Path(filename).name
    )

    if not safe_name:
        raise ValueError("Invalid filename.")

    return safe_name


def _validate_relative_path(relative_path, filename):
    if not relative_path:
        return filename

    path = PurePosixPath(
        relative_path.replace("\\", "/")
    )

    if (
        path.is_absolute()
        or ".." in path.parts
        or ":" in relative_path
    ):
        raise ValueError("Invalid folder path.")

    safe_parts = [
        secure_filename(part)
        for part in path.parts[:-1]
        if part not in ("", ".", "..")
    ]

    safe_filename_only = _validate_filename(
        filename
    )

    return "/".join(
        safe_parts + [safe_filename_only]
    )


# --------------------------------------------------
# SAVE UPLOADED FILES
# --------------------------------------------------

def save_uploaded_files(
    uploaded_files,
    relative_paths=None,
    owner_id=None
):
    initialize_file_storage()

    if owner_id is None:
        raise ValueError(
            "You must be logged in to upload files."
        )

    uploaded_files = [
        file
        for file in uploaded_files
        if file and file.filename
    ]

    if not uploaded_files:
        raise ValueError(
            "No files were selected."
        )

    if len(uploaded_files) > MAX_FILES_PER_UPLOAD:
        raise ValueError(
            f"You can upload a maximum of "
            f"{MAX_FILES_PER_UPLOAD} files at once."
        )

    relative_paths = relative_paths or []

    saved_files = []

    with _storage_lock:
        index = _read_index()

        owned_count = sum(
            1
            for item in index
            if item.get("owner_id") == owner_id
        )

        if owned_count + len(uploaded_files) > MAX_STORED_FILES:
            raise ValueError(
                "Your Aethery Library has reached its file limit."
            )

        for position, uploaded_file in enumerate(uploaded_files):
            original_name = uploaded_file.filename

            safe_name = _validate_filename(
                original_name
            )

            relative_path = (
                relative_paths[position]
                if position < len(relative_paths)
                else safe_name
            )

            library_path = _validate_relative_path(
                relative_path,
                safe_name
            )

            content = uploaded_file.read()

            if len(content) > MAX_FILE_SIZE:
                raise ValueError(
                    f"{original_name} exceeds the 25 MB file limit."
                )

            if not content:
                raise ValueError(
                    f"{original_name} is empty."
                )

            file_id = uuid.uuid4().hex

            stored_name = (
                f"{file_id}{Path(safe_name).suffix.lower()}"
            )

            destination = FILES_DIR / stored_name

            destination.write_bytes(content)

            metadata = {
                "id": file_id,
                "name": safe_name,
                "original_name": original_name,
                "relative_path": library_path,
                "stored_name": stored_name,
                "size": len(content),
                "extension": Path(safe_name).suffix.lower(),
                "uploaded_at": (
                    __import__("datetime").datetime.now().isoformat()
                ),
                "owner_id": owner_id,
            }

            index.append(metadata)

            saved_files.append({
                key: value
                for key, value in metadata.items()
                if key not in (
                    "stored_name",
                    "owner_id"
                )
            })

        _write_index(index)

    return saved_files


# --------------------------------------------------
# SAVE A GENERATED IMAGE
# --------------------------------------------------

GENERATED_IMAGE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


def save_generated_image(
    content,
    mime_type,
    owner_id,
    prompt=""
):
    """
    Store an image created by Aethery in the person's Library.
    Returns the same public record that uploads return.
    """

    initialize_file_storage()

    if owner_id is None:
        raise ValueError(
            "You must be logged in to create images."
        )

    extension = GENERATED_IMAGE_EXTENSIONS.get(
        mime_type
    )

    if not extension or not content:
        raise ValueError(
            "The generated image could not be saved."
        )

    if len(content) > MAX_FILE_SIZE:
        raise ValueError(
            "The generated image is too large to save."
        )

    with _storage_lock:
        index = _read_index()

        owned_count = sum(
            1
            for item in index
            if item.get("owner_id") == owner_id
        )

        if owned_count + 1 > MAX_STORED_FILES:
            raise ValueError(
                "Your Aethery Library has reached its file limit. "
                "Delete some files to create more images."
            )

        file_id = uuid.uuid4().hex

        stored_name = f"{file_id}{extension}"

        (
            FILES_DIR / stored_name
        ).write_bytes(content)

        now = datetime.now()

        name = (
            f"aethery-image-{now:%Y%m%d-%H%M%S}-"
            f"{file_id[:6]}{extension}"
        )

        metadata = {
            "id": file_id,
            "name": name,
            "original_name": name,
            "relative_path": f"Generated images/{name}",
            "stored_name": stored_name,
            "size": len(content),
            "extension": extension,
            "uploaded_at": now.isoformat(),
            "owner_id": owner_id,
            "kind": "generated",
            "prompt": (prompt or "")[:500],
        }

        index.append(metadata)

        _write_index(index)

    return {
        key: value
        for key, value in metadata.items()
        if key not in (
            "stored_name",
            "owner_id"
        )
    }


# --------------------------------------------------
# LIST LIBRARY FILES
# --------------------------------------------------

def list_stored_files(owner_id):
    with _storage_lock:
        index = _read_index()

        return [
            {
                key: value
                for key, value in item.items()
                if key not in (
                    "stored_name",
                    "owner_id"
                )
            }
            for item in index
            if item.get("owner_id") == owner_id
        ]


# --------------------------------------------------
# GET FILE FOR DOWNLOAD
# --------------------------------------------------

def get_stored_file(file_id, owner_id):
    if (
        not isinstance(file_id, str)
        or len(file_id) != 32
        or any(
            character not in "0123456789abcdef"
            for character in file_id
        )
    ):
        return None

    with _storage_lock:
        index = _read_index()

        for item in index:
            if (
                item.get("id") == file_id
                and item.get("owner_id") == owner_id
            ):
                path = FILES_DIR / item["stored_name"]

                if path.is_file() and path.parent == FILES_DIR:
                    return path, item

    return None


# --------------------------------------------------
# DELETE FILE
# --------------------------------------------------

def delete_stored_file(file_id, owner_id):
    if (
        not isinstance(file_id, str)
        or len(file_id) != 32
        or any(
            character not in "0123456789abcdef"
            for character in file_id
        )
    ):
        return False

    with _storage_lock:
        index = _read_index()

        for position, item in enumerate(index):
            if (
                item.get("id") == file_id
                and item.get("owner_id") == owner_id
            ):
                path = FILES_DIR / item["stored_name"]

                if path.parent == FILES_DIR and path.is_file():
                    path.unlink()

                _remove_ocr_cache(file_id)

                index.pop(position)

                _write_index(index)

                return True

    return False


# --------------------------------------------------
# ACCOUNT HELPERS
# --------------------------------------------------

def claim_unowned_files(owner_id):
    """
    Files uploaded before accounts existed have no owner.
    The first account created takes them over.
    """

    with _storage_lock:
        index = _read_index()
        changed = False

        for item in index:
            if item.get("owner_id") is None:
                item["owner_id"] = owner_id
                changed = True

        if changed:
            _write_index(index)


def delete_user_files(owner_id):
    """Delete every file that belongs to one account."""

    with _storage_lock:
        index = _read_index()
        remaining = []

        for item in index:
            if item.get("owner_id") != owner_id:
                remaining.append(item)
                continue

            path = FILES_DIR / item["stored_name"]

            if path.parent == FILES_DIR and path.is_file():
                path.unlink()

            _remove_ocr_cache(
                item.get("id", "")
            )

        _write_index(remaining)

# --------------------------------------------------
# SAVE A GENERATED DOCUMENT OR OTHER FILE
# --------------------------------------------------

def save_generated_file(
    content,
    filename,
    owner_id,
    kind="generated_file",
    prompt=""
):
    """
    Save generated files using the same storage and index
    as uploaded files and generated images.
    """

    initialize_file_storage()

    if owner_id is None:
        raise ValueError(
            "You must be logged in to save generated files."
        )

    if not isinstance(content, bytes) or not content:
        raise ValueError("Generated file is empty or invalid.")

    if len(content) > MAX_FILE_SIZE:
        raise ValueError("Generated file exceeds the 25 MB limit.")

    if not filename:
        raise ValueError("Generated file has no filename.")

    safe_name = secure_filename(Path(filename).name)

    if not safe_name or not Path(safe_name).suffix:
        raise ValueError("Generated filename or extension is invalid.")

    with _storage_lock:
        index = _read_index()

        owned_count = sum(
            1 for item in index
            if item.get("owner_id") == owner_id
        )

        if owned_count >= MAX_STORED_FILES:
            raise ValueError(
                "Your Aethery Library has reached its file limit."
            )

        file_id = uuid.uuid4().hex
        extension = Path(safe_name).suffix.lower()
        stored_name = f"{file_id}{extension}"

        destination = FILES_DIR / stored_name
        destination.write_bytes(content)

        now = datetime.now()

        metadata = {
            "id": file_id,
            "name": safe_name,
            "original_name": safe_name,
            "relative_path": f"Generated files/{safe_name}",
            "stored_name": stored_name,
            "size": len(content),
            "extension": extension,
            "uploaded_at": now.isoformat(),
            "owner_id": owner_id,
            "kind": kind,
            "prompt": (prompt or "")[:500],
        }

        index.append(metadata)
        _write_index(index)

    return {
        key: value
        for key, value in metadata.items()
        if key not in ("stored_name", "owner_id")
    }
    """
    Save a generated document using the existing file storage system.
    """
    import uuid
    from pathlib import Path

    user_id = str(user_id)
    filename = Path(filename).name

    file_id = str(uuid.uuid4())

    # Use the existing upload/storage directory.
    upload_dir = Path(__file__).resolve().parent / "generated_files" / user_id
    upload_dir.mkdir(parents=True, exist_ok=True)

    file_path = upload_dir / f"{file_id}_{filename}"
    file_path.write_bytes(file_bytes)

    return {
        key: value
        for key, value in metadata.items()
        if key not in ("stored_name", "owner_id")
    }
