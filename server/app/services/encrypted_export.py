"""Password-encrypted whole-life export container (``.llenc``).

The plain export ZIP is the most sensitive file LifeLog produces
(FINAL-c7 finding 9 / review R06). This wraps it in an authenticated,
passphrase-encrypted container so the artifact at rest (disk, cloud
drive, email attachment) is not a readable life:

- Key: scrypt (N=2**17, r=8, p=1, 16-byte random salt) -> AES-256.
- Cipher: AES-256-GCM in 1 MiB frames. Each frame's nonce is the
  random 8-byte prefix + 32-bit frame counter; the header bytes, frame
  index and a final-frame flag are the AAD, so truncation, reordering
  and header tampering all fail authentication.
- Format: ``LLENC1\\n`` + 4-byte big-endian header length + JSON header
  (KDF/cipher parameters only -- no content, no owner identity) +
  frames of ``4-byte length + ciphertext``.

The passphrase is never stored or logged; losing it loses the export.
Decryption validates KDF parameters against hard bounds before doing
any work, so a crafted header cannot turn import into a memory DoS.
"""

import hashlib
import json
import os
import struct
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"LLENC1\n"
MIN_PASSPHRASE_LENGTH = 12
_CHUNK = 1024 * 1024
_SCRYPT = {"n": 2**17, "r": 8, "p": 1}
# Hard bounds for header-supplied parameters (import-side DoS guard).
_MAX_SCRYPT_N = 2**20
_MAX_CHUNK = 16 * 1024 * 1024


class EncryptedExportError(ValueError):
    """Malformed container, wrong passphrase, or tampered ciphertext."""


def is_encrypted_export(content: bytes) -> bool:
    return content.startswith(MAGIC)


def resolve_export_encryption(
    encrypted: bool | None,
    *,
    confirm_plaintext: bool = False,
    passphrase_present: bool = False,
) -> bool:
    """CE safe default (R06 blocker 2): exports are encrypted unless the
    owner explicitly opts into plaintext twice over.

    - ``encrypted=None`` (parameter omitted, the default path): encrypted.
      A passphrase must be supplied; without one this refuses rather than
      silently downgrading to a readable whole-life ZIP.
    - ``encrypted=True``: encrypted (passphrase required).
    - ``encrypted=False``: plaintext ONLY with ``confirm_plaintext=True``
      (anti-lock-in escape hatch, never the accidental default).
    Returns True when the artifact must be encrypted. Raises
    EncryptedExportError with an actionable message otherwise.
    """
    if encrypted is False:
        if confirm_plaintext:
            return False
        raise EncryptedExportError(
            "Plaintext export requires explicit confirmation: pass "
            "?encrypted=false&confirm_plaintext=true to download an "
            "unencrypted archive, or supply an export passphrase for "
            "the encrypted default")
    if not passphrase_present:
        raise EncryptedExportError(
            "Exports are encrypted by default: supply a passphrase "
            f"(>={MIN_PASSPHRASE_LENGTH} chars) in the "
            "X-LifeLog-Export-Passphrase header, or explicitly opt "
            "into plaintext with ?encrypted=false&confirm_plaintext=true")
    return True


def _derive_key(passphrase: str, salt: bytes, params: dict[str, int]) -> bytes:
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=params["n"],
        r=params["r"],
        p=params["p"],
        dklen=32,
        # OpenSSL's default maxmem rejects N=2**17; allow what we ask for.
        maxmem=256 * 1024 * 1024,
    )


def _check_passphrase(passphrase: str | None) -> str:
    if not passphrase or len(passphrase) < MIN_PASSPHRASE_LENGTH:
        raise EncryptedExportError(
            f"Export passphrase must be at least {MIN_PASSPHRASE_LENGTH} characters"
        )
    return passphrase


def encrypt_export_bytes(plaintext: bytes, passphrase: str) -> bytes:
    """Encrypt an export ZIP in memory (tests / small archives)."""
    import io

    out = io.BytesIO()
    _encrypt_stream(io.BytesIO(plaintext), out, passphrase)
    return out.getvalue()


def encrypt_export_file(source: Path, destination: Path, passphrase: str) -> None:
    """Encrypt ``source`` into ``destination`` frame by frame (no whole-file RAM)."""
    with source.open("rb") as src, destination.open("wb") as dst:
        _encrypt_stream(src, dst, passphrase)


