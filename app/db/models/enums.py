from __future__ import annotations

from enum import Enum

from sqlalchemy import Enum as SAEnum


class StrEnum(str, Enum):
    def __str__(self) -> str:
        return self.value


class VerificationStatus(StrEnum):
    VERIFIED = "verified"
    ESTIMATED = "estimated"
    INFERRED = "inferred"
    UNKNOWN = "unknown"
    SIMULATED = "simulated"


class ExtractionMethod(StrEnum):
    MANUAL = "manual"
    WEBSITE_IMPRINT = "website_imprint"
    WEBSITE_CAREERS = "website_careers"
    WEBSITE_PRESS = "website_press"
    REGISTER_PUBLIC = "register_public"
    DIRECTORY_PUBLIC = "directory_public"
    INBOUND_FORM = "inbound_form"
    AI_EXTRACTION = "ai_extraction"
    SIMULATION = "simulation"


class ConfidenceLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class CanteenStatus(StrEnum):
    UNKNOWN = "unknown"
    IN_HOUSE = "in_house"
    EXTERNAL_PROVIDER = "external_provider"
    NONE = "none"


class PipelineStage(StrEnum):
    DISCOVERED = "discovered"
    ENRICHED = "enriched"
    ICP_MATCHED = "icp_matched"
    OUTREACH_READY = "outreach_ready"
    INTERESTED = "interested"
    QUALIFIED = "qualified"
    DISQUALIFIED = "disqualified"


class DecisionMakerRelevance(StrEnum):
    PURCHASING_DECISION_MAKER = "purchasing_decision_maker"
    EXECUTIVE_NOT_VERIFIED_BUYER = "executive_not_verified_buyer"
    INFLUENCER = "influencer"
    OPERATIONAL_CONTACT = "operational_contact"
    UNKNOWN = "unknown"


class ScoreTier(StrEnum):
    HOT = "hot"
    WARM = "warm"
    COLD = "cold"


class CampaignStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"


class OutreachSequenceStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class OutreachMessageStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    SCHEDULED = "scheduled"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"


class VoiceSessionStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class VoiceCallOutcome(StrEnum):
    PENDING = "pending"
    INTERESTED = "interested"
    NOT_INTERESTED = "not_interested"
    CALLBACK_REQUESTED = "callback_requested"
    NO_ANSWER = "no_answer"
    VOICEMAIL = "voicemail"
    FAILED = "failed"


class CreativeBriefStatus(StrEnum):
    DRAFT = "draft"
    READY = "ready"
    APPROVED = "approved"
    ARCHIVED = "archived"


class CreativeAssetStatus(StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    ARCHIVED = "archived"


class InboundLeadStatus(StrEnum):
    NEW = "new"
    REVIEWING = "reviewing"
    QUALIFIED = "qualified"
    DISQUALIFIED = "disqualified"
    ARCHIVED = "archived"


class CrmStatus(StrEnum):
    NEW_ENQUIRY = "new_enquiry"
    CONTACTED = "contacted"
    CALLBACK = "callback"
    INTERESTED = "interested"
    APPOINTMENT_BOOKED = "appointment_booked"
    NOT_INTERESTED = "not_interested"


class AppointmentType(StrEnum):
    DEMO = "demo"
    TASTING = "tasting"


class FollowUpTaskStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class AutomationRunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


def string_enum(enum_cls: type[Enum], *, name: str | None = None, length: int = 40) -> SAEnum:
    return SAEnum(
        enum_cls,
        name=name or f"{enum_cls.__name__.lower()}",
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
        length=length,
    )
