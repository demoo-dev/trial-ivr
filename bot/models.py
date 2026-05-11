"""
SQLAlchemy ORM models for Trial Call Center Bot.

All models inherit from the async ``Base`` defined in ``database.py``.
Sensitive fields (phone numbers, caller IDs) use the ``EncryptedString``
type decorator for transparent AES encryption at rest.

Requirements: 1.1, 2.1, 7.3, 8.1, 8.4, 14.1, 15.3, 17.1
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.sql import func

from .database import Base
from .encryption import EncryptedString


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------

class Agent(Base):
    """Agent model for storing user information.

    Requirements: 1.1, 2.1, 17.1
    """

    __tablename__ = "agents"

    id = Column(Integer, primary_key=True, index=True)
    telegram_id = Column(BigInteger, unique=True, index=True, nullable=False)
    username = Column(String, index=True)
    phone_number = Column(EncryptedString())
    route = Column(String)  # M, R, or B
    caller_id = Column(EncryptedString())  # Optional custom caller ID number
    caller_id_name = Column(String, nullable=True)  # Display name for CID (e.g. "Chase Bank ATM")
    is_authorized = Column(Boolean, default=False)
    default_hold_music = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    last_active_at = Column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<Agent(telegram_id={self.telegram_id}, username={self.username})>"


# ---------------------------------------------------------------------------
# CallerIDHistory
# ---------------------------------------------------------------------------

class CallerIDHistory(Base):
    """Tracks changes to an agent's caller ID over time.

    Requirements: 17.1
    """

    __tablename__ = "caller_id_history"

    id = Column(Integer, primary_key=True)
    agent_id = Column(Integer, ForeignKey("agents.id"))
    old_caller_id = Column(EncryptedString())
    new_caller_id = Column(EncryptedString())
    changed_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return (
            f"<CallerIDHistory(agent_id={self.agent_id}, "
            f"new_caller_id={self.new_caller_id})>"
        )


# ---------------------------------------------------------------------------
# CallDetailRecord
# ---------------------------------------------------------------------------

class CallDetailRecord(Base):
    """Persisted record of a completed call for reporting and auditing.

    Requirements: 8.1, 8.4, 14.1
    """

    __tablename__ = "call_detail_records"

    id = Column(Integer, primary_key=True)
    call_id = Column(String, unique=True, nullable=False, index=True)
    agent_telegram_id = Column(
        BigInteger,
        ForeignKey("agents.telegram_id"),
        nullable=False,
        index=True,
    )
    target_number = Column(EncryptedString())
    trunk_used = Column(String)
    caller_id_used = Column(EncryptedString())
    call_start = Column(DateTime(timezone=True))
    call_end = Column(DateTime(timezone=True))
    duration_seconds = Column(Integer)
    disposition = Column(String)  # answered, no-answer, busy, failed, transferred

    # Advanced telephony columns (Requirements: 20.1, 20.2, 20.3, 3.2)
    call_type = Column(String, default="direct")  # "direct", "campaign", "ivr_bridge"
    transfer_type = Column(String, nullable=True)  # "warm", "blind"
    transfer_destination_telegram_id = Column(BigInteger, nullable=True)
    transfer_timestamp = Column(DateTime(timezone=True), nullable=True)
    three_party_duration_seconds = Column(Integer, nullable=True)
    conference_participants_json = Column(String, nullable=True)  # JSON array of {telegram_id, joined_at}

    def __repr__(self) -> str:
        return (
            f"<CallDetailRecord(call_id={self.call_id}, "
            f"disposition={self.disposition})>"
        )


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

class Recording(Base):
    """Metadata for an encrypted call recording stored on disk.

    Requirements: 15.3
    """

    __tablename__ = "recordings"

    id = Column(Integer, primary_key=True)
    recording_id = Column(String, unique=True, nullable=False, index=True)
    call_id = Column(
        String,
        ForeignKey("call_detail_records.call_id"),
        nullable=False,
        index=True,
    )
    agent_telegram_id = Column(BigInteger, index=True)
    target_number = Column(EncryptedString())
    file_path = Column(String, nullable=False)
    duration_seconds = Column(Integer)
    file_size_bytes = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return (
            f"<Recording(recording_id={self.recording_id}, "
            f"call_id={self.call_id})>"
        )


# ---------------------------------------------------------------------------
# Campaign
# ---------------------------------------------------------------------------

class Campaign(Base):
    """A Press-1 auto-dialer campaign.

    Requirements: 7.3
    """

    __tablename__ = "campaigns"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    status = Column(String, default="idle")  # idle, running, paused, stopped, completed
    trunk = Column(String)
    caller_id = Column(EncryptedString())
    ivr_prompt_file = Column(String)
    created_by = Column(BigInteger)  # Super_Admin telegram_id
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Advanced telephony columns (Requirements: 24.1, 24.2, 24.7, 17.1, 17.5, 16.4, 23.8, 26.2)
    assigned_agent_telegram_id = Column(BigInteger, nullable=True, index=True)
    ivr_config_id = Column(String, ForeignKey("ivr_bridge_configs.config_id"), nullable=True)
    callback_message = Column(String, nullable=True)
    max_concurrent = Column(Integer, default=10)
    calls_per_second = Column(Integer, default=5)
    lead_batch_size = Column(Integer, default=500)
    whisper_template_id = Column(String, ForeignKey("whisper_templates.template_id"), nullable=True)

    def __repr__(self) -> str:
        return f"<Campaign(id={self.id}, name={self.name}, status={self.status})>"


# ---------------------------------------------------------------------------
# Lead
# ---------------------------------------------------------------------------

class Lead(Base):
    """A phone number entry within a dialing campaign.

    Requirements: 7.3, 24.3, 17.4
    """

    __tablename__ = "leads"
    __table_args__ = (
        Index("ix_leads_campaign_status", "campaign_id", "status"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(
        Integer,
        ForeignKey("campaigns.id"),
        nullable=False,
        index=True,
    )
    phone_number = Column(EncryptedString())
    name = Column(String, nullable=True)
    custom_data = Column(String, nullable=True)  # JSON dict of extra CSV columns for TTS placeholders
    status = Column(String, default="pending")  # pending, dialed, answered, no-response, failed, completed, callback_requested, callback_dialed
    disposition = Column(String, nullable=True)
    dialed_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    callback_requested_at = Column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<Lead(id={self.id}, campaign_id={self.campaign_id}, status={self.status})>"


# ---------------------------------------------------------------------------
# TrunkFailoverConfig
# ---------------------------------------------------------------------------

class TrunkFailoverConfig(Base):
    """Stores the ordered failover chain for a primary trunk.

    Requirements: 17.1
    """

    __tablename__ = "trunk_failover_configs"

    id = Column(Integer, primary_key=True)
    primary_trunk = Column(String, unique=True, nullable=False)
    backup_trunks_json = Column(String)  # JSON array of backup trunk names
    configured_by = Column(BigInteger)  # Super_Admin telegram_id
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    def __repr__(self) -> str:
        return (
            f"<TrunkFailoverConfig(primary_trunk={self.primary_trunk})>"
        )


# ---------------------------------------------------------------------------
# IVRMenu
# ---------------------------------------------------------------------------

class IVRMenu(Base):
    """Persisted IVR menu definition with JSON-serialised steps.

    Requirements: 17.1
    """

    __tablename__ = "ivr_menus"

    id = Column(Integer, primary_key=True)
    menu_id = Column(String, unique=True, nullable=False, index=True)
    name = Column(String, nullable=False)
    steps_json = Column(String)  # JSON serialisation of List[IVRMenuStep]
    created_by = Column(BigInteger)  # Super_Admin telegram_id
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return f"<IVRMenu(menu_id={self.menu_id}, name={self.name})>"


# ---------------------------------------------------------------------------
# IVRBridgeConfigModel
# ---------------------------------------------------------------------------

class IVRBridgeConfigModel(Base):
    """Persisted IVR bridge configuration for reuse across calls.

    Requirements: 2.4
    """

    __tablename__ = "ivr_bridge_configs"

    id = Column(Integer, primary_key=True)
    config_id = Column(String, unique=True, nullable=False, index=True)
    name = Column(String, nullable=False)
    audio_prompt_uri = Column(String, nullable=False)  # ARI media URI
    bridge_digit = Column(String, default="1")
    additional_mappings_json = Column(String, nullable=True)  # JSON dict
    timeout_seconds = Column(Integer, default=10)
    max_retries = Column(Integer, default=3)
    input_type = Column(String, default="dtmf")  # Future: "asr"
    whisper_template_id = Column(String, nullable=True)
    created_by = Column(BigInteger)  # Agent telegram_id
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return (
            f"<IVRBridgeConfigModel(config_id={self.config_id}, "
            f"name={self.name})>"
        )


# ---------------------------------------------------------------------------
# PatchAuditRecord
# ---------------------------------------------------------------------------

class PatchAuditRecord(Base):
    """Audit trail for call patching activity.

    Requirements: 19.1
    """

    __tablename__ = "patch_audit_records"

    id = Column(Integer, primary_key=True)
    session_id = Column(String, unique=True, nullable=False, index=True)
    patcher_telegram_id = Column(BigInteger, nullable=False, index=True)
    target_call_id = Column(String, nullable=False, index=True)
    mode = Column(String, nullable=False)  # "listen_only" or "full_participation"
    joined_at = Column(DateTime(timezone=True), nullable=False)
    mode_changes_json = Column(String, nullable=True)  # JSON array of {mode, timestamp}
    left_at = Column(DateTime(timezone=True), nullable=True)
    leave_reason = Column(String, nullable=True)  # "voluntary", "call_ended", "error"

    def __repr__(self) -> str:
        return (
            f"<PatchAuditRecord(session_id={self.session_id}, "
            f"patcher_telegram_id={self.patcher_telegram_id})>"
        )


# ---------------------------------------------------------------------------
# TTSAudioFile
# ---------------------------------------------------------------------------

class TTSAudioFile(Base):
    """Metadata for a TTS-generated audio file.

    Requirements: 21.1, 21.2
    """

    __tablename__ = "tts_audio_files"

    id = Column(Integer, primary_key=True)
    audio_id = Column(String, unique=True, nullable=False, index=True)
    text_content = Column(String, nullable=False)
    voice = Column(String, nullable=False)
    language = Column(String, nullable=False)
    backend = Column(String, nullable=False)  # "google", "polly", "piper"
    file_path = Column(String, nullable=False)
    ari_media_uri = Column(String, nullable=True)  # Set after deployment
    duration_seconds = Column(Integer, nullable=True)
    file_size_bytes = Column(BigInteger, nullable=True)
    usage_count = Column(Integer, default=0)  # IVR configs referencing this file
    deployment_status = Column(String, default="generated")  # "generated", "deployed", "deleted"
    created_by = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return (
            f"<TTSAudioFile(audio_id={self.audio_id}, "
            f"deployment_status={self.deployment_status})>"
        )


# ---------------------------------------------------------------------------
# TTSCustomTemplate
# ---------------------------------------------------------------------------

class TTSCustomTemplate(Base):
    """User-created TTS script template.

    Requirements: 13.4
    """

    __tablename__ = "tts_custom_templates"

    id = Column(Integer, primary_key=True)
    template_id = Column(String, unique=True, nullable=False, index=True)
    name = Column(String, nullable=False)
    text = Column(String, nullable=False)
    category = Column(String, nullable=False)
    placeholders_json = Column(String, nullable=True)  # JSON array of placeholder names
    created_by = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return (
            f"<TTSCustomTemplate(template_id={self.template_id}, "
            f"name={self.name})>"
        )


# ---------------------------------------------------------------------------
# WhisperTemplate
# ---------------------------------------------------------------------------

class WhisperTemplate(Base):
    """Configurable whisper prompt template per campaign.

    Requirements: 23.8
    """

    __tablename__ = "whisper_templates"

    id = Column(Integer, primary_key=True)
    template_id = Column(String, unique=True, nullable=False, index=True)
    name = Column(String, nullable=False)
    text_template = Column(String, nullable=False)  # Contains {campaign_name}, {caller_number}, etc.
    campaign_id = Column(Integer, ForeignKey("campaigns.id"), nullable=True)
    created_by = Column(BigInteger)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self) -> str:
        return (
            f"<WhisperTemplate(template_id={self.template_id}, "
            f"name={self.name})>"
        )
