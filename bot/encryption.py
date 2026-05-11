"""
Encryption layer for Trial Call Center Bot.

Provides:
- ``EncryptedString``: a SQLAlchemy ``TypeDecorator`` that transparently
  encrypts/decrypts string columns using ``cryptography.fernet.Fernet``.
- ``FileEncryption``: AES-256-GCM file encryption/decryption with a
  streaming async decryption helper for large recording files.

Keys are loaded from the application ``Config`` (environment variables
``ENCRYPTION_KEY`` and ``FILE_ENCRYPTION_KEY``).  If either key is
missing or invalid the application refuses to start.

Requirements: 17.1, 17.2, 17.3, 17.4, 17.5, 17.7
"""

from __future__ import annotations

import asyncio
import logging
import os
import struct
from typing import AsyncIterator, Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level key holders — populated by ``init_encryption``
# ---------------------------------------------------------------------------
_fernet: Optional[Fernet] = None
_file_key: Optional[bytes] = None

# AES-256-GCM constants
_GCM_NONCE_SIZE = 12  # 96-bit nonce recommended by NIST
_GCM_TAG_SIZE = 16  # 128-bit authentication tag (appended by AESGCM)
_STREAM_CHUNK_SIZE = 64 * 1024  # 64 KiB read chunks for streaming decryption


def init_encryption(encryption_key: str, file_encryption_key: str) -> None:
    """Initialise the encryption layer with the provided keys.

    Parameters
    ----------
    encryption_key:
        A URL-safe base64-encoded 32-byte Fernet key used for database
        field encryption.
    file_encryption_key:
        A hex-encoded 32-byte key (64 hex chars) used for AES-256-GCM
        file encryption.

    Raises
    ------
    ValueError
        If either key is empty, malformed, or the wrong length.
    """
    global _fernet, _file_key

    if not encryption_key:
        raise ValueError(
            "ENCRYPTION_KEY is missing or empty. "
            "The application cannot start without it."
        )
    if not file_encryption_key:
        raise ValueError(
            "FILE_ENCRYPTION_KEY is missing or empty. "
            "The application cannot start without it."
        )

    # Validate Fernet key
    try:
        _fernet = Fernet(encryption_key.encode())
    except Exception as exc:
        raise ValueError(
            f"ENCRYPTION_KEY is not a valid Fernet key: {exc}"
        ) from exc

    # Validate AES-256 key (expect 64 hex characters → 32 bytes)
    try:
        _file_key = bytes.fromhex(file_encryption_key)
    except ValueError as exc:
        raise ValueError(
            f"FILE_ENCRYPTION_KEY is not valid hex: {exc}"
        ) from exc

    if len(_file_key) != 32:
        raise ValueError(
            f"FILE_ENCRYPTION_KEY must be 32 bytes (64 hex chars), "
            f"got {len(_file_key)} bytes."
        )

    logger.info("Encryption layer initialised successfully.")


def _get_fernet() -> Fernet:
    """Return the module-level Fernet instance or raise."""
    if _fernet is None:
        raise RuntimeError(
            "Encryption not initialised. Call init_encryption() first."
        )
    return _fernet


def _get_file_key() -> bytes:
    """Return the module-level AES-256 file key or raise."""
    if _file_key is None:
        raise RuntimeError(
            "Encryption not initialised. Call init_encryption() first."
        )
    return _file_key


# ---------------------------------------------------------------------------
# SQLAlchemy TypeDecorator — transparent DB field encryption
# ---------------------------------------------------------------------------

class EncryptedString(TypeDecorator):
    """SQLAlchemy column type that encrypts values with Fernet on write
    and decrypts on read.

    Usage::

        class Agent(Base):
            phone_number = Column(EncryptedString(), nullable=True)

    The underlying database column stores a ``String`` (the Fernet
    ciphertext is URL-safe base64, so it fits in a VARCHAR/TEXT column).
    """

    impl = String
    cache_ok = True

    def process_bind_param(self, value: Optional[str], dialect) -> Optional[str]:
        """Encrypt *value* before it is bound to a SQL parameter."""
        if value is None:
            return None
        fernet = _get_fernet()
        return fernet.encrypt(value.encode("utf-8")).decode("utf-8")

    def process_result_value(self, value: Optional[str], dialect) -> Optional[str]:
        """Decrypt *value* when it is loaded from a result row."""
        if value is None:
            return None
        fernet = _get_fernet()
        try:
            return fernet.decrypt(value.encode("utf-8")).decode("utf-8")
        except InvalidToken:
            logger.error(
                "Failed to decrypt database field — possible key mismatch."
            )
            raise


