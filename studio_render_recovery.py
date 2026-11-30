"""Encrypted, short-lived recovery of a validated render before cloud saving.

Only ciphertext is placed in the Actions recovery cache. The key is derived
from a server-only credential (or a separately configured recovery secret),
with domain separation. The authenticated payload binds the production ID,
immutable input fingerprint, full checkpoint metadata and original MP4.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import struct
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"LXQ-RCV1"
CHUNK = 1024 * 1024
MAX_METADATA = 4 * 1024 * 1024
MAX_MEDIA = 2 * 1024 * 1024 * 1024
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def recovery_dir() -> Path:
    return Path(os.getenv("STUDIO_RENDER_RECOVERY_DIR", ".studio-render-recovery"))


def recovery_path(video_id: str) -> Path:
    if not UUID.fullmatch(video_id):
        raise ValueError("Recovery requires a valid Studio production ID.")
    return recovery_dir() / (video_id.lower() + ".enc")


def recovery_exists(video_id: str) -> bool:
    return bool(UUID.fullmatch(video_id)) and recovery_path(video_id).is_file()


def _key() -> bytes:
    secret = (os.getenv("STUDIO_RECOVERY_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
              or os.getenv("SUPABASE_KEY") or "")
    if not secret:
        raise RuntimeError("The private render recovery key is unavailable.")
    return hmac.new(secret.encode(), b"LenxiQ Studio/render-recovery/v1", hashlib.sha256).digest()


def _aad(video_id: str) -> bytes:
    return MAGIC + b":" + video_id.lower().encode("ascii")


def preserve_recovery(video_id: str, final: Path, checkpoint: dict) -> Path:
    """Atomically encrypt a completed MP4 and its matching checkpoint."""
    path = recovery_path(video_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    size = final.stat().st_size
    if not 0 < size <= MAX_MEDIA:
        raise ValueError("Completed render exceeds the recovery file limit.")
    metadata = json.dumps({"checkpoint": checkpoint, "bytes": size}, ensure_ascii=False,
                          separators=(",", ":")).encode()
    if len(metadata) > MAX_METADATA:
        raise ValueError("Completed render recovery metadata is too large.")
    nonce = os.urandom(12)
    cipher = Cipher(algorithms.AES(_key()), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(_aad(video_id))
    temp = path.with_suffix(".tmp")
    try:
        with final.open("rb") as source, temp.open("wb") as output:
            output.write(MAGIC + nonce)
            output.write(cipher.update(struct.pack(">I", len(metadata)) + metadata))
            while chunk := source.read(CHUNK):
                output.write(cipher.update(chunk))
            output.write(cipher.finalize())
            output.write(cipher.tag)
            output.flush()
            os.fsync(output.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def restore_recovery(video_id: str, fingerprint: str, target: Path) -> dict:
    """Authenticate the whole cache entry before using its metadata or MP4."""
    path = recovery_path(video_id)
    if not path.is_file():
        raise ValueError("Completed render backup is unavailable. No new render was started.")
    file_size = path.stat().st_size
    header = len(MAGIC) + 12
    if not header + 16 + 4 < file_size <= MAX_MEDIA + MAX_METADATA + header + 20:
        raise ValueError("Completed render backup has an invalid size. No new render was started.")
    plaintext = target.with_suffix(".recovery-plain")
    partial = target.with_suffix(".recovery-part")
    try:
        with path.open("rb") as source:
            magic, nonce = source.read(len(MAGIC)), source.read(12)
            if magic != MAGIC:
                raise ValueError("Unrecognized completed render backup.")
            source.seek(-16, os.SEEK_END)
            tag = source.read(16)
            source.seek(header)
            left = file_size - header - 16
            cipher = Cipher(algorithms.AES(_key()), modes.GCM(nonce, tag)).decryptor()
            cipher.authenticate_additional_data(_aad(video_id))
            with plaintext.open("wb") as output:
                while left:
                    chunk = source.read(min(CHUNK, left))
                    if not chunk:
                        raise ValueError("Truncated completed render backup.")
                    left -= len(chunk)
                    output.write(cipher.update(chunk))
                output.write(cipher.finalize())
        # No metadata or picture is trusted until authentication succeeds.
        with plaintext.open("rb") as source:
            metadata_size = struct.unpack(">I", source.read(4))[0]
            if not 0 < metadata_size <= MAX_METADATA:
                raise ValueError("Invalid completed render backup metadata.")
            body = json.loads(source.read(metadata_size))
            checkpoint = body["checkpoint"]
            size = body["bytes"]
            if (not isinstance(checkpoint, dict) or checkpoint.get("version") != 1
                    or checkpoint.get("fingerprint") != fingerprint
                    or type(size) is not int or not 0 < size <= MAX_MEDIA
                    or plaintext.stat().st_size != 4 + metadata_size + size):
                raise ValueError("Completed render backup does not match this production.")
            with partial.open("wb") as output:
                shutil.copyfileobj(source, output, CHUNK)
        partial.replace(target)
        return checkpoint
    except Exception as error:
        raise ValueError("Completed render recovery could not be verified. No new render was started.") from error
    finally:
        plaintext.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)


def remove_recovery(video_id: str) -> None:
    if UUID.fullmatch(video_id):
        recovery_path(video_id).unlink(missing_ok=True)
