"""ORM models for Bella&Bona Growth OS."""

from app.db.models.campaign import Campaign
from app.db.models.company import (
    Company,
    CompanyLocation,
    DecisionMaker,
    company_dedupe_key,
    decision_maker_dedupe_key,
    location_dedupe_key,
    normalize_company_name,
)
from app.db.models.creative import CreativeAsset, CreativeBrief
from app.db.models.crm import CrmActivity, FollowUpTask
from app.db.models.discovery import DiscoveryEvent, DiscoveryRun, DiscoveryRunCompany, HttpCacheEntry, SearchCity  # noqa: F401
from app.db.models.enums import (
    AppointmentType,
    ApprovalStatus,
    AutomationRunStatus,
    CampaignStatus,
    CanteenStatus,
    ConfidenceLevel,
    CreativeAssetStatus,
    CreativeBriefStatus,
    CrmStatus,
    DecisionMakerRelevance,
    ExtractionMethod,
    FollowUpTaskStatus,
    InboundLeadStatus,
    OutreachMessageStatus,
    OutreachSequenceStatus,
    PipelineStage,
    ScoreTier,
    VerificationStatus,
    VoiceCallOutcome,
    VoiceSessionStatus,
)
from app.db.models.evidence import BuyingSignal, ResearchEvidence
from app.db.models.inbound import InboundLead
from app.db.models.ops import AutomationRun, CostRecord
from app.db.models.outreach import HumanApproval, OutreachMessage, OutreachSequence
from app.db.models.scoring import LeadScore
from app.db.models.voice import VoiceCallSession

ENTITY_MODELS = (
    Campaign,
    Company,
    CompanyLocation,
    DecisionMaker,
    ResearchEvidence,
    BuyingSignal,
    LeadScore,
    OutreachSequence,
    OutreachMessage,
    HumanApproval,
    CrmActivity,
    FollowUpTask,
    VoiceCallSession,
    CreativeBrief,
    CreativeAsset,
    InboundLead,
    CostRecord,
    AutomationRun,
)

__all__ = [
    "AppointmentType",
    "ApprovalStatus",
    "AutomationRun",
    "AutomationRunStatus",
    "BuyingSignal",
    "Campaign",
    "CampaignStatus",
    "CanteenStatus",
    "Company",
    "CompanyLocation",
    "ConfidenceLevel",
    "CostRecord",
    "CreativeAsset",
    "CreativeAssetStatus",
    "CreativeBrief",
    "CreativeBriefStatus",
    "CrmActivity",
    "CrmStatus",
    "DecisionMaker",
    "DecisionMakerRelevance",
    "ENTITY_MODELS",
    "ExtractionMethod",
    "FollowUpTask",
    "FollowUpTaskStatus",
    "HumanApproval",
    "InboundLead",
    "InboundLeadStatus",
    "LeadScore",
    "OutreachMessage",
    "OutreachMessageStatus",
    "OutreachSequence",
    "OutreachSequenceStatus",
    "PipelineStage",
    "ResearchEvidence",
    "ScoreTier",
    "VerificationStatus",
    "VoiceCallOutcome",
    "VoiceCallSession",
    "VoiceSessionStatus",
    "company_dedupe_key",
    "decision_maker_dedupe_key",
    "location_dedupe_key",
    "normalize_company_name",
]
