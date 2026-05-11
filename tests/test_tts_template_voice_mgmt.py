"""Unit tests for TTSScriptBuilder template and voice management methods.

Tests cover:
- get_available_voices returns correct voice dicts per backend
- get_templates returns builtin + custom templates from DB
- render_template substitutes placeholders correctly
- render_template raises ValueError for unknown template_id
- save_custom_template persists to DB and returns ScriptTemplate

Requirements: 12.1, 12.2, 13.1, 13.2, 13.3, 13.4
"""

import json

import pytest
import pytest_asyncio
from sqlalchemy import select

from bot.database import init_db, get_session, dispose
from bot.models import TTSCustomTemplate
from bot.tts.script_builder import (
    BUILTIN_TEMPLATES,
    TTSBackend,
    TTSScriptBuilder,
    ScriptTemplate,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture(autouse=True)
async def _setup_db():
    """Initialise an in-memory SQLite database before each test."""
    await init_db("sqlite+aiosqlite:///:memory:")
    yield
    await dispose()


@pytest.fixture
def tmp_dirs(tmp_path):
    """Create temporary store and sounds directories."""
    store = tmp_path / "tts_store"
    sounds = tmp_path / "asterisk_sounds"
    store.mkdir()
    sounds.mkdir()
    return str(store), str(sounds)


@pytest.fixture
def builder(tmp_dirs):
    """Create a TTSScriptBuilder with temporary directories."""
    store_path, sounds_path = tmp_dirs
    return TTSScriptBuilder(
        store_path=store_path,
        asterisk_sounds_path=sounds_path,
        default_backend=TTSBackend.PIPER,
    )


# ---------------------------------------------------------------------------
# get_available_voices
# ---------------------------------------------------------------------------

class TestGetAvailableVoices:
    """Tests for get_available_voices method."""

    def test_piper_voices(self, builder):
        """get_available_voices should return at least 3 piper voices."""
        voices = builder.get_available_voices(TTSBackend.PIPER)
        assert len(voices) >= 3
        for v in voices:
            assert "voice_id" in v
            assert "name" in v
            assert "language" in v

    def test_piper_contains_expected_voices(self, builder):
        """Piper voices should include lessac, amy, and thorsten."""
        voices = builder.get_available_voices(TTSBackend.PIPER)
        voice_ids = [v["voice_id"] for v in voices]
        assert "en_US-lessac-medium" in voice_ids
        assert "en_US-amy-medium" in voice_ids
        assert "de_DE-thorsten-medium" in voice_ids

    def test_google_voices(self, builder):
        """get_available_voices should return at least 3 Google voices."""
        voices = builder.get_available_voices(TTSBackend.GOOGLE)
        assert len(voices) >= 3
        for v in voices:
            assert "voice_id" in v
            assert "name" in v
            assert "language" in v

    def test_google_contains_expected_voices(self, builder):
        """Google voices should include Standard-A, Standard-B, and es-ES."""
        voices = builder.get_available_voices(TTSBackend.GOOGLE)
        voice_ids = [v["voice_id"] for v in voices]
        assert "en-US-Standard-A" in voice_ids
        assert "en-US-Standard-B" in voice_ids
        assert "es-ES-Standard-A" in voice_ids

    def test_polly_voices(self, builder):
        """get_available_voices should return at least 3 Polly voices."""
        voices = builder.get_available_voices(TTSBackend.POLLY)
        assert len(voices) >= 3
        for v in voices:
            assert "voice_id" in v
            assert "name" in v
            assert "language" in v

    def test_polly_contains_expected_voices(self, builder):
        """Polly voices should include Joanna, Matthew, and Lupe."""
        voices = builder.get_available_voices(TTSBackend.POLLY)
        voice_ids = [v["voice_id"] for v in voices]
        assert "Joanna" in voice_ids
        assert "Matthew" in voice_ids
        assert "Lupe" in voice_ids


# ---------------------------------------------------------------------------
# get_templates
# ---------------------------------------------------------------------------

class TestGetTemplates:
    """Tests for get_templates method."""

    @pytest.mark.asyncio
    async def test_returns_builtin_templates(self, builder):
        """get_templates should include all builtin templates."""
        templates = await builder.get_templates()
        builtin_ids = {t.template_id for t in BUILTIN_TEMPLATES}
        returned_ids = {t.template_id for t in templates}
        assert builtin_ids.issubset(returned_ids)

    @pytest.mark.asyncio
    async def test_includes_custom_templates_from_db(self, builder):
        """get_templates should include custom templates saved to DB."""
        # Insert a custom template directly into the DB
        async with get_session() as session:
            record = TTSCustomTemplate(
                template_id="custom-test-001",
                name="Test Template",
                text="Hello [name], welcome to [company].",
                category="greeting",
                placeholders_json=json.dumps(["name", "company"]),
                created_by=12345,
            )
            session.add(record)
            await session.commit()

        templates = await builder.get_templates()
        custom = [t for t in templates if t.template_id == "custom-test-001"]
        assert len(custom) == 1
        assert custom[0].name == "Test Template"
        assert custom[0].placeholders == ["name", "company"]

    @pytest.mark.asyncio
    async def test_handles_empty_placeholders_json(self, builder):
        """get_templates should handle None placeholders_json gracefully."""
        async with get_session() as session:
            record = TTSCustomTemplate(
                template_id="custom-no-placeholders",
                name="No Placeholders",
                text="Static text with no variables.",
                category="announcement",
                placeholders_json=None,
                created_by=12345,
            )
            session.add(record)
            await session.commit()

        templates = await builder.get_templates()
        custom = [t for t in templates if t.template_id == "custom-no-placeholders"]
        assert len(custom) == 1
        assert custom[0].placeholders == []


# ---------------------------------------------------------------------------
# render_template
# ---------------------------------------------------------------------------

class TestRenderTemplate:
    """Tests for render_template method."""

    @pytest.mark.asyncio
    async def test_render_builtin_template(self, builder):
        """render_template should substitute placeholders in a builtin template."""
        rendered = await builder.render_template(
            "builtin-greeting-transfer",
            {"company_name": "Acme Corp", "agent_name": "Alice"},
        )
        assert "Acme Corp" in rendered
        assert "Alice" in rendered
        assert "[company_name]" not in rendered
        assert "[agent_name]" not in rendered

    @pytest.mark.asyncio
    async def test_render_custom_template(self, builder):
        """render_template should work with custom templates from DB."""
        await builder.save_custom_template(
            name="Custom Greeting",
            text="Hi [customer], your order [order_id] is ready.",
            category="notification",
            created_by=99999,
        )

        templates = await builder.get_templates()
        custom = [t for t in templates if t.name == "Custom Greeting"]
        assert len(custom) == 1

        rendered = await builder.render_template(
            custom[0].template_id,
            {"customer": "Bob", "order_id": "12345"},
        )
        assert "Bob" in rendered
        assert "12345" in rendered
        assert "[customer]" not in rendered

    @pytest.mark.asyncio
    async def test_render_raises_for_unknown_template(self, builder):
        """render_template should raise ValueError for unknown template_id."""
        with pytest.raises(ValueError, match="Template not found"):
            await builder.render_template("nonexistent-template", {})

    @pytest.mark.asyncio
    async def test_render_partial_substitution(self, builder):
        """render_template should leave unmatched placeholders as-is."""
        rendered = await builder.render_template(
            "builtin-greeting-transfer",
            {"company_name": "Acme Corp"},
        )
        assert "Acme Corp" in rendered
        # agent_name was not provided, so the placeholder remains
        assert "[agent_name]" in rendered


# ---------------------------------------------------------------------------
# save_custom_template
# ---------------------------------------------------------------------------

class TestSaveCustomTemplate:
    """Tests for save_custom_template method."""

    @pytest.mark.asyncio
    async def test_returns_script_template(self, builder):
        """save_custom_template should return a ScriptTemplate dataclass."""
        result = await builder.save_custom_template(
            name="My Template",
            text="Hello [name]!",
            category="greeting",
            created_by=12345,
        )
        assert isinstance(result, ScriptTemplate)
        assert result.name == "My Template"
        assert result.text == "Hello [name]!"
        assert result.category == "greeting"
        assert result.template_id.startswith("custom-")

    @pytest.mark.asyncio
    async def test_extracts_placeholders(self, builder):
        """save_custom_template should extract placeholders from text."""
        result = await builder.save_custom_template(
            name="Multi Placeholder",
            text="Dear [name], your [item] from [company] is ready.",
            category="notification",
            created_by=12345,
        )
        assert result.placeholders == ["name", "item", "company"]

    @pytest.mark.asyncio
    async def test_deduplicates_placeholders(self, builder):
        """save_custom_template should deduplicate repeated placeholders."""
        result = await builder.save_custom_template(
            name="Repeated",
            text="[name] said hello to [name] at [place].",
            category="test",
            created_by=12345,
        )
        assert result.placeholders == ["name", "place"]

    @pytest.mark.asyncio
    async def test_persists_to_database(self, builder):
        """save_custom_template should persist the record in the database."""
        result = await builder.save_custom_template(
            name="DB Test",
            text="Hello [world]!",
            category="test",
            created_by=99999,
        )

        async with get_session() as session:
            db_result = await session.execute(
                select(TTSCustomTemplate).where(
                    TTSCustomTemplate.template_id == result.template_id
                )
            )
            record = db_result.scalar_one_or_none()
            assert record is not None
            assert record.name == "DB Test"
            assert record.created_by == 99999
            assert json.loads(record.placeholders_json) == ["world"]

    @pytest.mark.asyncio
    async def test_no_placeholders(self, builder):
        """save_custom_template should handle text with no placeholders."""
        result = await builder.save_custom_template(
            name="Static",
            text="This is a static message with no variables.",
            category="announcement",
            created_by=12345,
        )
        assert result.placeholders == []