# ---------------------------------------------------------------------------
# File encryption — AES-256-GCM
# ---------------------------------------------------------------------------

class FileEncryption:
    """AES-256-GCM file encryption and decryption.

    File format on disk::

        [12-byte nonce][ciphertext + 16-byte GCM tag]

    The nonce is generated randomly for each encryption operation and
    prepended to the output file.
    """

    @staticmethod
    async def encrypt_file(plaintext_path: str, encrypted_path: str) -> None:
        """Encrypt a file using AES-256-GCM and write the result.

        Parameters
        ----------
        plaintext_path:
            Path to the source (unencrypted) file.
        encrypted_path:
            Destination path for the encrypted output.

        The plaintext file is read entirely into memory, encrypted, and
        written out with a random nonce prepended.
        """
        key = _get_file_key()
        nonce = os.urandom(_GCM_NONCE_SIZE)
        aesgcm = AESGCM(key)

        def _encrypt() -> bytes:
            with open(plaintext_path, "rb") as f:
                plaintext = f.read()
            ciphertext = aesgcm.encrypt(nonce, plaintext, None)
            return nonce + ciphertext

        # Offload blocking I/O to the default executor
        encrypted_data = await asyncio.get_running_loop().run_in_executor(
            None, _encrypt
        )

        def _write() -> None:
            with open(encrypted_path, "wb") as f:
                f.write(encrypted_data)

        await asyncio.get_running_loop().run_in_executor(None, _write)

        logger.debug(
            "Encrypted file %s → %s (%d bytes).",
            plaintext_path,
            encrypted_path,
            len(encrypted_data),
        )

    @staticmethod
    async def decrypt_file(encrypted_path: str) -> bytes:
        """Decrypt an AES-256-GCM encrypted file and return the plaintext bytes.

        Parameters
        ----------
        encrypted_path:
            Path to the encrypted file (nonce + ciphertext).

        Returns
        -------
        bytes
            The decrypted plaintext content.
        """
        key = _get_file_key()
        aesgcm = AESGCM(key)

        def _decrypt() -> bytes:
            with open(encrypted_path, "rb") as f:
                data = f.read()
            nonce = data[:_GCM_NONCE_SIZE]
            ciphertext = data[_GCM_NONCE_SIZE:]
            return aesgcm.decrypt(nonce, ciphertext, None)

        plaintext = await asyncio.get_running_loop().run_in_executor(
            None, _decrypt
        )

        logger.debug(
            "Decrypted file %s (%d bytes plaintext).",
            encrypted_path,
            len(plaintext),
        )
        return plaintext

    @staticmethod
    async def decrypt_file_stream(
        encrypted_path: str,
        chunk_size: int = _STREAM_CHUNK_SIZE,
    ) -> AsyncIterator[bytes]:
        """Async generator that decrypts a file and yields plaintext in chunks.

        Because AES-256-GCM requires the full ciphertext for tag
        verification, the file is decrypted in one pass and then the
        resulting plaintext is yielded in *chunk_size* pieces.  This
        keeps memory pressure manageable for the *consumer* (e.g. a
        Telegram file upload) while still providing authenticated
        decryption.

        Parameters
        ----------
        encrypted_path:
            Path to the encrypted file.
        chunk_size:
            Size of each yielded plaintext chunk in bytes.
            Defaults to 64 KiB.

        Yields
        ------
        bytes
            Successive chunks of the decrypted plaintext.
        """
        plaintext = await FileEncryption.decrypt_file(encrypted_path)

        offset = 0
        while offset < len(plaintext):
            end = offset + chunk_size
            yield plaintext[offset:end]
            offset = end
            # Yield control back to the event loop between chunks
            await asyncio.sleep(0)