def _encrypt_stream(src: Any, dst: Any, passphrase: str) -> None:
    passphrase = _check_passphrase(passphrase)
    salt = os.urandom(16)
    nonce_prefix = os.urandom(8)
    header = {
        "format": "lifelog-encrypted-export-v1",
        "cipher": "aes-256-gcm",
        "kdf": "scrypt",
        "scrypt": _SCRYPT,
        "salt": salt.hex(),
        "nonce_prefix": nonce_prefix.hex(),
        "chunk_size": _CHUNK,
    }
    header_bytes = json.dumps(header, sort_keys=True).encode()
    dst.write(MAGIC)
    dst.write(struct.pack(">I", len(header_bytes)))
    dst.write(header_bytes)
    aes = AESGCM(_derive_key(passphrase, salt, _SCRYPT))
    index = 0
    pending = src.read(_CHUNK)
    while True:
        following = src.read(_CHUNK)
        final = not following
        aad = header_bytes + struct.pack(">Q?", index, final)
        ciphertext = aes.encrypt(
            nonce_prefix + struct.pack(">I", index), pending, aad
        )
        dst.write(struct.pack(">I", len(ciphertext)))
        dst.write(ciphertext)
        index += 1
        if final:
            break
        pending = following


def decrypt_export_bytes(content: bytes, passphrase: str | None) -> bytes:
    """Decrypt a ``.llenc`` container; raise EncryptedExportError on any failure.

    Wrong passphrase, tampering, truncation and trailing garbage are
    indistinguishable by design (all are authentication failures).
    """
    if not is_encrypted_export(content):
        raise EncryptedExportError("Not an encrypted LifeLog export")
    if not passphrase:
        raise EncryptedExportError(
            "This export is passphrase-encrypted; supply the export passphrase"
        )
    try:
        offset = len(MAGIC)
        (header_len,) = struct.unpack(">I", content[offset:offset + 4])
        offset += 4
        if header_len > 64 * 1024:
            raise EncryptedExportError("Encrypted export header too large")
        header_bytes = content[offset:offset + header_len]
        offset += header_len
        header = json.loads(header_bytes)
        if header.get("format") != "lifelog-encrypted-export-v1" \
                or header.get("cipher") != "aes-256-gcm" \
                or header.get("kdf") != "scrypt":
            raise EncryptedExportError("Unsupported encrypted export format")
        params = {k: int(header["scrypt"][k]) for k in ("n", "r", "p")}
        if (
            params["n"] < 2**10 or params["n"] > _MAX_SCRYPT_N
            or params["n"] & (params["n"] - 1)
            or not 1 <= params["r"] <= 32
            or not 1 <= params["p"] <= 16
        ):
            raise EncryptedExportError("Encrypted export KDF parameters out of bounds")
        salt = bytes.fromhex(header["salt"])
        nonce_prefix = bytes.fromhex(header["nonce_prefix"])
        if not 8 <= len(salt) <= 64 or len(nonce_prefix) != 8:
            raise EncryptedExportError("Encrypted export header malformed")
    except EncryptedExportError:
        raise
    except Exception as exc:
        raise EncryptedExportError("Malformed encrypted export") from exc

    aes = AESGCM(_derive_key(passphrase, salt, params))
    plaintext = bytearray()
    index = 0
    while True:
        if offset + 4 > len(content):
            raise EncryptedExportError(
                "Encrypted export is truncated or the passphrase is wrong")
        (frame_len,) = struct.unpack(">I", content[offset:offset + 4])
        offset += 4
        if frame_len > _MAX_CHUNK + 16 or offset + frame_len > len(content):
            raise EncryptedExportError(
                "Encrypted export is truncated or the passphrase is wrong")
        ciphertext = content[offset:offset + frame_len]
        offset += frame_len
        # The final flag is authenticated; try final only when no bytes
        # remain, so a truncated stream can never pass as complete.
        final = offset == len(content)
        aad = header_bytes + struct.pack(">Q?", index, final)
        try:
            plaintext.extend(aes.decrypt(
                nonce_prefix + struct.pack(">I", index), ciphertext, aad))
        except InvalidTag as exc:
            raise EncryptedExportError(
                "Encrypted export could not be opened: wrong passphrase "
                "or corrupted archive") from exc
        index += 1
        if final:
            break
    return bytes(plaintext)
