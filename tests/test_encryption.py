"""Unit tests for bot.encryption module.

Covers:
- init_encryption key validation and startup errors
- EncryptedString TypeDecorator encrypt/decrypt round-trip
- FileEncryption encrypt_file / decrypt_file round-trip
- decrypt_file_stream chunked async decryption
- Error handling for missing/invalid keys

Requirements: 17.1, 17.2, 17.3, 17.4, 17.5, 17.7
"""

import os
import asyncio
import tempfile

import pytest
from cryptography.fernet import Fernet

from bot.encryption import (
    EncryptedString,
    FileEncryption,
    init_encryption,
    _get_fernet,
    _get_file_key,
)
import bot.encryption as encryption_module


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

# Generate valid test keys
_FERNET_KEY = Fernet.generate_key().decode()
_FILE_KEY_BYTES = os.urandom(32)
_FILE_KEY_HEX = _FILE_KEY_BYTES.hex()


@pytest.fixture(autouse=True)
def _reset_encryption_state():
    """Reset module-level encryption state before and after each test."""
    encryption_module._fernet = None
    encryption_module._file_key = None
    yield
    encryption_module._fernet = None
    encryption_module._file_key = None


@pytest.fixture
def initialized():
    """Initialise encryption with valid keys for tests that need it."""
    init_encryption(_FERNET_KEY, _FILE_KEY_HEX)


# ---------------------------------------------------------------------------
# init_encryption tests
# ---------------------------------------------------------------------------

class TestInitEncryption:
    """Tests for init_encryption key validation."""

    def test_valid_keys_initialise_successfully(self):
        init_encryption(_FERNET_KEY, _FILE_KEY_HEX)
        assert _get_fernet() is not None
        assert _get_file_key() is not None

    def test_raises_when_encryption_key_empty(self):
        with pytest.raises(ValueError, match="ENCRYPTION_KEY"):
            init_encryption("", _FILE_KEY_HEX)

    def test_raises_when_file_encryption_key_empty(self):
        with pytest.raises(ValueError, match="FILE_ENCRYPTION_KEY"):
            init_encryption(_FERNET_KEY, "")

    def test_raises_when_encryption_key_invalid_fernet(self):
        with pytest.raises(ValueError, match="not a valid Fernet key"):
            init_encryption("not-a-valid-key", _FILE_KEY_HEX)

    def test_raises_when_file_key_not_hex(self):
        with pytest.raises(ValueError, match="not valid hex"):
            init_encryption(_FERNET_KEY, "zzzz-not-hex")

    def test_raises_when_file_key_wrong_length(self):
        short_key = os.urandom(16).hex()  # 16 bytes instead of 32
        with pytest.raises(ValueError, match="must be 32 bytes"):
            init_encryption(_FERNET_KEY, short_key)

    def test_get_fernet_raises_before_init(self):
        with pytest.raises(RuntimeError, match="not initialised"):
            _get_fernet()

    def test_get_file_key_raises_before_init(self):
        with pytest.raises(RuntimeError, match="not initialised"):
            _get_file_key()


# ---------------------------------------------------------------------------
# EncryptedString TypeDecorator tests
# ---------------------------------------------------------------------------

class TestEncryptedString:
    """Tests for the EncryptedString SQLAlchemy TypeDecorator."""

    def test_round_trip(self, initialized):
        td = EncryptedString()
        original = "Hello, World! +1-555-0123"
        encrypted = td.process_bind_param(original, dialect=None)
        assert encrypted is not None
        assert encrypted != original  # must be different from plaintext
        decrypted = td.process_result_value(encrypted, dialect=None)
        assert decrypted == original

    def test_none_passthrough_bind(self, initialized):
        td = EncryptedString()
        assert td.process_bind_param(None, dialect=None) is None

    def test_none_passthrough_result(self, initialized):
        td = EncryptedString()
        assert td.process_result_value(None, dialect=None) is None

    def test_empty_string_round_trip(self, initialized):
        td = EncryptedString()
        encrypted = td.process_bind_param("", dialect=None)
        decrypted = td.process_result_value(encrypted, dialect=None)
        assert decrypted == ""

    def test_unicode_round_trip(self, initialized):
        td = EncryptedString()
        original = "Привет мир 🌍"
        encrypted = td.process_bind_param(original, dialect=None)
        decrypted = td.process_result_value(encrypted, dialect=None)
        assert decrypted == original

    def test_raises_without_init(self):
        td = EncryptedString()
        with pytest.raises(RuntimeError, match="not initialised"):
            td.process_bind_param("test", dialect=None)


# ---------------------------------------------------------------------------
# FileEncryption tests
# ---------------------------------------------------------------------------

class TestFileEncryption:
    """Tests for AES-256-GCM file encryption/decryption."""

    @pytest.mark.asyncio
    async def test_encrypt_decrypt_round_trip(self, initialized):
        original_data = b"This is a test recording file content." * 100

        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as src:
            src.write(original_data)
            src_path = src.name

        enc_path = src_path + ".enc"

        try:
            await FileEncryption.encrypt_file(src_path, enc_path)

            # Encrypted file should exist and differ from original
            assert os.path.exists(enc_path)
            with open(enc_path, "rb") as f:
                enc_data = f.read()
            assert enc_data != original_data

            # Decrypt and verify
            decrypted = await FileEncryption.decrypt_file(enc_path)
            assert decrypted == original_data
        finally:
            os.unlink(src_path)
            if os.path.exists(enc_path):
                os.unlink(enc_path)

    @pytest.mark.asyncio
    async def test_decrypt_file_stream(self, initialized):
        original_data = b"A" * 200_000  # ~200 KB

        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as src:
            src.write(original_data)
            src_path = src.name

        enc_path = src_path + ".enc"

        try:
            await FileEncryption.encrypt_file(src_path, enc_path)

            # Stream decrypt and reassemble
            chunks = []
            async for chunk in FileEncryption.decrypt_file_stream(
                enc_path, chunk_size=32 * 1024
            ):
                chunks.append(chunk)

            reassembled = b"".join(chunks)
            assert reassembled == original_data
            # Should have multiple chunks
            assert len(chunks) > 1
        finally:
            os.unlink(src_path)
            if os.path.exists(enc_path):
                os.unlink(enc_path)

    @pytest.mark.asyncio
    async def test_empty_file_round_trip(self, initialized):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as src:
            src_path = src.name
            # Write nothing — empty file

        enc_path = src_path + ".enc"

        try:
            await FileEncryption.encrypt_file(src_path, enc_path)
            decrypted = await FileEncryption.decrypt_file(enc_path)
            assert decrypted == b""
        finally:
            os.unlink(src_path)
            if os.path.exists(enc_path):
                os.unlink(enc_path)

    @pytest.mark.asyncio
    async def test_tampered_file_raises(self, initialized):
        original_data = b"Sensitive recording data"

        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as src:
            src.write(original_data)
            src_path = src.name

        enc_path = src_path + ".enc"

        try:
            await FileEncryption.encrypt_file(src_path, enc_path)

            # Tamper with the encrypted file
            with open(enc_path, "r+b") as f:
                f.seek(20)
                f.write(b"\xff\xff\xff\xff")

            with pytest.raises(Exception):
                await FileEncryption.decrypt_file(enc_path)
        finally:
            os.unlink(src_path)
            if os.path.exists(enc_path):
                os.unlink(enc_path)
