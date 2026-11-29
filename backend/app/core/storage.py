import hashlib
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from app.core.exceptions import AppError, BadRequestError, NotFoundError

CHUNK_SIZE = 64 * 1024
SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,10}$")


@dataclass(frozen=True)
class StoredFile:
    """Metadata returned after persisting an uploaded file."""

    storage_key: str
    size_bytes: int
    sha256: str


class LocalFileStorage:
    """Local filesystem storage for audio chunks and whiteboard photos with SHA-256 verification."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir.resolve()

    def save_upload(
        self,
        subdir: str,
        upload_file: UploadFile,
        *,
        expected_sha256: str | None = None,
        max_bytes: int | None = None,
    ) -> StoredFile:
        """Stream an upload to disk while computing SHA-256 and checking integrity limits."""
        raw_ext = Path(upload_file.filename or "").suffix.lower()
        ext = raw_ext if SAFE_EXT_RE.match(raw_ext) else ""
        rel_key = f"{subdir.strip('/')}/{uuid.uuid4().hex}{ext}"
        target = (self.base_dir / rel_key).resolve()

        if not target.is_relative_to(self.base_dir):
            raise BadRequestError("storage_error")

        hasher = hashlib.sha256()
        total_bytes = 0

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as out_file:
                while True:
                    chunk = upload_file.file.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if max_bytes is not None and total_bytes > max_bytes:
                        out_file.close()
                        target.unlink(missing_ok=True)
                        raise BadRequestError("file_too_large")
                    hasher.update(chunk)
                    out_file.write(chunk)
        except AppError:
            raise
        except OSError as exc:
            target.unlink(missing_ok=True)
            raise AppError("storage_error", status_code=500) from exc

        digest = hasher.hexdigest()
        if expected_sha256 and digest.lower() != expected_sha256.strip().lower():
            target.unlink(missing_ok=True)
            raise BadRequestError("checksum_mismatch")

        return StoredFile(storage_key=rel_key, size_bytes=total_bytes, sha256=digest)

    def resolve_path(self, storage_key: str) -> Path:
        """Resolve stored key to an existing file path safely inside base_dir."""
        target = (self.base_dir / storage_key).resolve()
        if not target.is_relative_to(self.base_dir) or not target.is_file():
            raise NotFoundError("not_found")
        return target

    def save_bytes(self, subdir: str, filename: str, data: bytes) -> StoredFile:
        """Persist raw bytes safely inside base_dir and return metadata with SHA-256."""
        safe_name = Path(filename).name
        if not safe_name or safe_name in (".", ".."):
            safe_name = f"{uuid.uuid4().hex}.bin"
        rel_key = f"{subdir.strip('/')}/{safe_name}"
        target = (self.base_dir / rel_key).resolve()
        if not target.is_relative_to(self.base_dir):
            raise BadRequestError("storage_error")

        digest = hashlib.sha256(data).hexdigest()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            target.unlink(missing_ok=True)
            raise AppError("storage_error", status_code=500) from exc

        return StoredFile(storage_key=rel_key, size_bytes=len(data), sha256=digest)

    def read_bytes(self, storage_key: str) -> bytes:
        """Read bytes from an existing file inside base_dir."""
        target = self.resolve_path(storage_key)
        try:
            return target.read_bytes()
        except OSError as exc:
            raise AppError("storage_error", status_code=500) from exc

    def delete_file(self, storage_key: str | None) -> None:
        """Remove file from disk if present; ignore already-removed files."""
        if not storage_key:
            return
        try:
            target = (self.base_dir / storage_key).resolve()
            if target.is_relative_to(self.base_dir) and target.is_file():
                target.unlink()
        except OSError:
            pass
